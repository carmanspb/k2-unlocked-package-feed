"""Identify documentation-only change ranges without running checkout code."""

import json
from fnmatch import fnmatchcase
import os
from pathlib import Path, PurePosixPath
import re
import subprocess


def git(checkout, *args):
    return subprocess.check_output(
        ['git', '-C', str(checkout), *args], stderr=subprocess.DEVNULL
    )


def documentation(path):
    name = PurePosixPath(path)
    return name.parts[0] in {'docs', '.agents', 'agent_docs'} or (len(name.parts) == 1 and name.suffix == '.md')


def needs_build(checkout, event_name, event, force=False, ignored_paths=()):
    if force or event_name == 'workflow_dispatch':
        return True
    try:
        if event_name == 'pull_request':
            base = event['pull_request']['base']['sha']
        elif event_name == 'push':
            base = event['before']
        elif event_name == 'merge_group':
            base = event['merge_group']['base_sha']
        else:
            return True
        if not re.fullmatch('[0-9a-f]{40}', base) or base == '0' * 40:
            return True
        git(checkout, 'cat-file', '-e', base + '^{commit}')
        if event_name == 'pull_request':
            base = git(checkout, 'merge-base', base, 'HEAD').strip().decode()
        paths = git(checkout, 'diff', '--name-only', '--no-renames', '-z', base, 'HEAD')
        def relevant(path):
            name = os.fsdecode(path)
            return not documentation(name) and not any(fnmatchcase(name, pattern) for pattern in ignored_paths)
        return any(relevant(path) for path in paths.split(b'\0') if path)
    except (KeyError, TypeError, subprocess.CalledProcessError):
        # Missing history must not suppress required builds.
        return True


def main():
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    build = needs_build(
        os.environ.get('CHECKOUT_PATH', '.'), os.environ['GITHUB_EVENT_NAME'],
        event, os.environ.get('FORCE_BUILD', 'false').lower() == 'true',
        tuple(line for line in os.environ.get('IGNORED_PATHS', '').splitlines() if line),
    )
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        output.write(f'build={str(build).lower()}\n')
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
        summary.write(f'Application checks and builds needed: **{str(build).lower()}**\n')


if __name__ == '__main__':
    main()
