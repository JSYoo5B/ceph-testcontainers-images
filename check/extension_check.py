"""Check an extension image against its contract (docs/EXTENSIONS.md).

check() runs the requirement check of the extension, which its entry in
EXTENSIONS decides. With one of its functional tests it also runs that test in
a container of each target image, on this Docker engine and kernel.

netem: the probe runs without any capability or network, and the image's tc must
parse the rate and packet-fault options. A functional test first checks the
kernel with NET_ADMIN in a disposable namespace.

capture: the probe runs as the image's own user with NET_RAW alone, and tcpdump
must be refused without it. The traffic test captures between a peer and each
target on a private bridge.

blockio and insmoder: the probe runs as root without capabilities or network.
It opens no device, queries no kernel feature and inserts no module.

fs: the probe runs as root without capabilities or network. It formats sparse
files of its own container in every mode of fs-format.

clock: a file source that never runs. Its filesystem is read through the engine
without starting a container. The load test loads the interposer into python3 in
a container of each target.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import uuid

from check import role_check
from check import extension_capture as capture
from check import extension_clock as clock
from check import extension_netem as netem
from check import extension_runtime as runtime

HERE = Path(__file__).resolve().parent
HELPERS = HERE.parent / "extensions"
# Each extension's quick probe, the user that runs it and the capabilities it
# gets in a container without a network: the netem helper runs as root with
# none; the capture helper as the unprivileged user of its image with
# NET_RAW, which its tcpdump needs to start at all; the blockio, insmoder and fs
# helpers run as root with none. The clock helper runs nothing: its probe is the load script that runs
# in each target.
# A helper names the check level that gates its publication: the
# functional check for netem and capture, the quick check for blockio and
# insmoder, whose contracts are the presence of the executables and options
# their consumers run, for fs, whose probe exercises its modes, and for clock, whose contract is the files its consumer
# copies. The functional tests of a helper are listed in its tests.
# Each extension also names every check its quick probe must report: a probe
# that reports COMPLETE without one of them is incomplete, and publication
# requires each of them to pass.
QUICK_CHECKS = {
    "netem": ("path:sh", "path:sleep", "path:tc", "path:ip", "path:python3", "sleep-infinity", "version:tc",
              "version:ip", "json:tc-qdisc", "json:tc-filter", "json:ip-link", "json:ip-address", "json:ip-route",
              "netem-parser", "prio-parser", "u32-parser:ip", "u32-parser:ip6", "python-runtime", "writable:/tmp"),
    "capture": ("path:sh", "path:sleep", "path:tcpdump", "path:python3", "sleep-infinity", "version:tcpdump",
                "user:unprivileged", "file-capability:net_raw", "filter:compile", "filter:compile-ip6",
                "filter:invalid", "capture:loopback", "python-runtime", "writable:/tmp"),
    "blockio": ("path:sh", "path:sleep", "path:mv", "path:python3", "path:dmsetup", "path:losetup", "path:blockdev",
                "sleep-infinity", "cli:dmsetup", "cli:dmsetup-targets", "cli:losetup", "cli:blockdev", "version:losetup",
                "version:blockdev", "user:root", "python-runtime", "writable:/tmp"),
    "insmoder": ("path:sh", "path:python3", "path:insmod", "path:modinfo", "path:insmoder", "version:kmod",
                 "cli:modinfo", "cli:insmoder", "contract:refuses-missing-input", "user:root", "python-runtime",
                 "payload:none", "builder:none"),
    "fs": ("path:sh", "path:sleep", "path:dd", "path:blkid", "path:mkfs.ext4", "path:dumpe2fs", "path:e2fsck",
           "path:resize2fs", "path:mkfs.xfs", "path:xfs_info", "path:xfs_repair", "path:xfs_growfs",
           "path:mkfs.btrfs", "path:btrfs", "path:fs-format", "version:e2fsprogs", "version:xfsprogs",
           "version:btrfs-progs", "version:dd", "mode:normal-ext4", "mode:normal-xfs", "mode:normal-btrfs",
           "mode:fail-before-ext4", "mode:fail-before-xfs", "mode:fail-before-btrfs", "mode:fail-after-ext4",
           "mode:fail-after-xfs", "mode:fail-after-btrfs", "mode:stall-ext4", "mode:stall-xfs", "mode:stall-btrfs",
           "mode:default", "mode:refuses-unknown", "mode:fail-after-keeps-a-real-failure",
           "xfs:refuses-a-used-target", "tools:grow-ext4", "tools:inspect-xfs", "tools:inspect-btrfs"),
    "clock": ("file:manifest", "file:interposer", "interposer:single", "executables:none", "manifest",
              "manifest:default-build", "hash", "elf", "symbol:syscall", "glibc-bound"),
}
EXTENSIONS = {"netem": {"contract": "1", "probe": HELPERS / "netem" / "check-netem.sh", "user": "0:0",
                        "caps": (), "gate": "functional",
                        "tests": ("delay", "selectors", "rate", "packet-faults")},
              "capture": {"contract": "1", "probe": HELPERS / "capture" / "check-capture.sh",
                          "user": None, "caps": ("NET_RAW",), "gate": "functional", "tests": ("traffic",)},
              "blockio": {"contract": "1", "probe": HELPERS / "blockio" / "check-blockio.sh",
                          "user": "0:0", "caps": (), "gate": "quick", "tests": ()},
              "insmoder": {"contract": "1", "probe": HELPERS / "insmoder" / "check-insmoder.sh",
                           "user": "0:0", "caps": (), "gate": "quick", "tests": ()},
              "fs": {"contract": "1", "probe": HELPERS / "fs" / "check-fs.sh",
                     "user": "0:0", "caps": (), "gate": "quick", "tests": ()},
              "clock": {"contract": "1", "probe": clock.CLOCK_LOAD_SCRIPT,
                        "user": "0:0", "caps": (), "gate": "quick", "tests": ("load",)}}


def parse_probe(output, name):
    """The checks and versions of an extension probe, and whether it is complete."""
    checks, versions = role_check.parse_checks(output)
    if not checks:
        raise runtime.CheckError("The probe returned no checks")
    complete = "COMPLETE\t" + name in output.splitlines() and not probe_gaps(checks, name)
    return checks, versions, complete


def probe_gaps(checks, name):
    """The required quick checks of an extension that a probe did not report
    exactly once."""
    reported = [item["name"] for item in checks]
    return [check for check in QUICK_CHECKS[name] if reported.count(check) != 1]


def probe(extension, image, output):
    """Run the probe with its contract's capabilities and no network."""
    container = "ceph-extension-check-" + uuid.uuid4().hex
    log = output / "quick.log"
    try:
        # The contract asks for sh on PATH, not for /bin/sh. Without a user,
        # the image's own user runs the probe.
        user = EXTENSIONS[extension]["user"]
        caps = ["--cap-add=" + cap for cap in EXTENSIONS[extension]["caps"]]
        runtime.docker("create", "--name", container, "--label", runtime.LABEL + "=quick", "--pull=never",
                       "--network=none", "--cap-drop=ALL", *caps, *(["--user=" + user] if user else []),
                       "--interactive", "--platform", image["platform"], "--entrypoint=sh", image["image_id"], "-s")
        try:
            result = subprocess.run(["docker", "start", "--attach", "--interactive", container],
                                    input=EXTENSIONS[extension]["probe"].read_text(), capture_output=True,
                                    text=True, timeout=runtime.PROBE_TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise runtime.CheckError("The probe timed out", "timeout") from error
        log.write_text(result.stdout + result.stderr)
        stopped = role_check.start_failure(result)
        if stopped:
            message, kind = stopped
            raise runtime.CheckError(message, "image_unsupported" if kind == "missing_file" else kind)
        checks, versions, complete = parse_probe(result.stdout, extension)
        passed = result.returncode == 0 and complete and all(c["status"] == "passed" for c in checks)
        image.update(checks=checks, versions=versions, log=log.name, exit_code=result.returncode,
                     status="passed" if passed else "failed")
        if not complete:
            missing = probe_gaps(checks, extension)
            image["error"] = "The probe did not finish all checks" + (
                ": missing or repeated " + ", ".join(missing) if missing else "")
    finally:
        image["cleanup"] = runtime.remove_container(container)


# The local sources whose code determines an extension check's result, in a
# fixed order: this module, its shared services, each extension's
# checks and role_check.py, whose image inspection admits the helper and every
# target. The probes of EXTENSIONS follow them in the fingerprint.
CHECKER_SOURCES = tuple(HERE / name for name in ("extension_check.py", "extension_runtime.py", "extension_netem.py",
                                                 "extension_capture.py", "extension_clock.py", "role_check.py"))


def checker_sha256():
    """The fingerprint of the checker that wrote a report: its sources, then
    every extension's probe."""
    digest = hashlib.sha256()
    for source in CHECKER_SOURCES:
        digest.update(source.read_bytes())
    for extension in sorted(EXTENSIONS):
        digest.update(EXTENSIONS[extension]["probe"].read_bytes())
    return digest.hexdigest()


def result_lines(report, requirements=True):
    """The outcome for a reader, one line per requirement or scenario. A
    functional test shows only the failed requirements."""
    items = [item for item in report.get("image", {}).get("checks", [])
             if requirements or item["status"] != "passed"]

    def add(name, result):
        if result.get("status") in ("passed", "failed"):
            items.append(dict(result, name=name))

    add("kernel:netem", report.get("kernel", {}))
    for reference, result in report["targets"].items():
        add("target:" + reference, result)
    for profile, results in report.get("selectors", {}).items():
        for reference, result in results.items():
            add("selector:" + profile + " in " + reference, result)
    for name, key in (("rate", "rate"), ("packet-faults", "packet_faults")):
        profile = report.get(key, {})
        for stage in ("parser", "kernel"):
            add(name + ":" + stage, profile.get(stage, {}))
        for reference, result in profile.get("targets", {}).items():
            add(name + ":" + reference, result)
    return [role_check.result_line(item) for item in items]


def check(extension, image, platform=None, test=None, targets=(), output=None):
    """Whether a local image meets the contract of an extension and, with a
    test, whether that functional test passes in each target."""
    spec = EXTENSIONS[extension]
    if test is not None and test not in spec["tests"]:
        raise runtime.CheckError("The " + extension + " helper has no test " + repr(test))
    if bool(test) != bool(targets):
        raise runtime.CheckError("A functional test needs target images, and only a functional test takes them")
    request = runtime.Request(platform, test, tuple(targets))
    reference = image
    output = (output or Path("artifacts") / ("extension-check-" + uuid.uuid4().hex)).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise runtime.CheckError("Output directory must be empty: " + str(output))
    report = {"schema": 1, "extension": extension, "contract": spec["contract"], "test": test,
              "level": spec["gate"] if test else "quick", "status": "running",
              "started_at": datetime.now(timezone.utc).isoformat(), "checker_sha256": checker_sha256(),
              "targets": {}}
    runtime.save(output, report)
    try:
        image = role_check.inspect_image(reference, platform)
        metadata = json.loads(runtime.docker("image", "inspect", image["image_id"])[1])[0]
        labels = (metadata.get("Config") or {}).get("Labels") or {}
        image["labels"] = {key: value for key, value in labels.items() if key.startswith("io.ceph-testcontainers.")}
        report["image"] = image
        print("Checking " + extension + ": " + reference, flush=True)
        if extension == "clock":
            clock.clock_contract(request, image, report, output)
        else:
            check_probe(extension, request, image, report, output)
        report["status"] = "passed"
    except (role_check.CheckError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        report.update(status="failed", error=str(error) or type(error).__name__,
                      failure_kind=getattr(error, "kind", "checker_failure"))
    finally:
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        runtime.save(output, report)
        for line in result_lines(report, not test):
            print(line)
        print("Report: " + str(output / "extension-report.json"))
        subject = extension + (" " + test if test else "") + " " + reference
        print(("PASSED: " + subject) if report["status"] == "passed"
              else "FAILED: " + subject + ": " + report.get("error", "interrupted"), flush=True)
    return 0 if report["status"] == "passed" else 1


def check_probe(extension, request, image, report, output):
    """The probe of a helper that runs, then what its contract adds to it and
    the requested test. Failures raise."""
    probe(extension, image, output)
    runtime.save(output, report)
    if extension == "capture" and image["status"] == "passed":
        capture.quick(image, report, output)
    if image["status"] != "passed":
        raise runtime.CheckError(image.get("error") or "The image does not meet the " + extension + " contract",
                                 "image_unsupported")
    if image["cleanup"]["status"] != "passed":
        raise runtime.CheckError("Could not remove the quick probe container: "
                                 + "; ".join(image["cleanup"]["errors"]), "checker_failure")
    if extension == "netem":
        netem.parsers(request, image, report, output)
    if request.test:
        report["environment"] = runtime.environment()
        (capture if extension == "capture" else netem).functional(request, image, report, output)
    if extension == "netem":
        netem.profiles(request, image, report, output)
