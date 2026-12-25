"""Place the user's files over a source image and record them in supplied.json.

Runs inside a build of the source image. /mnt/supplied holds the files as they
are installed, /mnt/sha256sums their hashes before debug information was
removed, and /media/request.json the roles and paths that the user named.
Reasons to refuse the files are written to "problems" in the record, so that
the command can report all of them at once.
"""
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys

SUPPLIED = Path("/mnt/supplied")
RECORD = Path("/usr/share/ceph-testcontainers/supplied.json")
PROGRAMS = ("/usr/bin", "/usr/sbin", "/bin", "/sbin")
MACHINES = {62: "x86_64", 183: "aarch64"}


def canonical(path):
    """The path without symbolic links in its directory: /lib/x is /usr/lib/x
    where /lib is a link."""
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def package_paths():
    """Every path that the package database lists."""
    if Path("/var/lib/dpkg/info").is_dir():
        listed = [line for path in Path("/var/lib/dpkg/info").glob("*.list") for line in path.read_text().splitlines()]
    elif Path("/lib/apk/db/installed").is_file():
        listed, directory = [], ""
        for line in Path("/lib/apk/db/installed").read_text().splitlines():
            if line[:2] == "F:":
                directory = line[2:]
            elif line[:2] == "R:":
                listed.append("/" + directory + "/" + line[2:])
    else:
        listed = subprocess.check_output(["rpm", "-qa", "--qf", "[%{FILENAMES}\n]"], universal_newlines=True).splitlines()
    return {canonical(path) for path in listed}


def machine(path):
    """The machine number of an ELF file, or None for any other file."""
    with open(str(path), "rb") as content:
        header = content.read(20)
    if len(header) < 20 or header[:4] != b"\x7fELF":
        return None
    return struct.unpack("<H" if header[5] == 1 else ">H", header[18:20])[0]


def build_id(path):
    """The GNU build ID of an ELF file, which identifies the build of a library."""
    data = Path(path).read_bytes()
    at = data.find(b"\x04\0\0\0\x14\0\0\0\x03\0\0\0GNU\0")
    return data[at + 16:at + 36].hex() if at >= 0 else None


def supplied_files():
    """The regular files and links of the tree by their path in the image."""
    found = {}
    for directory, directories, files in os.walk(str(SUPPLIED)):
        for name in files + [name for name in directories if os.path.islink(os.path.join(directory, name))]:
            source = os.path.join(directory, name)
            path = "/" + os.path.relpath(source, str(SUPPLIED))
            # A link that the image already has, such as /lib, needs nothing.
            if not (os.path.islink(source) and os.path.islink(path) and os.readlink(source) == os.readlink(path)):
                found[path] = source
    return found


def matching(path, patterns):
    """The most specific pattern for a path: the path, a directory above it or
    a shell pattern of either."""
    matches = [pattern for pattern in patterns if fnmatchcase(path, pattern) or fnmatchcase(path, pattern.rstrip("/") + "/*")]
    return max(matches, key=len) if matches else None


def select(files, owned, known, request):
    """What happens to each file: the entries to place, the paths left out and
    the new paths without a role. An earlier assignment of a file stays."""
    entries, left_out, unassigned, used = [], [], [], set()
    named = {**request["assign"], **{path: None for path in request["leave_out"]}}
    for path in sorted(files):
        if "__pycache__" in path.split("/") or path.endswith((".pyc", ".pyo")):
            continue
        target = canonical(path)
        entry = {"path": target, "status": "replaced"}
        if target not in owned:
            pattern = matching(target, named) or matching(path, named)
            used.add(pattern)
            if pattern is None and target not in known:
                unassigned.append(target)
                continue
            roles = known[target] if pattern is None else named[pattern]
            if roles is None:
                left_out.append(target)
                continue
            entry.update({"status": "new", "roles": roles})
        entries.append((entry, files[path]))
    return entries, left_out, unassigned, sorted(set(named) - used)


