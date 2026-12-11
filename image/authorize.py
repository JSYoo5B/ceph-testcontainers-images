#!/usr/bin/env python3
"""Decide whether a workflow attempt may build images or write to a registry.

Only the repository owner may start, or retry, work that builds images on
request or writes to the project's registries (docs/CI_ACCESS.md). GitHub
reports the user who started a run as github.actor and the user who started
the current attempt, a re-run included, as github.triggering_actor; both must
be the owner. Publication and build cache writes additionally need the
default branch: a run of any other ref, and every pull request run, writes
nothing.

  require --scope build        fails unless the owner started this attempt
  require --scope publication  also fails off the default branch
  require --scope build --publish <bool>
                               the publication scope when publish is true
  registry --publish <bool>    decides the registry writes of a checker job:
                               a requested publication must be authorized or
                               the job fails; a build cache write is made only
                               when authorized, and is skipped otherwise

Every value is read from the runner's environment and event payload, so a
dry run passes them through the environment, as the unit tests do.
"""
import argparse
import json
import os
from pathlib import Path
import sys

SCOPES = ('build', 'publication')


def refusal(scope, context):
    """The reason this attempt is refused for the scope, or None."""
    if scope not in SCOPES:
        raise ValueError('Unknown authorization scope: ' + str(scope))
    owner = (context.get('owner') or '').casefold()
    actor = context.get('actor') or ''
    triggering = context.get('triggering_actor') or ''
    if not owner:
        return 'The repository owner is unknown'
    if actor.casefold() != owner:
        return 'This run was started by ' + (actor or 'an unknown user') + ', not by the repository owner'
    if triggering.casefold() != owner:
        return ('This attempt was started by ' + (triggering or 'an unknown user')
                + ', not by the repository owner; only the owner may retry it')
    if scope == 'publication':
        if context.get('event') == 'pull_request':
            return 'A pull request run never writes to a registry'
        branch = context.get('default_branch') or ''
        if not branch or context.get('ref') != 'refs/heads/' + branch:
            return 'Registry writes run only from the default branch, not from ' + (context.get('ref') or 'an unknown ref')
    return None


def registry(publish, context):
    """The registry writes of a checker job: (outputs, refusal)."""
    if publish:
        reason = refusal('publication', context)
        if reason:
            return {'publish': 'false', 'write': 'false'}, reason
        return {'publish': 'true', 'write': 'true'}, None
    write = refusal('publication', context) is None
    return {'publish': 'false', 'write': 'true' if write else 'false'}, None


def context_from(environ):
    """The authorization context of the running attempt."""
    event = {}
    path = environ.get('GITHUB_EVENT_PATH')
    if path and Path(path).is_file():
        event = json.loads(Path(path).read_text())
    return {
        'event': environ.get('GITHUB_EVENT_NAME', ''),
        'owner': environ.get('GITHUB_REPOSITORY_OWNER', ''),
        'actor': environ.get('GITHUB_ACTOR', ''),
        'triggering_actor': environ.get('GITHUB_TRIGGERING_ACTOR', ''),
        'ref': environ.get('GITHUB_REF', ''),
        'default_branch': (event.get('repository') or {}).get('default_branch', ''),
    }


def boolean(value):
    if value in ('true', 'True'):
        return True
    if value in ('', 'false', 'False'):
        return False
    raise argparse.ArgumentTypeError('Expected true or false')


def main(argv=None, environ=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    require = commands.add_parser('require')
    require.add_argument('--scope', choices=SCOPES, required=True)
    require.add_argument('--publish', type=boolean, default=False)
    checker = commands.add_parser('registry')
    checker.add_argument('--publish', type=boolean, default=False)
    checker.add_argument('--github-output', type=Path, required=True)
    args = parser.parse_args(argv)
    context = context_from(os.environ if environ is None else environ)
    if args.command == 'require':
        reason = refusal('publication' if args.publish else args.scope, context)
    else:
        outputs, reason = registry(args.publish, context)
        with args.github_output.open('a') as output:
            for key, value in outputs.items():
                output.write(key + '=' + value + '\n')
        if not reason:
            print('Registry writes: publish=' + outputs['publish'] + ' write=' + outputs['write'])
    if reason:
        print('::error::' + reason, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
