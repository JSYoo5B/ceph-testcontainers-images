#!/usr/bin/env python3
"""Fixed-target module image admission and explicit, journaled kernel loading."""

import argparse
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys

from contract import PILOT, SETS, command, sha


def fingerprint():
    """Read the actual engine kernel and its supplied build inputs, without writes."""
    source = Path("/proc/1/root/src")
    patches = sorted((source / "patches").glob("*.patch"))
    if not patches:
        raise ValueError("VM source patches are unavailable")
    return {"architecture": platform.machine(), "release": platform.release(),
            "version": Path("/proc/version").read_text().strip(),
            "config": hashlib.sha256(gzip.decompress(Path("/proc/config.gz").read_bytes())).hexdigest(),
            "runtime_btf": sha("/sys/kernel/btf/vmlinux"),
            "inputs": {str(p.relative_to(source)): sha(p) for p in
                       [source / "kernel-url", source / "kernel-version", source / "kheaders.tar.xz"] + patches}}


def validate(root):
    """The quick image gate: validate payloads and their declared dependency closure."""
    root = Path(root)
    manifest = json.loads((root / "manifest.json").read_text())
    if manifest.get("schema_version") != 1 or manifest.get("pilot") != PILOT:
        raise ValueError("unknown manifest schema or pilot")
    names = SETS.get(manifest.get("set"))
    if names is None or [m.get("name") for m in manifest.get("modules", [])] != names:
        raise ValueError("unexpected module set or order")
    for key in ("fingerprint", "build", "input_revision"):
        if not manifest.get(key):
            raise ValueError("incomplete manifest: " + key)
    expected_revision = hashlib.sha256(json.dumps(manifest["fingerprint"], sort_keys=True).encode()).hexdigest()[:16]
    if manifest["input_revision"] != expected_revision:
        raise ValueError("input revision mismatch")
    build = manifest["build"]
    for key in ("source_commit", "toolchain", "config_delta", "kernel_symvers", "base_btf",
                "header_count", "checked_kernel_imports"):
        if not build.get(key):
            raise ValueError("missing build evidence: " + key)
    if build["source_commit"] != "d6779423febce846dfd3503b42cbf2cfabf2f7fe":
        raise ValueError("unqualified source commit")
    if not isinstance(build["header_count"], int) or build["header_count"] <= 0:
        raise ValueError("no matching source headers")
    if "module_layout" not in build["checked_kernel_imports"].get("checked", []):
        raise ValueError("missing shipped-module kernel ABI cross-check")
    paths = set()
    previous = set()
    for module in manifest["modules"]:
        name, path = module["name"], module.get("path", "")
        if path != name + ".ko" or path in paths or (root / path).is_symlink():
            raise ValueError("invalid module path")
        paths.add(path)
        payload = root / path
        if sha(payload) != module.get("sha256"):
            raise ValueError("module checksum mismatch: " + name)
        if command("modinfo", "-F", "name", str(payload)).replace("-", "_") != name:
            raise ValueError("module name mismatch: " + name)
        vermagic = command("modinfo", "-F", "vermagic", str(payload))
        if vermagic != module.get("vermagic") or vermagic.split()[0] != PILOT["release"]:
            raise ValueError("module vermagic mismatch: " + name)
        dependencies = sorted(filter(None, command("modinfo", "-F", "depends", str(payload)).replace("-", "_").split(",")))
        if dependencies != module.get("depends") or not set(dependencies) <= previous:
            raise ValueError("module dependency closure/order mismatch: " + name)
        sections = {fields[1] for line in command("objdump", "-h", str(payload)).splitlines()
                    if len(fields := line.split()) > 1 and fields[0].isdigit()}
        if not {".BTF", ".BTF.base"} <= sections or not module.get("imports"):
            raise ValueError("missing external BTF or symbol-version evidence: " + name)
        imports = command("modprobe", "--show-modversions", str(payload))
        if dict(line.split()[::-1] for line in imports.splitlines()) != module["imports"]:
            raise ValueError("module import evidence mismatch: " + name)
        previous.add(name)
    if {p.name for p in root.iterdir()} != paths | {"manifest.json", "SOURCES.txt"}:
        raise ValueError("unexpected or missing artifact files")
    for program in ("insmod", "modinfo", "modprobe", "objdump"):
        command("sh", "-c", 'command -v "$1"', "sh", program)
    return manifest


class Kernel:
    """Direct engine observations; tests replace this boundary, never ABI behavior."""

    def boot(self):
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def resident(self, name):
        return Path("/sys/module", name).is_dir()

    def baseline(self):
        return {"modules": sorted(p.name for p in Path("/sys/module").iterdir()),
                "taint": Path("/proc/sys/kernel/tainted").read_text().strip()}

    def admit(self, manifest):
        before = self.boot()
        actual = fingerprint()
        if actual != manifest["fingerprint"]:
            differing = sorted(k for k in actual if actual[k] != manifest["fingerprint"].get(k))
            raise ValueError("engine input mismatch: " + ", ".join(differing))
        if before != self.boot():
            raise ValueError("engine restarted during admission")
        return before

    def load(self, path):
        result = subprocess.run(["insmod", str(path)], capture_output=True, text=True, timeout=30, check=False)
        return result.returncode, result.stderr.strip()

    def permissions(self):
        fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
        return {"initial_user_namespace": os.stat("/proc/self/ns/user").st_ino == os.stat("/proc/1/ns/user").st_ino,
                "cap_sys_module": bool(int(fields["CapEff"].strip(), 16) & (1 << 16)),
                "modules_enabled": Path("/proc/sys/kernel/modules_disabled").read_text().strip() == "0",
                "seccomp_unfiltered": fields["Seccomp"].strip() == "0"}


