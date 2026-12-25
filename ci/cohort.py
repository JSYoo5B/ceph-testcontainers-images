"""Build one native role image cohort and check its image requirements.

The cohort must be available in the release catalogue, and the host must run
its source executables: a cohort that needs a newer x86-64 level than the CPU
offers is refused as environment_ineligible (exit 3) before any build,
distinct from a build or check failure. preflight.json records the decision.

The build and the image requirement (quick) check are the publication gate: a
failure in either fails the command. Each role has its own check report,
quick/<role>/check-report.json. ci/scenario.py runs one functional
scenario on the images that this command built or that --save kept.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from catalog import releases
from distros import source
from roles import extract

BIN = Path(__file__).resolve().parents[1] / 'bin'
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
    checked = extract.checked_mgr_modules(plan, "mgr-modules")
    if not checked:
        raise RuntimeError("The build recorded no usable mgr-modules inventory")
    return checked


def image_tags(release, variant):
    """The local tag of each role image that a build of the cohort loads."""
    return {role: f'ceph-testcontainers:{variant}-{release}-{role}' for role in releases.roles(variant)}


def build_commands(release, variant, architecture, output):
    """The commands that build the role images: the official source is the
    catalogue's pinned native child, any other source is built first."""
    platform = ['--platform', 'linux/'+architecture]
    if variant == 'official':
        commands, image = [], releases.official(release, architecture)
    else:
        base = releases.base(release, variant)
        commands, image = [[str(BIN/'build-source'), base, release, *platform]], source.default_name(base, release)
    return [*commands, [str(BIN/'extract-roles'), image, *platform, '--output-name',
                        f'ceph-testcontainers:{variant}-{release}', '--output-dir', str(output/'build')]]


def check_command(role, image, architecture, output, modules=()):
    """modules is the checked MGR inventory that the requirement check of the
    mgr-modules image must require."""
    return [str(BIN/'check-role'), role, image, '--platform', 'linux/'+architecture, '--output-dir', str(output/'quick'/role),
            *(word for module in modules for word in ('--mgr-module', module))]


def other_releases(output, release):
    """The checked roles whose Ceph version is not the cohort's. Each check
    sees one image, so only the reports together show a mixed cohort."""
    found = {}
    for path in sorted((output/'quick').glob('*/check-report.json')):
        for role, image in json.loads(path.read_text())['images'].items():
            versions = {version['release'] for version in image.get('versions', {}).values()} - {release}
            if versions:
                found[role] = sorted(versions)
    return found


def main(argv=None, probe=loader_levels, execute=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--release', choices=tuple(releases.RELEASES), required=True)
    parser.add_argument('--variant', choices=releases.VARIANTS, required=True)
    parser.add_argument('--architecture', choices=releases.ARCHITECTURES, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--save', type=Path, metavar='TAR',
                        help='Also save the checked images for ci/scenario.py in another job')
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
    for command in build_commands(args.release, args.variant, args.architecture, args.output):
        execute(command, check=True)
    # The requirement check needs the inventory that the build packaged.
    modules = checked_mgr_modules(args.output) if 'mgr-modules' in releases.roles(args.variant) else ()
    failed = []
    for role, image in image_tags(args.release, args.variant).items():
        try:
            execute(check_command(role, image, args.architecture, args.output, modules if role == 'mgr-modules' else ()),
                    check=True)
        except subprocess.CalledProcessError:
            failed.append(role)
    if failed:
        print('Image requirements failed for: ' + ', '.join(failed), file=sys.stderr)
    mixed = other_releases(args.output, args.release)
    for role, versions in mixed.items():
        print(f'The {role} image has Ceph {", ".join(versions)}, not {args.release}', file=sys.stderr)
    if failed or mixed:
        return 1
    if args.save:
        execute(['docker', 'save', '--output', str(args.save), *image_tags(args.release, args.variant).values()], check=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
