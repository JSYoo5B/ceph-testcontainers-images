#!/usr/bin/env python3
"""Insert operator-supplied kernel modules and observe what remains resident.

The contract (docs/EXTENSIONS.md, insmoder helper contract 1): the caller
places a plan and its module files in a read-only /input volume and keeps a
durable journal in a writable /state volume. The helper checks the request
against the running kernel, inserts the modules in the plan's order and
reports per-module outcomes. It never unloads a module, downloads or builds
one, changes kernel policy or restarts the engine.
"""
import argparse
import errno
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import time

CONTRACT = 1
PLAN = "modules.json"
JOURNAL = "journal.json"
MAX_MODULES = 32
MAX_MODULE_BYTES = 64 * 1024 * 1024
INSERT_TIMEOUT = 60
NAME = re.compile(r"[A-Za-z0-9_]{1,56}")
FILE = re.compile(r"[A-Za-z0-9_.+-]{1,120}\.ko")
SHA256 = re.compile(r"[0-9a-f]{64}")
# ELF e_machine values of the platforms the reference image is built for.
MACHINES = {"x86_64": 62, "aarch64": 183, "arm64": 183}
# Exit codes: the outcome classes a caller distinguishes without parsing text.
OK, REFUSED, INSERTION_FAILED, UNCERTAIN = 0, 2, 3, 4
DENIED = ("Operation not permitted", "Key was rejected", "Required key not available")


class Refused(Exception):
    """The request was refused before any insertion."""

    def __init__(self, reason, kind="invalid_input"):
        super().__init__(reason)
        self.kind = kind


class Host:
    """The running kernel, observed directly. Tests substitute this boundary."""

    def release(self):
        return platform.release()

    def machine(self):
        return platform.machine()

    def boot(self):
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def resident(self, name):
        return Path("/sys/module", name).is_dir()

    def modules(self):
        return sorted(p.name for p in Path("/sys/module").iterdir())

    def taint(self):
        return Path("/proc/sys/kernel/tainted").read_text().strip()

    def modinfo(self, path):
        fields = {}
        for field in ("name", "vermagic", "depends"):
            result = subprocess.run(["modinfo", "-F", field, str(path)], capture_output=True, text=True,
                                    timeout=30, check=False)
            if result.returncode:
                raise Refused("modinfo cannot read " + path.name + ": " + result.stderr.strip())
            fields[field] = result.stdout.strip()
        return fields

    def insert(self, path):
        result = subprocess.run(["insmod", str(path)], capture_output=True, text=True, timeout=INSERT_TIMEOUT,
                                check=False)
        return result.returncode, result.stderr.strip()

    def module_unload(self):
        """CONFIG_MODULE_UNLOAD of the running kernel, when it publishes its configuration."""
        try:
            config = gzip.decompress(Path("/proc/config.gz").read_bytes()).decode()
        except OSError:
            return "unknown"
        if "CONFIG_MODULE_UNLOAD=y" in config.splitlines():
            return "y"
        return "n" if "# CONFIG_MODULE_UNLOAD is not set" in config.splitlines() else "unknown"

    def prerequisites(self):
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
        return {"initial_user_namespace": os.stat("/proc/self/ns/user").st_ino == os.stat("/proc/1/ns/user").st_ino,
                "cap_sys_module": bool(int(status["CapEff"].strip(), 16) & (1 << 16)),
                "modules_enabled": Path("/proc/sys/kernel/modules_disabled").read_text().strip() == "0"}


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def elf_problem(path, machine):
    """A relocatable 64-bit ELF object for the running machine, or the reason it is not."""
    with path.open("rb") as handle:
        header = handle.read(20)
    if len(header) < 20 or header[:4] != b"\x7fELF":
        return "not an ELF file"
    if header[4] != 2 or header[5] != 1:
        return "not a 64-bit little-endian ELF file"
    if int.from_bytes(header[16:18], "little") != 1:
        return "not a relocatable object"
    expected = MACHINES.get(machine)
    if expected is None or int.from_bytes(header[18:20], "little") != expected:
        return "built for another machine than " + machine
    return None


