"""Run one functional scenario on the role images of one cohort.

  python3 -m ci.scenario rbd-snapshot-mirror --release 18.2.8 --variant official

The images are the ones ci/cohort.py built or loaded locally. The scenario runs
with exactly the roles it needs, with the aggregate image and, for the
scenarios that use the baseline MGR modules, with the MGRs run from
mgr-modules. It is extra evidence: the requirement check alone decides whether
an image is acceptable (docs/MAINTAINING.md).
"""
import argparse
from pathlib import Path
import shlex
import subprocess
import sys

from catalog import releases
from check.functional import suite
from ci import cohort
from roles import contract

# Single-cluster scenarios that exercise the baseline MGR modules (cluster
# health, rbd_support and volumes) with the MGRs run from mgr-modules.
MGR_MODULES_SCENARIOS = ("cluster-lifecycle", "rbd", "cephfs")


def images(scenario, release, variant):
    """The role images that the scenario runs with."""
    tags = cohort.image_tags(release, variant)
    roles = [role for role in contract.ROLES if role in contract.required([scenario])]
    missing = [role for role in roles if role not in tags]
    if missing:
        raise ValueError(scenario + " needs roles that " + variant + " does not have: " + ", ".join(missing))
    roles += [role for role in ("all",) if role in tags]
    if scenario in MGR_MODULES_SCENARIOS and "mgr-modules" in releases.roles(variant):
        roles.append("mgr-modules")
    return {role: tags[role] for role in roles}


def command(scenario, release, variant, architecture, output):
    return [str(cohort.BIN / "test-roles"), scenario,
            *(role + "=" + tag for role, tag in images(scenario, release, variant).items()),
            "--platform", "linux/" + architecture, *(["--output-dir", str(output)] if output else [])]


def main(argv=None, execute=subprocess.run, probe=cohort.loader_levels):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenario", choices=suite.SCENARIOS, metavar="scenario", help=", ".join(suite.SCENARIOS))
    parser.add_argument("--release", choices=tuple(releases.RELEASES), default=releases.DEFAULT, metavar="RELEASE")
    parser.add_argument("--variant", choices=releases.VARIANTS, default="official")
    parser.add_argument("--architecture", choices=releases.ARCHITECTURES, default=releases.native_architecture())
    parser.add_argument("--output-dir", type=Path, help="empty report directory")
    args = parser.parse_args(argv)
    cohort.preflight(args.release, args.variant, args.architecture, probe)
    run = command(args.scenario, args.release, args.variant, args.architecture, args.output_dir)
    print("+ " + shlex.join(run), flush=True)
    return execute(run).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except cohort.Ineligible as error:
        print("Environment ineligible: " + str(error), file=sys.stderr)
        sys.exit(cohort.INELIGIBLE)
    except (ValueError, OSError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