def place(entry, source):
    """Copy one file or link to its path and complete its record."""
    target = entry["path"]
    owner = (0, 0)
    if os.path.lexists(target):
        info = os.lstat(target)
        if stat.S_ISREG(info.st_mode):
            owner = (info.st_uid, info.st_gid)
        os.unlink(target)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copy2(source, target, follow_symlinks=False)
    os.chown(target, owner[0], owner[1], follow_symlinks=False)
    if os.path.islink(target):
        entry["link"] = os.readlink(target)
        return
    os.chmod(target, stat.S_IMODE(os.stat(source).st_mode))
    entry["image_sha256"] = hashlib.sha256(Path(target).read_bytes()).hexdigest()
    if machine(target) is not None:
        entry["build_id"] = build_id(target)


def missing_libraries(path):
    """The shared libraries, and versions of them, that a file needs and the
    image does not have."""
    result = subprocess.run(["ldd", path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    names = re.findall(r"^\s*(\S+) => not found", result.stdout, re.M)
    names += [version + " of " + os.path.basename(library)
              for library, version in re.findall(r"(\S+): version `([^']+)' not found", result.stdout)]
    names += re.findall(r"Error loading shared library ([^:\s]+):", result.stdout)
    return set(names)


def program_version(path):
    """The Ceph version that a program reports, or None."""
    try:
        output = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, universal_newlines=True, errors="replace", timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"^ceph version .+", output, re.M)
    return match.group(0) if match else None


def check(entries):
    """Why the placed files cannot work in this image."""
    missing, problems = {}, []
    for entry in entries:
        path = entry["path"]
        if "link" in entry and not os.path.exists(path):
            problems.append(path + " is a link to " + entry["link"] + ", which the image does not have")
        if "link" in entry or machine(path) is None:
            continue
        for name in missing_libraries(path):
            missing.setdefault(name, []).append(path)
        if os.path.dirname(path) in PROGRAMS:
            entry["version"] = program_version(path)
    return problems + ["Missing shared library " + name + ", needed by " + ", ".join(paths) for name, paths in sorted(missing.items())]


def main():
    request = json.loads(Path("/media/request.json").read_text())
    record = json.loads(RECORD.read_text()) if RECORD.is_file() else {"packages": [], "files": []}
    known = {entry["path"]: entry["roles"] for entry in record["files"] if entry["status"] == "new"}
    files = supplied_files()
    expected = machine(os.path.realpath(sys.executable))
    problems = []
    for path, source in sorted(files.items()):
        found = None if os.path.islink(source) else machine(source)
        if found not in (None, expected):
            problems.append("%s is built for %s, not for %s" % (
                path, MACHINES.get(found, "machine %d" % found), MACHINES.get(expected, "machine %d" % expected)))
        if os.path.isdir(path) and not (os.path.islink(path) and os.path.islink(source)):
            problems.append(path + " is a directory in the source image")
    entries, left_out, unassigned, unused = select(files, package_paths(), known, request)
    problems += ["No new file matches " + pattern for pattern in unused]
    if not problems and not unassigned:
        hashes = {}
        for line in Path("/mnt/sha256sums").read_text().splitlines():
            value, name = line.split("  ", 1)
            hashes[str(SUPPLIED / name)] = value
        for entry, source in entries:
            if source in hashes:
                entry["sha256"] = hashes[source]
            place(entry, source)
        if shutil.which("ldconfig") and not Path("/lib/apk").is_dir():
            subprocess.run(["ldconfig"], check=True)
        problems += check([entry for entry, _ in entries])
    placed = [entry for entry, _ in entries]
    paths = {entry["path"] for entry in placed}
    record["files"] = sorted([entry for entry in record["files"] if entry["path"] not in paths] + placed,
                             key=lambda entry: entry["path"])
    record["left_out"] = left_out
    if problems or unassigned:
        record.update({"problems": problems, "unassigned": unassigned})
    else:
        record["ceph_version"] = subprocess.check_output(["ceph", "--version"], universal_newlines=True).strip()
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    main()