def read_plan(root):
    """The plan's structure and the identity of its files, before any kernel query."""
    root = Path(root)
    path = root / PLAN
    if not root.is_dir() or not path.is_file() or path.is_symlink():
        raise Refused("no plan: mount the module input read-only at /input with " + PLAN)
    try:
        plan = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise Refused("unreadable plan: " + str(error)) from None
    if not isinstance(plan, dict) or plan.get("contract") != CONTRACT:
        raise Refused("plan must declare contract " + str(CONTRACT))
    if set(plan) - {"contract", "modules", "provenance"}:
        raise Refused("plan has unknown fields: " + ", ".join(sorted(set(plan) - {"contract", "modules", "provenance"})))
    modules = plan.get("modules")
    if not isinstance(modules, list) or not 1 <= len(modules) <= MAX_MODULES:
        raise Refused("plan must list 1 to " + str(MAX_MODULES) + " modules")
    names, files = set(), set()
    for module in modules:
        if not isinstance(module, dict) or set(module) != {"name", "file", "sha256"}:
            raise Refused("each module needs exactly name, file and sha256")
        name, file, digest = module["name"], module["file"], module["sha256"]
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in names:
            raise Refused("invalid or repeated module name: " + repr(name))
        if not isinstance(file, str) or not FILE.fullmatch(file) or file in files:
            raise Refused("invalid or repeated module file: " + repr(file))
        if not isinstance(digest, str) or not SHA256.fullmatch(digest):
            raise Refused("invalid sha256 for " + name)
        names.add(name)
        files.add(file)
    present = {p.name for p in root.iterdir()}
    if present != files | {PLAN}:
        unexpected, missing = sorted(present - files - {PLAN}), sorted(files - present)
        raise Refused("input files differ from the plan: unexpected " + str(unexpected) + ", missing " + str(missing))
    for module in modules:
        payload = root / module["file"]
        if payload.is_symlink() or not payload.is_file():
            raise Refused("module file is not a regular file: " + module["file"])
        if payload.stat().st_size > MAX_MODULE_BYTES:
            raise Refused("module file exceeds " + str(MAX_MODULE_BYTES) + " bytes: " + module["file"])
        if sha256(payload) != module["sha256"]:
            raise Refused("module file differs from its plan sha256: " + module["file"])
    return plan


def check_target(root, plan, host):
    """The checks against the running kernel that can refuse a request.
    The kernel's own admission (symbol versions, signatures, BTF) still
    decides each insertion; passing these does not establish compatibility."""
    release, machine = host.release(), host.machine()
    earlier = set()
    resident = set(host.modules())
    for module in plan["modules"]:
        payload = Path(root) / module["file"]
        problem = elf_problem(payload, machine)
        if problem:
            raise Refused(module["file"] + ": " + problem, "incompatible_input")
        info = host.modinfo(payload)
        if info["name"].replace("-", "_") != module["name"]:
            raise Refused(module["file"] + " declares module " + repr(info["name"]))
        if info["vermagic"].split()[:1] != [release]:
            raise Refused(module["name"] + " was built for " + repr(info["vermagic"]) + ", not " + release,
                          "incompatible_input")
        for dependency in filter(None, info["depends"].replace("-", "_").split(",")):
            if dependency not in earlier and dependency not in resident:
                raise Refused(module["name"] + " depends on " + dependency +
                              ", which is neither earlier in the plan nor resident", "missing_dependency")
        earlier.add(module["name"])
    return {"release": release, "machine": machine}


def save(path, value):
    """Write durably before the kernel is entered."""
    temporary = path.with_name(path.name + ".tmp")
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


def open_journal(state, host):
    path = Path(state) / JOURNAL
    if path.exists():
        journal = json.loads(path.read_text())
        if journal.get("contract") != CONTRACT:
            raise Refused("unknown journal contract in " + str(path), "state_conflict")
        return path, journal
    return path, {"contract": CONTRACT, "boot": host.boot(), "release": host.release(),
                  "baseline": {"modules": host.modules(), "taint": host.taint()}, "modules": {}, "attempts": []}


def reconcile(journal, host):
    """Resolve interrupted insertions by observation. The outcome stays
    uncertain: residency after an interruption does not show which binary
    the kernel holds."""
    for name, record in journal["modules"].items():
        if record["phase"] == "intent":
            resident = host.resident(name)
            record.update(phase="resident" if resident else "absent", outcome="uncertain",
                          observed_at=time.time())


