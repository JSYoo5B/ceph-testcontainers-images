#!/usr/bin/env python3
"""Run one check of an extension helper: its requirement check, or one
functional test against one Ceph release.

  python3 image/extension_test.py netem check --image my-registry/netem:dev
  python3 image/extension_test.py netem packet-faults --release 18.2.0 --image my-registry/netem:dev

Both run image/extension_check.py on the helper with the options of that one
check; a functional test first pulls the release's target images. The
catalogue lists the releases that a helper supports, and a publication of the
helper runs every test on each of them (docs/EXTENSIONS.md). A published
release that does not list the helper yet can be tested; one that the helper
cannot work on is refused.
"""
import argparse
from pathlib import Path
import platform
import shlex
import subprocess
import sys

import extension_check
import extension_netem
import releases

# Each helper's functional tests, with the checker options that select them.
TESTS = {
    "netem": {
        "delay": ("--functional", "--delay"),
        "selectors": ("--functional", *(word for name in extension_netem.SELECTORS for word in ("--selector", name))),
        "rate": ("--functional", "--rate"),
        "packet-faults": ("--functional", "--packet-faults")},
    "capture": {"traffic": ("--functional",)},
    # The clock helper never runs: its interposer is loaded in each target.
    "clock": {"load": ()},
}
# The requirement check, and the options that complete it.
CHECK = "check"
CHECK_OPTIONS = {"netem": ("--rate", "--packet-faults")}


def native_architecture():
    return {"aarch64": "arm64", "arm64": "arm64"}.get(platform.machine(), "amd64")


def candidates(helper):
    """The published releases that a helper can be tested on."""
    return [name for name in releases.published() if not releases.helper_unsupported(name, helper)]


def admit(helper, test, release):
    if helper not in TESTS:
        raise ValueError("Helper " + repr(helper) + " has no functional test; choose one of " + ", ".join(TESTS))
    if test not in TESTS[helper]:
        raise ValueError("Unknown " + helper + " test " + repr(test) + "; choose one of " + ", ".join(TESTS[helper]))
    if release not in candidates(helper):
        reason = releases.helper_unsupported(release, helper) if release in releases.RELEASES else None
        raise ValueError("The " + helper + " helper cannot be tested on " + repr(release)
                         + (": " + reason.rstrip(".") if reason else "") + "; choose one of " + ", ".join(candidates(helper)))


def command(helper, test, release, architecture, image, output):
    """The checker command of one check, and the targets it needs locally."""
    if test == CHECK:
        options, targets = CHECK_OPTIONS.get(helper, ()), []
    else:
        admit(helper, test, release)
        options, targets = TESTS[helper][test], releases.helper_targets(helper, release)
    return [sys.executable, str(Path(__file__).with_name("extension_check.py")), "--extension", helper,
            "--image", image, "--platform", "linux/" + architecture, *options,
            *(word for target in targets for word in ("--target", target)),
            *(["--output-dir", str(output)] if output else [])], targets


def main(argv=None, execute=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("helper", choices=tuple(extension_check.EXTENSIONS))
    parser.add_argument("test", help="check, or a functional test: " + "; ".join(name + ": " + ", ".join(tests) for name, tests in TESTS.items()))
    parser.add_argument("--image", required=True, metavar="REF", help="the local helper image")
    parser.add_argument("--release", default=releases.DEFAULT, help="the published Ceph release of a functional test (default %(default)s)")
    parser.add_argument("--architecture", choices=releases.ARCHITECTURES, default=native_architecture())
    parser.add_argument("--output-dir", type=Path, help="empty report directory")
    args = parser.parse_args(argv)
    check, targets = command(args.helper, args.test, args.release, args.architecture, args.image, args.output_dir)
    for target in targets:
        execute(["docker", "pull", "--quiet", "--platform", "linux/" + args.architecture, target], check=True)
    print("+ " + shlex.join(check), flush=True)
    return execute(check).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
