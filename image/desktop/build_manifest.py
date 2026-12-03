#!/usr/bin/env python3
"""Verify the fixed target build and emit separate, dependency-closed artifacts."""

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

from contract import PILOT, SETS, command, sha

WORK = Path("/work")
SOURCE = WORK / "linux"
INPUTS = WORK / "inputs"
SYMBOLS = ("CEPH_LIB", "BLK_DEV_RBD", "CEPH_FS", "DM_DELAY", "CRYPTO_KRB5", "CRYPTO_KRB5ENC")
DISABLED = {"CEPH_FSCACHE", "CEPH_FS_POSIX_ACL", "CEPH_FS_SECURITY_LABEL", "CEPH_LIB_PRETTYDEBUG",
            "CEPH_LIB_USE_DNS_RESOLVER", "CRYPTO_KRB5_SELFTESTS"}


def headers():
    count = 0
    for header in sorted((WORK / "headers").rglob("*.h")):
        relative = header.relative_to(WORK / "headers")
        if "generated" in relative.parts:
            continue
        if not (SOURCE / relative).is_file() or header.read_bytes() != (SOURCE / relative).read_bytes():
            raise ValueError("source header mismatch: " + str(relative))
        count += 1
    if not count:
        raise ValueError("no source headers checked")
    (WORK / "headers.json").write_text(json.dumps({"count": count}))


def symvers(path, kernel_only=False):
    result = {}
    for line in path.read_text().splitlines():
        fields = line.split()
        if not kernel_only or fields[2] == "vmlinux":
            result[fields[1]] = int(fields[0], 16)
    return result


def baseline():
    table = symvers(WORK / "kernel.symvers", True)
    imports = command("modprobe", "--show-modversions", str(INPUTS / "grpcfuse.ko"))
    checked = []
    external = []
    for line in imports.splitlines():
        crc, name = line.split()
        if name not in table:
            external.append(name)
        elif table[name] != int(crc, 16):
            raise ValueError("shipped module symbol mismatch: " + name)
        else:
            checked.append(name)
    if "module_layout" not in checked:
        raise ValueError("module_layout not cross-checked")
    (WORK / "versions.json").write_text(json.dumps({"checked": checked, "external": external}))
    # External modpost must not accept exports of an unrelated baseline module.
    (WORK / "kernel-only.symvers").write_text("".join(
        line + "\n" for line in (WORK / "kernel.symvers").read_text().splitlines()
        if line.split()[2] == "vmlinux"))


def delta():
    lines = (WORK / "config-delta").read_text().splitlines()
    normalized = []
    for original in lines:
        line = original.strip()
        # Enabling a parent makes these previously hidden options visible as
        # disabled. They add no built-in or module capability.
        if line.startswith("+") and line.endswith(" n") and line[1:-2] in DISABLED:
            continue
        if line.startswith("+") and line.endswith(" m"):
            normalized.append(line[1:-2])
        elif line.endswith(" n -> m"):
            normalized.append(line[:-7])
        else:
            raise ValueError("unexpected module configuration delta: " + repr(lines))
    if len(normalized) != len(SYMBOLS) or set(normalized) != set(SYMBOLS):
        raise ValueError("unexpected module configuration delta: " + repr(lines))


