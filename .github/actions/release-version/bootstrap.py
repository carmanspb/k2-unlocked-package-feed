"""Expose the first reachable prerelease as a local semantic version baseline."""

import json
import os
import re
import subprocess
from pathlib import Path

NUMBER = r'(?:0|[1-9][0-9]*)'
VERSION = rf'{NUMBER}\.{NUMBER}\.{NUMBER}'
SHA = re.compile('[0-9a-f]{40}')


def git(*args):
    return subprocess.check_output(['git', *args], text=True).strip()


def ancestor(older, newer):
    result = subprocess.run(['git', 'merge-base', '--is-ancestor', older, newer], check=False)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


def tag_patterns(prefix, namespace=''):
    if not re.fullmatch(r'(?:[a-z][a-z0-9-]*v|v)', prefix):
        raise ValueError('Invalid release tag prefix')
    if namespace and not re.fullmatch(r'[a-z0-9][a-z0-9-]*', namespace):
        raise ValueError('Invalid release namespace')
    suffix = '-' + re.escape(namespace) if namespace else ''
    return (re.compile(rf'{re.escape(prefix)}({VERSION}){suffix}'),
            re.compile(rf'{re.escape(prefix)}({VERSION})-(?:alpha|beta)\.[1-9][0-9]*{suffix}'))


def first_prerelease(tags, pattern, source, drafts=()):
    records = [(tag, match[1], git('rev-parse', tag + '^{commit}'))
               for tag in tags if (match := pattern.fullmatch(tag))]
    for draft in drafts:
        tag = draft['tag_name']
        match = pattern.fullmatch(tag)
        if not match or not draft['draft'] or not draft['prerelease']:
            continue
        revision = draft['target_commitish']
        if not SHA.fullmatch(revision):
            raise ValueError(f'Prerelease draft {tag} must identify an exact source')
        if subprocess.run(['git', 'cat-file', '-e', revision + '^{commit}'], capture_output=True).returncode:
            continue
        if ancestor(revision, source):
            if any(record[0] == tag and record[2] != revision for record in records):
                raise ValueError(f'Prerelease draft and tag have different sources: {tag}')
            records.append((tag, match[1], revision))
    if not records:
        return None
    earliest = [record for record in records if all(ancestor(record[2], other[2]) for other in records)]
    if not earliest:
        raise ValueError('Prerelease history has no unique earliest reachable source')
    return min(earliest, key=lambda row: (tuple(map(int, row[1].split('.'))), row[0]))


def baseline(source, prefix, namespace='', *, bootstrap_version='', bootstrap_source='',
             fallback_prefix='', fallback_version='', drafts=()):
    if bool(bootstrap_version) != bool(bootstrap_source):
        raise ValueError('Both bootstrap version and source are required')
    if bool(fallback_prefix) != bool(fallback_version):
        raise ValueError('Both fallback prefix and version are required')
    source = git('rev-parse', source + '^{commit}')
    tags = git('tag', '--merged', source).splitlines()
    stable, prerelease = tag_patterns(prefix, namespace)
    if any(stable.fullmatch(tag) for tag in tags):
        return {'kind': 'stable', 'tag': '', 'anchor-tag': ''}
    record = first_prerelease(tags, prerelease, source, drafts)
    if record is None and bootstrap_version and bootstrap_source:
        record = ('', bootstrap_version, bootstrap_source)
    if record is None and fallback_prefix and fallback_version:
        _, fallback = tag_patterns(fallback_prefix)
        first = first_prerelease(tags, fallback, source, drafts)
        if first:
            record = (first[0], fallback_version, first[2])
    if record is None:
        return {'kind': 'none', 'tag': '', 'anchor-tag': ''}
    anchor, version, revision = record
    if not re.fullmatch(VERSION, version) or not SHA.fullmatch(revision) or not ancestor(revision, source):
        raise ValueError('Initial prerelease baseline must be an exact reachable source and numeric version')
    tag = prefix + version + ('-' + namespace if namespace else '')
    # The native calculator accepts stable tags only. Create an ephemeral alias
    # in this isolated CI checkout, never a remote tag or source commit.
    if tag in git('tag', '--list', tag).splitlines():
        raise ValueError('Cannot create a temporary baseline over an existing tag')
    git('-c', 'tag.gpgSign=false', 'tag', tag, revision)
    return {'kind': 'prerelease', 'tag': tag, 'anchor-tag': anchor}


def main():
    drafts = []
    if os.environ.get('INCLUDE_DRAFTS') == 'true':
        repository = os.environ['GITHUB_REPOSITORY']
        lines = subprocess.check_output(['gh', 'api', '--paginate',
                                         f'repos/{repository}/releases?per_page=100',
                                         '--jq', '.[] | @json'], text=True)
        drafts = [json.loads(line) for line in lines.splitlines() if line]
    result = baseline(os.environ['SOURCE_SHA'], os.environ['TAG_PREFIX'], os.environ['NAMESPACE'],
                      bootstrap_version=os.environ.get('BOOTSTRAP_VERSION', ''),
                      bootstrap_source=os.environ.get('BOOTSTRAP_SOURCE', ''),
                      fallback_prefix=os.environ.get('FALLBACK_PREFIX', ''),
                      fallback_version=os.environ.get('FALLBACK_VERSION', ''), drafts=drafts)
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        for name, value in result.items():
            output.write(f'{name}={value}\n')


if __name__ == '__main__':
    main()