def save(path, value):
    """Persist intent before entering the kernel, including directory durability."""
    temporary = path.with_suffix(".tmp")
    with temporary.open("w") as handle:
        json.dump(value, handle, sort_keys=True, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    descriptor = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def reconcile(record, requested, kernel):
    """Refuse unresolved shared obligations before the first insertion."""
    for name, previous in record["modules"].items():
        phase, resident = previous.get("phase"), kernel.resident(name)
        if phase == "resident" and resident and previous.get("status") != 0:
            raise ValueError("resident module has unverified provenance: " + name)
        if phase not in ("absent", "resident") or (phase == "resident") != resident:
            raise ValueError("unreconciled previous load: " + name)
    for module in requested:
        name = module["name"]
        previous = record["modules"].get(name)
        if kernel.resident(name) and (not previous or previous.get("sha256") != module["sha256"]):
            raise ValueError("resident module has unverified provenance: " + name)


def load_modules(root, manifest, state, kernel):
    """Load missing modules with same-boot, per-module ownership across sets."""
    boot = kernel.admit(manifest)
    state = Path(state)
    if not state.is_dir():
        raise ValueError("a writable setup state volume is required")
    with (state / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = state / "state.json"
        record = json.loads(path.read_text()) if path.exists() else {
            "schema_version": 1, "boot": boot, "baseline": kernel.baseline(), "modules": {}, "attempts": []}
        if record.get("schema_version") != 1 or record.get("boot") != boot:
            raise ValueError("old-boot or unknown setup record: verify restart before reloading")
        reconcile(record, manifest["modules"], kernel)
        for module in manifest["modules"]:
            name = module["name"]
            previous = record["modules"].get(name)
            if kernel.resident(name):
                if not previous or previous.get("sha256") != module["sha256"] or previous.get("phase") != "resident" or previous.get("status") != 0:
                    raise ValueError("resident module has unverified provenance: " + name)
                continue
            if previous and previous.get("phase") != "absent":
                raise ValueError("unreconciled previous load: " + name)
            if kernel.boot() != boot:
                raise ValueError("engine restarted during setup")
            attempt = {"sha256": module["sha256"], "baseline": "absent", "phase": "intent",
                       "input_revision": manifest["input_revision"], "set": manifest["set"]}
            record["modules"][name] = attempt
            event = {"module": name, **attempt}
            record.setdefault("attempts", []).append(event)
            save(path, record)
            try:
                status, error = kernel.load(Path(root) / module["path"])
            except (OSError, subprocess.TimeoutExpired):
                # The durable intent deliberately remains uncertain.
                raise ValueError("load interrupted; inspect residency before cleanup: " + name) from None
            attempt.update(phase="resident" if kernel.resident(name) else "absent", status=status,
                           error=error, restart_required=kernel.resident(name))
            event.update(attempt)
            save(path, record)
            if kernel.boot() != boot or status or attempt["phase"] != "resident":
                raise ValueError("module load failed or interrupted: " + name + "; " + error)
        if kernel.boot() != boot:
            raise ValueError("engine restarted during setup")
        return record


def state_report(state, kernel, verify_restart=False):
    path = Path(state) / "state.json"
    record = json.loads(path.read_text()) if path.exists() else None
    if record is None:
        raise ValueError("no setup record")
    current = kernel.boot()
    modules = {name: kernel.resident(name) for name in record["modules"]}
    report = {"journal": record, "recorded_boot": record["boot"], "current_boot": current,
              "current_baseline": kernel.baseline(),
              "same_boot": record["boot"] == current, "resident": modules,
              "restart_required": record["boot"] == current and any(
                  m.get("phase") in ("intent", "resident") for m in record["modules"].values())}
    if kernel.boot() != current:
        raise ValueError("engine restarted during status observation")
    if verify_restart:
        if report["same_boot"] or any(modules.values()):
            raise ValueError("restart has not cleared the introduced modules")
        # This verifies modules only. Consumer devices/mounts must be checked by their owners first.
        report["restart_verified"] = True
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("quick-check", "check", "load", "status", "verify-restart", "retire"))
    parser.add_argument("--confirm-engine-kernel", action="store_true")
    args = parser.parse_args()
    root, state = Path("/opt/ctg-modules"), Path("/state")
    try:
        manifest = validate(root)
        if args.command == "quick-check":
            result = {"contract": 1, "set": manifest["set"], "input_revision": manifest["input_revision"], "passed": True}
        elif args.command == "check":
            Kernel().admit(manifest)
            result = {"compatible_inputs": True, "preparation": "explicit load --confirm-engine-kernel required",
                      "loading_prerequisites": Kernel().permissions(),
                      "functional_support": "not established by this check"}
        elif args.command == "load":
            if not args.confirm_engine_kernel:
                raise ValueError("explicit --confirm-engine-kernel is required; restart may be needed")
            if Path("/proc/sys/kernel/modules_disabled").read_text().strip() != "0":
                raise ValueError("kernel module loading is disabled")
            result = load_modules(root, manifest, state, Kernel())
        else:
            result = state_report(state, Kernel(), args.command in ("verify-restart", "retire"))
            if args.command == "retire":
                if not args.confirm_engine_kernel:
                    raise ValueError("retire requires --confirm-engine-kernel after owned device/mount cleanup")
                with (state / "lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    result = state_report(state, Kernel(), True)
                    record = json.loads((state / "state.json").read_text())
                    save(state / ("retired-" + record["boot"] + ".json"), record)
                    (state / "state.json").unlink()
                    result["record_retired"] = True
        print(json.dumps(result, sort_keys=True))
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
