"""Authorize one /ci command without checking out pull request code.

The trusted revision decides who may run a command, on which commit, and that
the command is made of plain words. ci/steps.py of the requested commit
then decides which steps the words name, or refuses them.
"""
import argparse
import json
from pathlib import Path
import re

from ci import authorize

# Plain lower-case words only: the text reaches later steps, and names the
# commit status, which GitHub limits.
COMMAND = re.compile(r'/ci (?:list|run(?: [a-z0-9][a-z0-9.-]*)+)')
LONGEST = 100


def select(event, pull, triggering_actor=None):
    """The owner's command and the frozen head it checks, None for no command.

    triggering_actor is the user who started this attempt; a re-run by anyone
    but the owner is refused like a command from anyone but the owner.
    """
    comment = event.get('comment') or {}
    if (event.get('action') != 'created' or 'pull_request' not in event.get('issue', {})
            or comment.get('user', {}).get('type') == 'Bot'):
        return None
    commands, fenced = [], False
    for line in comment.get('body', '').splitlines():
        if line.lstrip().startswith(('```', '~~~')):
            fenced = not fenced
        elif not fenced and re.match(r'^/ci(?:\s|$)', line):
            commands.append(line.strip())
    if not commands:
        return None
    owner = (event.get('repository', {}).get('owner') or {}).get('login', '')
    author = comment.get('user', {}).get('login', '')
    reason = authorize.refusal('build', {'owner': owner, 'actor': author,
                                         'triggering_actor': author if triggering_actor is None else triggering_actor})
    if comment.get('author_association') != 'OWNER' or reason:
        raise ValueError('Only the repository owner may request checks: ' + (reason or 'the comment is not the owner\'s'))
    if len(commands) != 1:
        raise ValueError('Use one CI command per comment')
    command = ' '.join(commands[0].split())
    if not COMMAND.fullmatch(command) or len(command) > LONGEST:
        raise ValueError('Use /ci list, or /ci run <check> [on <release>] [<architecture>]')
    repository = event.get('repository', {}).get('full_name')
    if (pull.get('state') != 'open' or pull.get('number') != event['issue'].get('number')
            or (pull.get('head', {}).get('repo') or {}).get('full_name') != repository
            or (pull.get('base', {}).get('repo') or {}).get('full_name') != repository):
        raise ValueError('Requested checks need an open pull request in this repository; forks are refused')
    sha = pull.get('head', {}).get('sha', '')
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('The pull request head must be a complete commit SHA')
    return {'sha': sha, 'command': command}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--event', type=Path, required=True)
    parser.add_argument('--pull', type=Path, required=True)
    parser.add_argument('--triggering-actor', required=True)
    parser.add_argument('--github-output', type=Path, required=True)
    args = parser.parse_args()
    result = select(json.loads(args.event.read_text()), json.loads(args.pull.read_text()), args.triggering_actor)
    with args.github_output.open('a') as output:
        output.write('accepted='+('true' if result else 'false')+'\n')
        for key, value in (result or {}).items():
            output.write(key+'='+value+'\n')


if __name__ == '__main__':
    main()
