"""Apply Conventional Commit signals from merges omitted by path-limited Git history."""

import os
from pathlib import Path
import re
import subprocess


BUMP_PRIORITY = {'none': 0, 'patch': 1, 'minor': 2, 'major': 3}
MAJOR = re.compile(r'^[a-z]+(?:\([^)\r\n]+\))?!:|^BREAKING[ -]CHANGE:', re.MULTILINE)
MINOR = re.compile(r'^feat(?:\([^)\r\n]+\))?:', re.MULTILINE)


def git(*args):
    return subprocess.check_output(['git', *args], text=True)


def merge_bump(previous, source, paths, change):
    history = f'{previous}..{source}' if previous else source
    merges = git('log', '--full-history', '--merges', '--format=%H', history, '--', *paths).splitlines()
    for revision in merges:
        message = git('show', '-s', '--format=%B', revision)
        if MAJOR.search(message):
            bump = 'major'
        elif MINOR.search(message):
            bump = 'minor'
        else:
            continue
        if BUMP_PRIORITY[bump] <= BUMP_PRIORITY[change]:
            continue
        if git('diff', '--name-only', f'{revision}^1', revision, '--', *paths):
            change = bump
            if change == 'major':
                break
    return change


def main():
    if os.environ['CHANGED'] != 'true' or os.environ['IS_TAGGED'] == 'true':
        return
    previous = os.environ['PREVIOUS_SOURCE']
    change = os.environ['CHANGE']
    if change == 'major':
        return
    bump = merge_bump(previous, os.environ['SOURCE'], os.environ['CHANGE_PATH'].split(), change)
    if bump == change:
        return
    major, minor, _ = map(int, os.environ['PREVIOUS_VERSION'].split('.'))
    version = f'{major + 1}.0.0' if bump == 'major' else f'{major}.{minor + 1}.0'
    namespace = os.environ['NAMESPACE']
    tag = f"{os.environ['TAG_PREFIX']}{version}" + (f'-{namespace}' if namespace else '')
    print(f'Version is {version} after including {bump} changes from merge commits')
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        output.write(f'version={version}\ntag={tag}\nchange={bump}\n')


if __name__ == '__main__':
    main()
