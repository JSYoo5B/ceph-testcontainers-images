"""Shared fixed-target artifact definitions and checksum helpers."""

import hashlib
from pathlib import Path
import subprocess

SETS = {"dm-delay": ["dm_delay"], "krbd": ["krb5", "krb5enc", "libceph", "rbd"],
        "cephfs": ["krb5", "krb5enc", "libceph", "ceph"]}
PILOT = {"desktop": "Docker Desktop 4.101.0 (247714)", "engine": "29.10.1",
         "architecture": "aarch64", "release": "7.0.14-linuxkit",
         "vmm": "apple-virtualization-framework"}


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def command(*args):
    return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT).strip()