def classify(status, error, resident):
    if status == 0 and resident:
        return "inserted"
    if resident:
        return "uncertain"
    if any(text in error for text in DENIED):
        return "denied"
    return "failed"


def load(root, state, host):
    plan = read_plan(root)
    target = check_target(root, plan, host)
    state = Path(state)
    if not state.is_dir() or not os.access(state, os.W_OK):
        raise Refused("mount a writable state volume at /state", "state_conflict")
    with (state / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EAGAIN, errno.EACCES):
                raise Refused("another insmoder holds this state volume", "busy") from None
            raise
        path, journal = open_journal(state, host)
        boot = host.boot()
        if journal["boot"] != boot:
            raise Refused("the journal records an earlier boot: run verify-restart and retire first", "state_conflict")
        reconcile(journal, host)
        attempt = {"plan_sha256": sha256(Path(root) / PLAN), "provenance": plan.get("provenance"),
                   "target": target, "started_at": time.time(), "modules": []}
        journal["attempts"].append(attempt)
        save(path, journal)
        entered = False
        try:
            result = "complete"
            for module in plan["modules"]:
                name = module["name"]
                record = journal["modules"].get(name)
                entry = {"name": name, "sha256": module["sha256"]}
                attempt["modules"].append(entry)
                if host.resident(name):
                    if record and record["phase"] == "resident" and record.get("outcome") == "inserted":
                        if record["sha256"] != module["sha256"]:
                            entry["outcome"] = "refused"
                            entry["error"] = "a different file was inserted earlier in this boot; replacement needs a restart"
                            result = "partial" if inserted(attempt) else "failed"
                            save(path, journal)
                            break
                        entry["outcome"] = "owned_resident"
                    elif record and record["phase"] == "resident":
                        # An interrupted insertion of this setup left it resident.
                        entry["outcome"] = "resident_after_interruption"
                    else:
                        # Name presence alone: the binary, its origin and its
                        # parameters are not established.
                        entry["outcome"] = "already_resident"
                    save(path, journal)
                    continue
                if host.boot() != boot:
                    entry["outcome"] = "refused"
                    entry["error"] = "the engine restarted during setup"
                    result = "uncertain"
                    save(path, journal)
                    break
                journal["modules"][name] = {"sha256": module["sha256"], "phase": "intent", "outcome": "uncertain",
                                            "file": module["file"], "boot": boot}
                entry["outcome"] = "uncertain"
                save(path, journal)
                entered = True
                try:
                    status, error = host.insert(Path(root) / module["file"])
                except (OSError, subprocess.TimeoutExpired) as failure:
                    entry["error"] = "insertion interrupted: " + str(failure)
                    save(path, journal)
                    result = "uncertain"
                    break
                resident = host.resident(name)
                outcome = classify(status, error, resident)
                journal["modules"][name].update(phase="resident" if resident else "absent", outcome=outcome,
                                                status=status, error=error)
                entry.update(outcome=outcome, status=status, error=error)
                save(path, journal)
                if outcome != "inserted":
                    result = "uncertain" if outcome == "uncertain" else ("partial" if inserted(attempt) else "failed")
                    break
            attempt.update(result=result, finished_at=time.time())
            save(path, journal)
            return {"contract": CONTRACT, "result": result, "attempt": attempt, "report": report(journal, host)}
        except (OSError, ValueError, subprocess.SubprocessError) as failure:
            if not entered:
                raise
            return after_insertion_failure(path, journal, attempt, host, failure)


def after_insertion_failure(path, journal, attempt, host, failure):
    """A failure once an insertion has begun (writing the journal, reading
    residency) is never a refusal: the kernel may already hold modules of this
    attempt. Report it as uncertain with whatever is known."""
    attempt.update(result="uncertain", error="failed after insertion began: " + str(failure),
                   finished_at=time.time())
    output = {"contract": CONTRACT, "result": "uncertain", "attempt": attempt, "journal_persisted": True}
    try:
        save(path, journal)
    except OSError as error:
        output.update(journal_persisted=False, journal_error=str(error))
    try:
        output["report"] = report(journal, host)
    except (OSError, ValueError) as error:
        output["report_error"] = str(error)
    return output


