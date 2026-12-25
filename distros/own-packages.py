"""Record the supplied packages of a source image in supplied.json.

Runs inside the image after the installation. Fails, with the names, when a
Ceph package was not supplied or when the versions of the Ceph packages differ.
The argument is a file with the names of the Ceph packages that were replaced.
"""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

RECORD = Path("/usr/share/ceph-testcontainers/supplied.json")


def lines(*command):
    return [line.split("\t") for line in subprocess.check_output(command, universal_newlines=True).splitlines()]


def describe(path):
    """The name, version and architecture of a package file."""
    if path.suffix == ".deb":
        return lines("dpkg-deb", "-W", "--showformat=${Package}\t${Version}\t${Architecture}\n", str(path))[0]
    return lines("rpm", "-qp", "--nosignature", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}\n", str(path))[0]


def installed_ceph():
    """The installed packages that are built from the source package of Ceph."""
    if shutil.which("dpkg-query"):
        rows = lines("dpkg-query", "-W", "-f=${Package}\t${Version}\t${source:Package}\n")
        return {name: version for name, version, source in rows if source == "ceph"}
    rows = lines("rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{SOURCERPM}\n")
    return {name: version for name, version, source in rows if source[:5] == "ceph-" and source[5:6].isdigit()}


def problems(installed, supplied):
    """Why the installed Ceph packages are not the supplied ones."""
    foreign = sorted(name for name, version in installed.items() if (name, version) not in supplied)
    if foreign:
        return "Ceph packages that were not supplied: " + ", ".join(name + " " + installed[name] for name in foreign)
    version = installed.get("ceph-common")
    other = sorted(name for name in installed if installed[name] != version)
    if other:
        return "Ceph packages that differ from ceph-common " + str(version) + ": " + ", ".join(
            name + " " + installed[name] for name in other)
    return None


def main():
    installed = installed_ceph()
    packages = []
    for path in sorted(Path("/packages").iterdir()):
        if path.suffix in (".deb", ".rpm") and not path.name.endswith(".src.rpm"):
            name, version, architecture = describe(path)
            packages.append({"file": path.name, "name": name, "version": version, "architecture": architecture,
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                             "installed": installed.get(name) == version})
    problem = problems(installed, {(package["name"], package["version"]) for package in packages})
    if problem:
        sys.exit(problem)
    replaced = Path(sys.argv[1]).read_text().split() if len(sys.argv) > 1 else []
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    RECORD.write_text(json.dumps({
        "ceph_version": subprocess.check_output(["ceph", "--version"], universal_newlines=True).strip(),
        "packages": packages, "packages_removed": sorted(set(replaced) - set(installed)), "files": []}, indent=2) + "\n")


if __name__ == "__main__":
    main()