def modules():
    # Build external modules in their source directories, reusing the matching
    # kernel build and provider symbol tables. Do not use the in-tree .ko files.
    for path in SOURCE.rglob("*.ko"):
        path.unlink()
    shutil.copyfile(WORK / "kernel-only.symvers", SOURCE / "Module.symvers")
    evidence = {"source_commit": command("git", "-C", str(SOURCE), "rev-parse", "HEAD"),
                "toolchain": {"gcc": command("gcc", "-dumpfullversion"),
                              "binutils": command("ld", "--version").splitlines()[0],
                              "pahole": command("pahole", "--version")},
                "config_delta": (WORK / "config-delta").read_text().splitlines(),
                "kernel_symvers": sha(WORK / "kernel-only.symvers"),
                "base_btf": command("sh", "-c", "objcopy --dump-section .BTF=/work/base.btf /work/linux/vmlinux >/dev/null && sha256sum /work/base.btf").split()[0],
                "header_count": json.loads((WORK / "headers.json").read_text())["count"],
                "checked_kernel_imports": json.loads((WORK / "versions.json").read_text())}
    table = symvers(WORK / "kernel-only.symvers")
    providers = []
    built = {}
    # Source paths are checked against the fixed source commit during preparation.
    for directory, names in [("crypto/krb5", ["krb5"]), ("crypto", ["krb5enc"]),
                             ("net/ceph", ["libceph"]), ("drivers/block", ["rbd"]),
                             ("fs/ceph", ["ceph"]), ("drivers/md", ["dm_delay"])]:
        path = SOURCE / directory
        if names[0] in ("krb5enc", "rbd", "dm_delay"):
            # These directories also build unrelated configured modules. Isolate
            # the selected source and its local headers with a minimal Kbuild.
            source_name = {"dm_delay": "dm-delay", "krb5enc": "krb5enc", "rbd": "rbd"}[names[0]]
            external = WORK / ("external-" + names[0])
            shutil.rmtree(external, ignore_errors=True)
            external.mkdir()
            shutil.copyfile(path / (source_name + ".c"), external / (source_name + ".c"))
            for header in path.glob("*.h"):
                shutil.copyfile(header, external / header.name)
            (external / "Makefile").write_text("obj-m := " + source_name + ".o\n")
            path = external
        subprocess.run(["make", "-C", str(SOURCE), "LOCALVERSION=", "-j6", "M=" + str(path),
                        "KBUILD_EXTRA_SYMBOLS=" + " ".join(str(p) for p in providers), "modules"], check=True)
        providers.append(path / "Module.symvers")
        for name in names:
            candidates = [p for p in path.glob("*.ko") if command("modinfo", "-F", "name", str(p)).replace("-", "_") == name]
            if len(candidates) != 1:
                raise ValueError("missing or ambiguous external module: " + name)
            module = candidates[0]
            if ".BTF.base" not in command("objdump", "-h", str(module)):
                raise ValueError("missing external BTF base: " + name)
            imports = dict(line.split()[::-1] for line in command("modprobe", "--show-modversions", str(module)).splitlines())
            for symbol, crc in imports.items():
                if table.get(symbol) != int(crc, 16):
                    raise ValueError("external module symbol mismatch: " + name + ":" + symbol)
            built[name] = (module, {"name": name, "path": name + ".ko", "sha256": sha(module),
                                    "vermagic": command("modinfo", "-F", "vermagic", str(module)),
                                    "depends": sorted(filter(None, command("modinfo", "-F", "depends", str(module)).replace("-", "_").split(","))),
                                    "imports": imports})
        table.update(symvers(path / "Module.symvers"))
    fingerprint = json.loads((INPUTS / "fingerprint.json").read_text())
    revision = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()[:16]
    for name, members in SETS.items():
        output = WORK / "result" / name
        output.mkdir(parents=True, exist_ok=True)
        manifest = {"schema_version": 1, "pilot": PILOT, "set": name, "input_revision": revision,
                    "fingerprint": fingerprint, "build": evidence, "modules": [built[m][1] for m in members]}
        for member in members:
            shutil.copyfile(built[member][0], output / (member + ".ko"))
        (output / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
        (output / "SOURCES.txt").write_text(
            "Linux source: " + (INPUTS / "src/kernel-url").read_text().strip() + "\nCommit: " + evidence["source_commit"] +
            "\nLicense: GPL-2.0-only; see bundled Linux COPYING and LICENSES.\n")
    # The image carries the source and notices needed to reproduce/distribute it.
    # Bundle the patched source and generated config, not the VM's third-party
    # probe binary or runtime ownership/boot records.
    files = subprocess.check_output(["git", "-C", str(SOURCE), "ls-files", "-z", "--cached", "--others", "--exclude-standard"])
    with tarfile.open(WORK / "source.tar.gz", "w:gz") as archive:
        for relative in sorted(set(files.decode().split("\0")) - {"", ".ctg-patched"}):
            path = SOURCE / relative
            if path.is_file() or path.is_symlink():
                archive.add(path, arcname="linux/" + relative, recursive=False)
        archive.add(SOURCE / ".config", arcname="linux/.config")
        archive.add(INPUTS / "config", arcname="linux/ctg-baseline.config")


if __name__ == "__main__":
    {"headers": headers, "baseline": baseline, "delta": delta, "modules": modules}[sys.argv[1]]()
