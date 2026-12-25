#!/usr/bin/env python3
"""Run one functional scenario on the role images of one cohort.

  python3 image/scenario.py rbd-snapshot-mirror --release 18.2.8 --variant official

The images are the ones image/ci.py built or loaded locally. The scenario runs
with exactly the roles it needs, with the aggregate image and, for the
scenarios that use the baseline MGR modules, with the MGRs run from
mgr-modules. It is extra evidence: the requirement check alone decides whether
an image is acceptable (docs/RELEASES.md).
"""
import argparse
from pathlib import Path
import shlex
import subprocess
import sys

import ci
import extension_test
import releases

sys.path.insert(0, str(Path(__file__).with_name("functional")))
import suite  # noqa: E402
sys.path.insert(0, str(Path(__file__).with_name("roles")))
import contract  # noqa: E402

# Single-cluster scenarios that exercise the baseline MGR modules (cluster
# health, rbd_support and volumes) with the MGRs run from mgr-modules.
MGR_MODULES_SCENARIOS = ("cluster-lifecycle", "rbd", "cephfs")


def images(scenario, release, variant):
    """The role images that the scenario runs with."""
    roles = [role for role in contract.ROLES if role in contract.required([scenario])] + ["all"]
    if scenario in MGR_MODULES_SCENARIOS and "mgr-modules" in releases.roles(variant):
        roles.append("mgr-modules")
    tags = ci.image_tags(release, variant)
    return {role: tags[role] for role in roles}


def command(scenario, release, variant, architecture, output):
    return [sys.executable, str(Path(__file__).with_name("check.py")), "--full", "--scenario", scenario,
            "--platform", "linux/" + architecture,
            *(word for role, tag in images(scenario, release, variant).items() for word in ("--image", role + "=" + tag)),
            *(["--output-dir", str(output)] if output else [])]


def main(argv=None, execute=subprocess.run, probe=ci.loader_levels):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenario", choices=suite.SCENARIOS, metavar="scenario", help=", ".join(suite.SCENARIOS))
    parser.add_argument("--release", choices=tuple(releases.RELEASES), default=releases.DEFAULT, metavar="RELEASE")
    parser.add_argument("--variant", choices=releases.VARIANTS, default="official")
    parser.add_argument("--architecture", choices=releases.ARCHITECTURES, default=extension_test.native_architecture())
    parser.add_argument("--output-dir", type=Path, help="empty report directory")
    args = parser.parse_args(argv)
    ci.preflight(args.release, args.variant, args.architecture, probe)
    run = command(args.scenario, args.release, args.variant, args.architecture, args.output_dir)
    print("+ " + shlex.join(run), flush=True)
    return execute(run).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ci.Ineligible as error:
        print("Environment ineligible: " + str(error), file=sys.stderr)
        sys.exit(ci.INELIGIBLE)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
