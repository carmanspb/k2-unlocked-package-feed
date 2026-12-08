"""Locate a released source in a development branch without history-sync merges."""

from pathlib import Path
import re
import subprocess


def baseline_commit(checkout, released, source):
    """Accept an ancestor or its identical-tree promotion merge, else return None."""
    if not all(re.fullmatch(r'[0-9a-f]{40}', commit) for commit in (released, source)):
        raise ValueError('Expected full release and source commit SHAs')
    prefix = ['git', '-C', str(Path(checkout))]
    result = subprocess.run([*prefix, 'merge-base', '--is-ancestor', released, source], check=False)
    if result.returncode == 0:
        return released
    if result.returncode != 1:
        result.check_returncode()
    result = subprocess.run([*prefix, 'merge-base', '--all', released, source],
                            check=False, capture_output=True, text=True)
    if result.returncode == 1:
        return None
    result.check_returncode()
    bases = result.stdout.splitlines()
    if len(bases) != 1:
        return None
    trees = subprocess.check_output(
        [*prefix, 'rev-parse', f'{released}^{{tree}}', f'{bases[0]}^{{tree}}'], text=True
    ).splitlines()
    return bases[0] if len(trees) == 2 and trees[0] == trees[1] else None
