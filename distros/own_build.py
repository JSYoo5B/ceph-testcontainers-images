"""Build a source image from a compiled Ceph build directory.

The build's own install step runs in a container that sees the environment
where Ceph was built: this machine, or an image. The source and the build
directory are mounted copy-on-write, so whatever the step writes there goes to
a volume that is removed afterwards.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from distros import own, own_files
from roles import extract

BLOCK = re.compile(r"^if\(.*?^endif\(\)\n", re.M | re.S)
INSTALLED = re.compile(r"file\(INSTALL DESTINATION .*? FILES((?:\s+\"[^\"]+\")+)", re.S)
# One line for each fact about a system. The library directory is that of the
# installed Ceph.
SYSTEM = """. /etc/os-release
echo "base ${PLATFORM_ID:-$ID $VERSION_ID}"
echo "machine $(uname -m)"
for directory in /usr/lib64 /usr/lib /usr/lib/*-linux-*; do
    if [ -e "$directory/librados.so.2" ]; then echo "libdir $directory"; break; fi
done
"""


def cache(build):
    """The variables of CMakeCache.txt."""
    path = build / "CMakeCache.txt"
    if not path.is_file():
        raise own.Refused(str(build) + " is not a CMake build directory: it has no CMakeCache.txt")
    return dict(re.findall(r"^([A-Za-z0-9_.-]+):[A-Z]+=(.*)$", path.read_text(errors="replace"), re.M))


def installed_paths(variables):
    """The full paths that the build was configured with, for the directories
    that Ceph compiles into its programs. A relative one is below the prefix,
    except that CMake places etc and var of the prefix /usr at the root."""
    def full(name, default):
        value = os.path.normpath(variables.get("CMAKE_INSTALL_" + name) or default)
        return os.path.join("/" if value.split("/")[0] in ("etc", "var") else "/usr", value)
    # CMake leaves DATADIR empty when it follows DATAROOTDIR.
    data = variables.get("CMAKE_INSTALL_DATAROOTDIR") or "share"
    return {"CMAKE_INSTALL_PREFIX": os.path.normpath(variables.get("CMAKE_INSTALL_PREFIX", "")),
            **{"CMAKE_INSTALL_" + name: full(name, default) for name, default in (
                ("LIBDIR", "lib"), ("SYSCONFDIR", "etc"), ("LOCALSTATEDIR", "var"), ("DATADIR", data),
                ("BINDIR", "bin"), ("SBINDIR", "sbin"), ("LIBEXECDIR", "libexec"))}}


def check_paths(variables, libdir):
    """Refuse a build for other paths. The options to configure with are the
    ones that every build needs and those that this build has wrong."""
    needed = {"CMAKE_INSTALL_PREFIX": "/usr", "CMAKE_INSTALL_LIBDIR": libdir,
              "CMAKE_INSTALL_SYSCONFDIR": "/etc", "CMAKE_INSTALL_LOCALSTATEDIR": "/var"}
    expected = {**needed, "CMAKE_INSTALL_DATADIR": "/usr/share", "CMAKE_INSTALL_BINDIR": "/usr/bin",
                "CMAKE_INSTALL_SBINDIR": "/usr/sbin", "CMAKE_INSTALL_LIBEXECDIR": "/usr/libexec"}
    configured = installed_paths(variables)
    wrong = [name for name in expected if configured[name] != expected[name]]
    if wrong:
        raise own.Refused("The build is configured for other paths than the source image: "
                          + "; ".join(name + " is " + configured[name] + ", not " + expected[name] for name in wrong)
                          + ". They are compiled into the programs. Configure and build again with\n  "
                          + " ".join("-D" + name + "=" + expected[name] for name in expected if name in needed or name in wrong))


def target_script(build, targets, known_build):
    """An install script with only the parts of the build's own scripts that
    install the named targets. A target is named by its file in the build
    directory without .so and what follows: rados is the program and librados
    the library."""
    scripts = sorted(build.rglob("cmake_install.cmake"), key=lambda path: (len(path.parts), str(path)))
    if not scripts:
        raise own.Refused(str(build) + " has no install step: cmake_install.cmake is missing")
    text = scripts[0].read_text()
    # The prefix, the build type and the tools stand before the first install
    # rule and the first script of a subdirectory.
    header = re.split(r"^if\((?:CMAKE_INSTALL_COMPONENT STREQUAL|NOT CMAKE_INSTALL_LOCAL_ONLY)", text, maxsplit=1, flags=re.M)[0]
    parts, found = [], set()
    for script in scripts:
        for block in BLOCK.findall(script.read_text()):
            names = {Path(path).name for files in INSTALLED.findall(block)
                     for path in re.findall(r'"([^"]+)"', files) if path.startswith(str(known_build) + "/")}
            wanted = {target for target in targets for name in names
                      if re.fullmatch(re.escape(target) + r"(\.so[.\d]*)?", name)}
            if wanted:
                parts.append(block)
                found |= wanted
    if set(targets) - found:
        raise own.Refused("The build installs no file of the target " + ", ".join(sorted(set(targets) - found))
                          + ". A library is named by its file, such as librados or libcls_rbd.")
    return header + "\n".join(parts)


def links_to(directory, tree):
    """The installed links whose target, seen from their installed place, is
    in a directory of this machine or of the build image."""
    found = []
    for path in sorted(tree.rglob("*")):
        if path.is_symlink():
            installed = "/" + str(path.relative_to(tree))
            target = os.path.normpath(os.path.join(os.path.dirname(installed), os.readlink(path)))
            if directory in (Path(target), *Path(target).parents):
                found.append(installed)
    return found


def docker(*words, capture=True):
    result = subprocess.run(["docker", *words], check=False, text=True, stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.PIPE if capture else None)
    if result.returncode:
        raise own.Refused("docker " + words[0] + " failed" + (": " + result.stderr.strip() if capture else ""))
    return result.stdout.strip() if capture else ""


def system(image, *options, root=""):
    """The base OS, the architecture and Ceph's library directory of an image,
    or of a root directory in its container."""
    words = ["run", "--rm", "--network=none", *options]
    command = ["--entrypoint", "/bin/sh", image, "-c", SYSTEM]
    if root:
        command = ["--entrypoint", "chroot", image, root, "/bin/sh", "-c", SYSTEM]
    return dict(line.split(" ", 1) for line in docker(*words, *command).splitlines())


@contextmanager
def writable_views(directories, image):
    """Volumes that show directories with every write kept apart from them,
    and the volume that holds the writes and the result."""
    prefix = "ceph-source-" + uuid.uuid4().hex[:12]
    volumes = [prefix]
    try:
        docker("volume", "create", prefix)
        place = docker("volume", "inspect", "--format", "{{.Mountpoint}}", prefix)
        layers = [str(index) for index in range(len(directories))]
        docker("run", "--rm", "--network=none", "-v", prefix + ":/work", "--entrypoint", "mkdir", image,
               *["/work/" + kind + layer for layer in layers for kind in ("upper", "scratch")])
        for layer, directory in zip(layers, directories):
            docker("volume", "create", "--opt", "type=overlay", "--opt", "device=overlay", "--opt",
                   "o=lowerdir=%s,upperdir=%s/upper%s,workdir=%s/scratch%s" % (directory, place, layer, place, layer),
                   prefix + "-" + layer)
            volumes.append(prefix + "-" + layer)
        yield prefix, dict(zip(directories, volumes[1:]))
    finally:
        for volume in reversed(volumes):
            subprocess.run(["docker", "volume", "rm", "--force", volume], capture_output=True)


def locate(build, variables, build_image):
    """The source and build directory: as this machine names them, and as the
    build knows them."""
    known_build = Path(variables.get("CMAKE_CACHEFILE_DIR", build))
    known_source = Path(variables["CMAKE_HOME_DIRECTORY"])
    if known_build == build and known_source.is_dir() and not build_image:
        return {known_source: known_source, build: build}
    if not build_image:
        raise own.Refused("Ceph was built as " + str(known_build) + ", which is not " + str(build)
                          + " here. Name the image that it was built in with --build-image.")
    if known_source not in known_build.parents:
        raise own.Refused("The build directory " + str(known_build) + " must be inside its source " + str(known_source))
    depth = len(known_build.relative_to(known_source).parts)
    return {build.parents[depth - 1]: known_source, build: known_build}


def install(build, variables, targets, build_image, image, strip, output):
    """Run the install step and copy what it installed to output."""
    places = locate(build, variables, build_image)
    known_build = places[build]
    # A build directory inside the source needs no view of its own.
    views = {real: known for real, known in places.items()
             if not any(other != real and other in real.parents for other in places)}
    root = "" if build_image else "/host"
    container = "ceph-source-" + uuid.uuid4().hex
    # Never started: docker cp reaches the volume through it, which is not
    # possible below the read-only mount of this machine.
    files = container + "-files"
    with writable_views(list(views), image) as (work, volumes), tempfile.TemporaryDirectory(prefix="ceph-install-") as scratch:
        (Path(scratch) / "own-install.sh").write_text((own.HERE / "own-install.sh").read_text())
        script = ""
        if targets:
            script = "/tmp/targets.cmake"
            (Path(scratch) / "targets.cmake").write_text(target_script(build, targets, known_build))
        command = ["create", "--name", container, "--network=none", "-v", work + ":" + root + "/tmp"]
        for real, known in views.items():
            command += ["-v", volumes[real] + ":" + root + str(known)]
        arguments = ["/bin/sh", "/tmp/own-install.sh", variables["CMAKE_COMMAND"], str(known_build), script, str(int(strip))]
        if build_image:
            command += ["--entrypoint", arguments[0], build_image, *arguments[1:]]
        else:
            command += [*HOST, "--entrypoint", "chroot", image, root, *arguments]
        try:
            docker("create", "--name", files, "--network=none", "-v", work + ":/work", image)
            for name in Path(scratch).iterdir():
                docker("cp", str(name), files + ":/work/" + name.name)
            docker(*command)
            status = subprocess.run(["docker", "start", "--attach", container], check=False).returncode
            if status == 3:
                raise own.Refused("The install step did not start. The reason is in the output above.")
            if status:
                raise own.Refused("The install step failed. A build of some targets only, such as ceph-osd, "
                                  "needs --target for each of them.")
            docker("cp", files + ":/work/references", str(Path(scratch) / "references"))
            docker("cp", files + ":/work/out/.", str(output))
            references = (Path(scratch) / "references").read_text().split("\n")[:-1] + links_to(known_build, output)
            if references:
                raise own.Refused("Installed files refer to the build directory: " + ", ".join(references))
        finally:
            subprocess.run(["docker", "rm", "--force", container, files], capture_output=True)


# This machine as the environment: its file system read-only, and its processes
# because /proc belongs to them.
HOST = ("--pid=host", "--security-opt", "label=disable", "-v", "/:/host:ro")


def build(source, directory, targets=(), build_image=None, name=None, assign=(), leave_out=(), keep_debug=False):
    directory = Path(directory).resolve()
    variables = cache(directory)
    image = extract.local_image(source, None, None)
    platform = "linux/" + image["Architecture"]
    facts = extract.describe_source(source, platform)
    target = system(source)
    check_paths(variables, target.get("libdir", "/usr/lib"))
    environment = system(build_image) if build_image else system(source, *HOST, root="/host")
    for fact, label in (("base", "base OS"), ("machine", "architecture")):
        if environment[fact] != target[fact]:
            raise own.Refused("Ceph was built on another %s than the source image: %s, not %s" % (
                label, environment[fact], target[fact]))
    with tempfile.TemporaryDirectory(prefix="ceph-tree-") as output:
        install(directory, variables, targets, build_image, source, not keep_debug, Path(output))
        return own_files.build(source, output, platform, name, assign, leave_out, keep_debug, facts=facts)