def inserted(attempt):
    return any(entry.get("outcome") == "inserted" for entry in attempt["modules"])


def report(journal, host):
    """What setup added in the recorded boot and what is resident now."""
    current = host.boot()
    added = sorted(name for name, record in journal["modules"].items() if record["phase"] in ("intent", "resident"))
    same = journal["boot"] == current
    return {"recorded_boot": journal["boot"], "current_boot": current, "same_boot": same,
            "added": added, "resident_now": {name: host.resident(name) for name in sorted(journal["modules"])},
            "unresolved": sorted(name for name, record in journal["modules"].items() if record["outcome"] == "uncertain"),
            "restart_required": same and bool(added), "module_unload": host.module_unload(),
            "unload": "not supported: insmoder inserts and observes only",
            "already_resident_origin": "not established"}


def status(state, host):
    path = Path(state) / JOURNAL
    if not path.is_file():
        raise Refused("no journal in the state volume", "state_conflict")
    journal = json.loads(path.read_text())
    return {"contract": CONTRACT, "result": "observed", "journal": journal, "report": report(journal, host),
            "current_baseline": {"modules": host.modules(), "taint": host.taint()}}


def verify_restart(state, host):
    observed = status(state, host)
    summary = observed["report"]
    remaining = [name for name in summary["added"] if host.resident(name)]
    verified = not summary["same_boot"] and not remaining
    observed.update(result="restart_verified" if verified else "restart_not_verified", remaining=remaining)
    return observed


def retire(state, host):
    state = Path(state)
    with (state / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("another insmoder holds this state volume", "busy") from None
        observed = verify_restart(state, host)
        if observed["result"] != "restart_verified":
            return observed
        journal = observed["journal"]
        save(state / ("retired-" + journal["boot"] + ".json"), journal)
        (state / JOURNAL).unlink()
        observed["result"] = "retired"
        return observed


def main(argv=None, host=None, input_root="/input", state="/state"):
    parser = argparse.ArgumentParser(prog="insmoder", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "load", "status", "verify-restart", "retire"))
    parser.add_argument("--confirm-engine-kernel", action="store_true",
                        help="load: confirm VM-wide insertion that only a VM restart clears")
    args = parser.parse_args(argv)
    host = host or Host()
    code = OK
    try:
        if args.command == "check":
            plan = read_plan(input_root)
            target = check_target(input_root, plan, host)
            prerequisites = host.prerequisites()
            output = {"contract": CONTRACT, "result": "checked" if all(prerequisites.values()) else "refused",
                      "kind": None if all(prerequisites.values()) else "denied", "target": target, "prerequisites": prerequisites,
                      "module_unload": host.module_unload(),
                      "functional_support": "not established by this check"}
            code = OK if all(prerequisites.values()) else REFUSED
        elif args.command == "load":
            if not args.confirm_engine_kernel:
                raise Refused("load needs --confirm-engine-kernel: inserted modules stay until the VM restarts",
                              "not_confirmed")
            prerequisites = host.prerequisites()
            if not all(prerequisites.values()):
                raise Refused("loading prerequisites missing: " + json.dumps(prerequisites, sort_keys=True),
                              "denied")
            output = load(input_root, state, host)
            code = {"complete": OK, "partial": INSERTION_FAILED, "failed": INSERTION_FAILED,
                    "uncertain": UNCERTAIN}[output["result"]]
        elif args.command == "status":
            output = status(state, host)
        elif args.command == "verify-restart":
            output = verify_restart(state, host)
            code = OK if output["result"] == "restart_verified" else INSERTION_FAILED
        else:
            output = retire(state, host)
            code = OK if output["result"] == "retired" else INSERTION_FAILED
    except Refused as refusal:
        output = {"contract": CONTRACT, "result": "refused", "kind": refusal.kind, "reason": str(refusal)}
        code = REFUSED
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        output = {"contract": CONTRACT, "result": "refused", "kind": "helper_error", "reason": str(error)}
        code = REFUSED
    print(json.dumps(output, sort_keys=True))
    return code


if __name__ == "__main__":
    sys.exit(main())
