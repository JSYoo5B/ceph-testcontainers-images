"""Inventory and resolve the installed RPM runtime."""

import os
from pathlib import Path
import subprocess


BASE = ("bash", "coreutils-single", "hostname", "gawk", "ca-certificates", "filesystem")
OMIT = ("/usr/share/doc", "/usr/share/man", "/usr/share/info", "/dev", "/proc", "/sys")
EXTRA_FILES = (
    "/bin", "/lib", "/lib64", "/sbin", "/etc/alternatives",
    "/etc/passwd", "/etc/group", "/etc/nsswitch.conf", "/etc/ld.so.cache",
)
EXTRA_TREES = ("/etc/pki/ca-trust", "/etc/pki/tls", "/etc/ssl")


def query(*args):
    result = subprocess.run(args, check=True, universal_newlines=True, stdout=subprocess.PIPE)
    return result.stdout.splitlines()


def installed_inventory():
    inventory = {}
    for line in query("rpm", "-qa", "--qf", "%{NAME}\t%{SIZE}\t%{VERSION}-%{RELEASE}.%{ARCH}\t%{SOURCERPM}\t%{VENDOR}\n"):
        name, size, version, source_rpm, vendor = line.split("\t", 4)
        # RPM stores imported signing keys as multiple gpg-pubkey records;
        # these are metadata, not installed filesystem package payloads.
        if name == "gpg-pubkey":
            continue
        if name in inventory:
            raise RuntimeError("Multiple installed versions/architectures for " + name)
        inventory[name] = {"rpm_size_bytes": int(size), "version": version, "files": [], "licenses": set(),
                           "source_rpm": source_rpm, "vendor": vendor}
    current = None
    for line in query("rpm", "-qa", "--qf", "PACKAGE\t%{NAME}\n[%{FILENAMES}\t%{FILEFLAGS:fflags}\n]"):
        if line.startswith("PACKAGE\t"):
            current = inventory.get(line.split("\t", 1)[1])
            continue
        if current is None:
            continue
        path, flags = line.rsplit("\t", 1)
        path = os.path.normpath(path)
        current["files"].append(path)
        if "l" in flags:
            current["licenses"].add(path)
    return inventory


def closure(roots):
    resolved = query(
        "dnf", "-q", "--cacheonly", "repoquery", "--installed", "--requires",
        "--resolve", "--recursive", "--qf", "%{name}", *roots,
    )
    return set(roots).union(name for name in resolved if name)


def omitted(path, licenses):
    if path in licenses:
        return False
    return (
        any(path == prefix or path.startswith(prefix + "/") for prefix in OMIT)
        or "__pycache__" in Path(path).parts
        or path.endswith((".pyc", ".pyo"))
    )


def extra_paths():
    paths = set(EXTRA_FILES)
    for tree in EXTRA_TREES:
        paths.add(tree)
        if os.path.isdir(tree) and not os.path.islink(tree):
            for directory, dirs, files in os.walk(tree, followlinks=False):
                paths.update(os.path.join(directory, name) for name in dirs + files)
    return paths
