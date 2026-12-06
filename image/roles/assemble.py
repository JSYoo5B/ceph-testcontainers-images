#!/usr/bin/env python3
"""Assemble an offline runtime from the installed Ceph image's RPM closure."""

import os
from pathlib import Path
import shutil
import stat
import subprocess


ROOT = Path("/runtime-rootfs")
PACKAGES = (
    "ceph-mon", "ceph-mgr", "ceph-osd", "ceph-mds", "ceph-radosgw",
    "ceph-common", "python3-cephfs", "rbd-mirror", "cephfs-mirror", "cryptsetup", "libradosstriper1",
    "ceph-immutable-object-cache", "procps-ng", "bash", "coreutils-single", "hostname",
    "gawk", "ca-certificates", "filesystem",
)
OMIT = ("/usr/share/doc", "/usr/share/man", "/usr/share/info", "/dev", "/proc", "/sys")
EXTRA_FILES = (
    "/bin", "/lib", "/lib64", "/sbin", "/etc/alternatives",
    "/etc/passwd", "/etc/group", "/etc/nsswitch.conf", "/etc/ld.so.cache",
)
EXTRA_TREES = ("/etc/pki/ca-trust", "/etc/pki/tls", "/etc/ssl")
WRITABLE_DIRS = (
    "/etc/ceph", "/var/lib/ceph", "/var/run/ceph", "/var/log/ceph",
    "/tmp", "/tc", "/dev", "/proc", "/sys",
)


def query(*args):
    result = subprocess.run(args, check=True, text=True, stdout=subprocess.PIPE)
    return result.stdout.splitlines()


class Materializer:
    """One build's copy of source paths into its own destination root. It
    owns the root, the source paths already copied, the inodes already
    linked and the license files kept even under OMIT; planning asks it for
    the same destination rule that copying uses."""

    def __init__(self, root):
        self.root = Path(root)
        self.copied = set()
        self.hardlinks = {}
        self.license_files = set()

    def omitted(self, path):
        if path in self.license_files:
            return False
        return (
            any(path == prefix or path.startswith(prefix + "/") for prefix in OMIT)
            or "__pycache__" in Path(path).parts
            or path.endswith((".pyc", ".pyo"))
        )

    def destination(self, path):
        # Absolute symlinks inside a staging root would otherwise lead writes back
        # into the build image. Resolve source parents, but preserve the final link.
        parent = os.path.realpath(os.path.dirname(path))
        return self.root / parent.lstrip("/") / os.path.basename(path)

    def copy_path(self, path):
        path = os.path.normpath(path)
        if path in self.copied or self.omitted(path) or not os.path.lexists(path):
            return
        self.copied.add(path)
        info = os.lstat(path)
        if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)):
            return
        if path == "/":
            return
        self.copy_path(os.path.dirname(path))
        target = self.destination(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if stat.S_ISLNK(info.st_mode):
            link = os.readlink(path)
            source_target = link if os.path.isabs(link) else os.path.join(os.path.dirname(path), link)
            self.copy_path(source_target)
            if not os.path.lexists(target):
                target.symlink_to(link)
        elif stat.S_ISDIR(info.st_mode):
            target.mkdir(exist_ok=True)
            shutil.copystat(path, target)
        else:
            inode = (info.st_dev, info.st_ino)
            if os.path.lexists(target):
                # RPM payloads may mention both /lib64/foo and /usr/lib64/foo.
                return
            if inode in self.hardlinks:
                os.link(self.hardlinks[inode], target)
            else:
                shutil.copy2(path, target)
                if info.st_nlink > 1:
                    self.hardlinks[inode] = target
        os.chown(target, info.st_uid, info.st_gid, follow_symlinks=False)
        # chown may clear set-id bits; restore source modes after ownership.
        shutil.copystat(path, target, follow_symlinks=False)

    def copy_tree(self, path):
        self.copy_path(path)
        if os.path.isdir(path) and not os.path.islink(path):
            for directory, dirs, files in os.walk(path, followlinks=False):
                for name in dirs + files:
                    self.copy_path(os.path.join(directory, name))

    def writable_dirs(self):
        for path in WRITABLE_DIRS:
            # /var/run is commonly an absolute symlink to /run.
            target = self.destination(path)
            target.mkdir(parents=True, exist_ok=True)
            target.chmod(0o1777 if path == "/tmp" else 0o755)


def assemble_rpm(materializer, packages, extra_files=EXTRA_FILES):
    """Copy the installed RPM closure of packages, the extra files and trees
    and the writable directories into the materializer's empty root, with the
    package list as the runtime manifest."""
    root = materializer.root
    if root.exists() and any(root.iterdir()):
        raise RuntimeError(str(root) + " must be empty before assembly")
    root.mkdir(exist_ok=True)
    resolved = query(
        "dnf", "-q", "--cacheonly", "repoquery", "--installed", "--requires",
        "--resolve", "--recursive", "--qf", "%{name}", *packages,
    )
    packages = sorted(set(packages).union(name for name in resolved if name))
    versions = query("rpm", "-q", "--qf", "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}\n", *packages)
    files = query("rpm", "-ql", *packages)
    flags = query("rpm", "-q", "--qf", "[%{FILENAMES}\t%{FILEFLAGS:fflags}\n]", *packages)
    for entry in flags:
        path, attributes = entry.rsplit("\t", 1)
        if "l" in attributes:
            # Some packages keep %license files under otherwise omitted docs.
            materializer.license_files.add(os.path.normpath(path))
    for path in sorted(set(files).union(extra_files)):
        materializer.copy_path(path)
    for path in EXTRA_TREES:
        materializer.copy_tree(path)
    materializer.writable_dirs()
    manifest = root / "usr/share/ceph-testcontainers/runtime-packages.txt"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    source = os.environ.get("SOURCE_IMAGE", "unspecified")
    manifest.write_text("# source-image: " + source + "\n" + "\n".join(sorted(versions)) + "\n")
    print("Assembled %d packages and %d source paths" % (len(packages), len(materializer.copied)))


def main():
    assemble_rpm(Materializer(ROOT), PACKAGES)


if __name__ == "__main__":
    main()
