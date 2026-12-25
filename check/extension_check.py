#!/usr/bin/env python3
"""Check an opt-in extension image against its contract (docs/EXTENSIONS.md).

The quick check (default) runs the extension's probe in the image without any
capability or network. The functional check (--functional) also checks this
Docker engine: the kernel feature with NET_ADMIN in a disposable namespace,
then, with --delay or without any other profile, a delay that the helper
applies, changes and removes inside the network namespace of a container from
each --target image. Each --selector adds a selector profile of the contract:
a delay and a loss that only the selected peers, families and ports of a
target's egress get, and the lifecycle of the owned qdisc and filter
hierarchy. --rate adds the optional bandwidth profile:
whether the image's tc parses netem's rate and queue limit (without any
capability), and with --functional whether this engine's kernel keeps them and
a rate limits only the selected peers of each target's egress.
--packet-faults adds the optional packet-fault profile in the same stages:
netem's reorder, duplicate and corrupt with correlations, and with
--functional each fault's effect on the selected peers of each target's
egress, observed in the receiver's kernel counters.

For the packet-capture helper, --functional runs a capture scenario with each
--target: a helper in the target container's namespace on a private bridge,
as the image's own user with NET_RAW alone, captures TCP between a peer and
that namespace with an explicit interface, filter and snaplen. It checks the
readiness line, the selected flow in both directions without an excluded
flow, a stop by SIGTERM with the file flushed and the statistics, a valid
empty capture, the packet bound, and that an invalid filter, a missing
interface and a missing NET_RAW are refused, each with its own kind.

The blockio helper has only a quick check, which is also its publication
gate: root, no capabilities or network, and user-space help/version and Python
supervision checks only. It never opens host devices or queries the kernel
device-mapper targets.

The insmoder helper also has only a quick check, its publication gate: root,
no capabilities, network, module input or state, its executables and help, a
refusal without a plan, and no module payload or compiler in the image. It
never queries the kernel or inserts a module.

The clock helper is a file source that never runs. Its quick check, which is
also its publication gate, reads the image's filesystem through the engine
without starting a container: exactly one interposer, the libfaketime default
build, with its manifest and the manifest's hash, no executable, no exported
syscall() and no glibc symbol version above the stated bound. Each --target
(a Ceph image) then gets the interposer copied into a container of it, as a
module places it, and python3 there must show a +0 and a +3600 timestamp file
in its public realtime clock while CLOCK_MONOTONIC stays unchanged.

The clock-probe helper, a retained research helper that is not published,
has only the quick check: its probe runs as root without capabilities or
network and checks the compiler, the build manifest of the two pinned
libfaketime builds, and that each build loads and shifts one clock path of one
process.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import uuid

import check
import extension_capture as capture
import extension_clock as clock
import extension_netem as netem
import extension_runtime as runtime

HERE = Path(__file__).resolve().parent
# Each extension's quick probe, the user that runs it and the capabilities it
# gets in a container without a network: the netem helper runs as root with
# none; the capture helper as the unprivileged user of its image with
# NET_RAW, which its tcpdump needs to start at all; the clock-probe helper runs
# as root with none; the blockio and insmoder helpers also run as root with
# none. The clock helper runs nothing: its probe is the load script that runs
# in each target.
# A published helper names the check level that gates its publication: the
# functional check for netem and capture, the quick check for blockio and
# insmoder, whose contracts are the presence of the executables and options
# their consumers run, and for clock, whose contract is the files its consumer
# copies.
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
    "clock-probe": ("path:sh", "path:sleep", "path:python3", "path:gcc", "path:nm", "path:clock-probe-build-info",
                    "sleep-infinity", "version:gcc", "python-runtime", "writable:/tmp", "manifest",
                    "symbol:syscall", "load:shift"),
    "insmoder": ("path:sh", "path:python3", "path:insmod", "path:modinfo", "path:insmoder", "version:kmod",
                 "cli:modinfo", "cli:insmoder", "contract:refuses-missing-input", "user:root", "python-runtime",
                 "payload:none", "builder:none"),
    "clock": ("file:manifest", "file:interposer", "interposer:single", "executables:none", "manifest",
              "manifest:default-build", "hash", "elf", "symbol:syscall", "glibc-bound"),
}
EXTENSIONS = {"netem": {"contract": "1", "probe": HERE / "extensions" / "netem" / "check-netem.sh", "user": "0:0",
                        "caps": (), "published": True, "gate": "functional"},
              "capture": {"contract": "1", "probe": HERE / "extensions" / "capture" / "check-capture.sh",
                          "user": None, "caps": ("NET_RAW",), "published": True, "gate": "functional"},
              "blockio": {"contract": "1", "probe": HERE / "extensions" / "blockio" / "check-blockio.sh",
                          "user": "0:0", "caps": (), "published": True, "gate": "quick"},
              "insmoder": {"contract": "1", "probe": HERE / "extensions" / "insmoder" / "check-insmoder.sh",
                           "user": "0:0", "caps": (), "published": True, "gate": "quick"},
              "clock": {"contract": "1", "probe": clock.CLOCK_LOAD_SCRIPT,
                        "user": "0:0", "caps": (), "published": True, "gate": "quick"},
              "clock-probe": {"contract": "1", "probe": HERE / "extensions" / "clock-probe" / "check-clock-probe.sh",
                              "user": "0:0", "caps": (), "published": False}}
# The helpers that image/publish.py publishes, each gated by its own check on
# both architectures.
PUBLISHED = tuple(name for name, spec in EXTENSIONS.items() if spec["published"])
# The checks that exist only for the netem helper.
NETEM_ONLY = ("delay", "selector", "rate", "packet_faults")


def rate_kbit(value):
    """A rate in kbit/s from 64 kbit/s to 10 Gbit/s; whole kbit/s are whole bytes per second."""
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("must be a whole number of kbit/s") from error
    if not 64 <= number <= 10000000:
        raise argparse.ArgumentTypeError("must be from 64 to 10000000 kbit/s")
    return number


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extension", choices=tuple(EXTENSIONS), required=True)
    parser.add_argument("--image", required=True, metavar="REF", help="Extension helper image")
    parser.add_argument("--platform", choices=("linux/arm64", "linux/amd64"),
                        help="Reject other platforms; otherwise record each local image's platform")
    parser.add_argument("--functional", action="store_true",
                        help="Also check the kernel feature and the selected profiles inside each target's namespace")
    parser.add_argument("--target", action="append", default=[], metavar="REF",
                        help="With --functional, a Ceph image whose container namespace the helper joins; for "
                             "clock, a Ceph image that the interposer is loaded in; repeat")
    parser.add_argument("--delay", action="store_true",
                        help="With --functional, check the delay scenario in each target; it also runs when no "
                             "--selector, --rate or --packet-faults is given")
    parser.add_argument("--selector", action="append", default=[], choices=tuple(netem.SELECTORS),
                        help="With --functional, also check a selector profile in each target; repeat")
    parser.add_argument("--rate", action="store_true",
                        help="Also check the optional bandwidth profile: tc's netem rate and queue limit, and with "
                             "--functional the kernel and a rate in each target")
    parser.add_argument("--rate-kbit", type=rate_kbit, default=16000, metavar="KBIT",
                        help="With --rate and --functional, the rate of the target scenario in kbit/s (default 16000)")
    parser.add_argument("--packet-faults", action="store_true",
                        help="Also check the optional packet-fault profile: tc's netem reorder, duplicate and corrupt "
                             "with correlations, and with --functional the kernel and each fault in each target")
    parser.add_argument("--delay-ms", type=check.positive_number, default=200, metavar="MS")
    parser.add_argument("--capture-experiments", action="store_true",
                        help="With --functional for capture: also run the end-state experiments, which never gate")
    parser.add_argument("--output-dir", type=Path, help="Fresh report directory (default: artifacts/extension-check-UUID)")
    parser.add_argument("--probe-timeout", type=check.positive_number, default=120, metavar="SECONDS")
    args = parser.parse_args(argv)
    if args.extension == "clock" and args.functional:
        parser.error("--extension clock has only the quick check; its --target images get the interposer loaded")
    if args.target and not args.functional and args.extension != "clock":
        parser.error("--target requires --functional")
    if args.functional and not args.target:
        parser.error("--functional requires at least one --target")
    if (args.selector or args.delay) and not args.functional:
        parser.error("--delay and --selector require --functional")
    if args.extension in ("clock-probe", "blockio", "insmoder") and (args.functional or args.target):
        parser.error("--extension " + args.extension + " has only the quick check; --functional and --target belong to "
                     "netem and capture")
    if args.extension != "netem" and any(getattr(args, option) for option in NETEM_ONLY):
        parser.error("--extension " + args.extension + " has no --delay, --selector, --rate or --packet-faults; "
                     "they belong to netem")
    if args.image.startswith("-") or any(target.startswith("-") for target in args.target):
        parser.error("image references cannot start with -")
    return args


def parse_probe(output, name):
    """CHECK, FAILURE and VERSION lines of an extension probe."""
    checks, versions, failures = [], {}, {}
    for line in output.splitlines():
        fields = line.split("\t", 2)
        if len(fields) != 3:
            continue
        if fields[0] == "CHECK":
            checks.append({"name": fields[2], "status": fields[1]})
        elif fields[0] == "FAILURE":
            failures[fields[2]] = fields[1]
        elif fields[0] == "VERSION":
            versions[fields[1]] = fields[2]
    if not checks:
        raise runtime.CheckError("The probe returned no checks")
    for item in checks:
        if item["status"] != "passed":
            item.update(failure_stage="quick:" + item["name"],
                        failure_kind=failures.get(item["name"], "quick_failure"))
    complete = "COMPLETE\t" + name in output.splitlines() and not probe_gaps(checks, name)
    return checks, versions, complete


def probe_gaps(checks, name):
    """The required quick checks of an extension that a probe did not report
    exactly once."""
    reported = [item["name"] for item in checks]
    return [check for check in QUICK_CHECKS[name] if reported.count(check) != 1]


def probe(extension, image, args, output):
    """Run the probe with no capabilities and no network."""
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
                                    text=True, timeout=args.probe_timeout)
        except subprocess.TimeoutExpired as error:
            raise runtime.CheckError("The probe timed out", "timeout") from error
        log.write_text(result.stdout + result.stderr)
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
# fixed order: this command line, its shared services, each extension's
# checks and check.py, whose image inspection admits the helper and every
# target. The probes of EXTENSIONS follow them in the fingerprint.
CHECKER_SOURCES = tuple(HERE / name for name in ("extension_check.py", "extension_runtime.py", "extension_netem.py",
                                                 "extension_capture.py", "extension_clock.py", "check.py"))


def checker_sha256():
    """The fingerprint of the checker that wrote a report: its sources, then
    every extension's probe."""
    digest = hashlib.sha256()
    for source in CHECKER_SOURCES:
        digest.update(source.read_bytes())
    for extension in sorted(EXTENSIONS):
        digest.update(EXTENSIONS[extension]["probe"].read_bytes())
    return digest.hexdigest()


