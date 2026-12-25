"""Build one native role image cohort and check its image requirements.

The cohort must be available in the release catalogue, and the host must run
its source executables: a cohort that needs a newer x86-64 level than the CPU
offers is refused as environment_ineligible (exit 3) before any build,
distinct from a build or check failure. preflight.json records the decision.

The build and the image requirement (quick) check are the publication gate: a
failure in either fails the command. image/scenario.py runs one functional
scenario on the images that this command built or that --save kept.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import releases

sys.path.insert(0, str(Path(__file__).resolve().parent / "roles"))
import build as role_build

INELIGIBLE = 3
LOADER = '/lib64/ld-linux-x86-64.so.2'


class Ineligible(RuntimeError):
    pass


def loader_levels():
    """The glibc loader lists the x86-64 levels this CPU supports."""
    return subprocess.run([LOADER, '--help'], capture_output=True, text=True, check=True, timeout=60).stdout


def preflight(release, variant, architecture, probe=loader_levels):
    values = releases.release(release)[variant]
    if architecture not in values['architectures']:
        raise ValueError('The catalogue marks this cohort unavailable: ' + values['unavailable'][architecture])
    level = releases.cpu_baseline(release, variant, architecture)
    if level:
        try:
            supported = level + ' (supported, searched)' in probe()
        except (OSError, subprocess.SubprocessError) as error:
            raise Ineligible('Cannot establish ' + level + ' CPU support: ' + str(error)) from error
        if not supported:
            raise Ineligible(variant + ' ' + release + ' ' + architecture + ' requires an ' + level + ' CPU')


def checked_mgr_modules(output):
    """The MGR modules the requirement check of the built mgr-modules image
    must require, from its plan: every packaged module except those that
    cannot run in the source image either."""
    plan = json.loads((output/'build'/'plan.json').read_text())
    checked = role_build.checked_mgr_modules(plan, "mgr-modules")
    if not checked:
        raise RuntimeError("The build recorded no usable mgr-modules inventory")
    return checked


def image_tags(release, variant):
    """The local tag of each role image that a build of the cohort loads."""
    return {role: f'ceph-testcontainers:{variant}-{release}-{role}' for role in releases.roles(variant)}


def build_command(release, variant, architecture, output):
    # The check runs apart from the build, with the report path that stage reads.
    return ['make', 'role-images', 'VARIANT='+variant, 'CEPH_RELEASE='+release, 'PLATFORM=linux/'+architecture,
            'ROLE_OUTPUT='+str(output/'build'), 'ROLE_CHECK=none']


def check_command(release, variant, architecture, output, modules=()):
    """modules is the checked MGR inventory that the requirement check of the
    mgr-modules image must require."""
    return role_build.check_command(image_tags(release, variant), 'quick', output/'quick', modules, 'linux/'+architecture)


def main(argv=None, probe=loader_levels, execute=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', choices=tuple(releases.RELEASES), required=True)
    parser.add_argument('--variant', choices=releases.VARIANTS, required=True)
    parser.add_argument('--architecture', choices=releases.ARCHITECTURES, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--save', type=Path, metavar='TAR',
                        help='Also save the checked images for image/scenario.py in another job')
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=True)
    record = {'release': args.release, 'variant': args.variant, 'architecture': args.architecture}
    try:
        preflight(args.release, args.variant, args.architecture, probe)
    except Ineligible as error:
        record.update(status='environment_ineligible', reason=str(error))
        (args.output/'preflight.json').write_text(json.dumps(record, indent=2) + '\n')
        print('Environment ineligible: ' + str(error), file=sys.stderr)
        return INELIGIBLE
    except ValueError as error:
        record.update(status='unavailable', reason=str(error))
        (args.output/'preflight.json').write_text(json.dumps(record, indent=2) + '\n')
        print(error, file=sys.stderr)
        return 2
    record['status'] = 'passed'
    (args.output/'preflight.json').write_text(json.dumps(record, indent=2) + '\n')
    execute(build_command(args.release, args.variant, args.architecture, args.output), check=True)
    # The requirement check needs the inventory that the build packaged.
    modules = checked_mgr_modules(args.output) if 'mgr-modules' in releases.roles(args.variant) else ()
    execute(check_command(args.release, args.variant, args.architecture, args.output, modules), check=True)
    if args.save:
        execute(['docker', 'save', '--output', str(args.save), *image_tags(args.release, args.variant).values()], check=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