def main(argv=None):
    args = arguments(argv)
    output = (args.output_dir or Path("artifacts") / ("extension-check-" + uuid.uuid4().hex)).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.iterdir()):
        raise runtime.CheckError("Output directory must be empty: " + str(output))
    report = {"schema": 1, "extension": args.extension, "contract": EXTENSIONS[args.extension]["contract"],
              "level": "functional" if args.functional else "quick", "status": "running",
              "started_at": datetime.now(timezone.utc).isoformat(), "checker_sha256": checker_sha256(),
              "delay_ms": args.delay_ms, "targets": {}}
    if args.rate:
        report["rate"] = {"status": "pending"}
    if args.packet_faults:
        report["packet_faults"] = {"status": "pending"}
    runtime.save(output, report)
    try:
        image = check.inspect_image(args.image, args.platform)
        metadata = json.loads(runtime.docker("image", "inspect", image["image_id"])[1])[0]
        labels = (metadata.get("Config") or {}).get("Labels") or {}
        image["labels"] = {key: value for key, value in labels.items() if key.startswith("io.ceph-testcontainers.")}
        report["image"] = image
        print("Checking the " + args.extension + " contract: " + args.image, flush=True)
        if args.extension == "clock":
            clock.clock_contract(args, image, report, output)
            return 0 if report["status"] == "passed" else 1
        probe(args.extension, image, args, output)
        runtime.save(output, report)
        if args.extension == "capture" and image["status"] == "passed":
            capture.quick(image, report, output)
        if image["status"] != "passed":
            raise runtime.CheckError("The image does not meet the " + args.extension + " contract; see quick.log",
                                     "image_unsupported")
        if image["cleanup"]["status"] != "passed":
            raise runtime.CheckError("Could not remove the quick probe container: "
                                     + "; ".join(image["cleanup"]["errors"]), "checker_failure")
        if args.extension == "netem":
            netem.parsers(args, image, report, output)
        if args.functional:
            report["environment"] = runtime.environment()
            if args.extension == "capture":
                capture.functional(args, image, report, output)
            else:
                netem.functional(args, image, report, output)
        if args.extension == "netem":
            netem.profiles(args, image, report, output)
        report["status"] = "passed"
    except (check.CheckError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        report.update(status="failed", error=str(error) or type(error).__name__,
                      failure_kind=getattr(error, "kind", "checker_failure"))
        print(report["error"], file=sys.stderr)
    finally:
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        runtime.save(output, report)
        print("Extension check: " + report["status"], flush=True)
        print("Report: " + str(output / "extension-report.json"), flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (check.CheckError, OSError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
