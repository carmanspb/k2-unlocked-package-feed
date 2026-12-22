"""Expose the latest reachable prerelease as a local semantic version baseline."""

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


def latest_prerelease(tags, pattern, source, drafts=()):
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

    def order(record):
        channel, sequence = re.search(r'-(alpha|beta)\.([0-9]+)', record[0]).groups()
        return (*numeric(record[1]), channel, int(sequence))

    # Channel precedence only compares tags on the same source. A later
    # alpha can share the numeric version of a beta on an ancestor commit.
    revisions = sorted({record[2] for record in records})
    tips = git('merge-base', '--independent', *revisions).splitlines()
    latest_version = max(numeric(record[1]) for record in records)
    candidates = [record for record in records
                  if record[2] in tips and numeric(record[1]) == latest_version]
    if len(tips) != 1 or not candidates:
        raise ValueError('Latest prerelease does not contain earlier prerelease history')
    return max(candidates, key=order)


def numeric(version):
    return tuple(map(int, version.split('.')))


def baseline(source, prefix, namespace='', *, bootstrap_version='', bootstrap_source='',
             fallback_prefix='', fallback_version='', drafts=()):
    if bool(bootstrap_version) != bool(bootstrap_source):
        raise ValueError('Both bootstrap version and source are required')
    if bool(fallback_prefix) != bool(fallback_version):
        raise ValueError('Both fallback prefix and version are required')
    source = git('rev-parse', source + '^{commit}')
    tags = git('tag', '--merged', source).splitlines()
    stable, prerelease = tag_patterns(prefix, namespace)
    released = max((numeric(m[1]) for tag in tags if (m := stable.fullmatch(tag))), default=None)
    record = latest_prerelease(tags, prerelease, source, drafts)
    if bootstrap_version and (not record or numeric(bootstrap_version) > numeric(record[1])):
        record = ('', bootstrap_version, bootstrap_source)
    if released and (not record or released >= numeric(record[1])):
        return {'kind': 'stable', 'tag': '', 'anchor-tag': ''}
    if record is None and fallback_prefix and fallback_version:
        _, fallback = tag_patterns(fallback_prefix)
        containing = latest_prerelease(tags, fallback, source, drafts)
        if containing:
            record = (containing[0], fallback_version, containing[2])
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
    # At a tag on HEAD the native action reports the *preceding* release.
    # Keep the selected baseline identity for unchanged promotions as well.
    if result['kind'] == 'prerelease':
        result['anchor-source'] = git('rev-parse', result['tag'] + '^{commit}')
        stable, _ = tag_patterns(os.environ['TAG_PREFIX'], os.environ['NAMESPACE'])
        result['anchor-version'] = stable.fullmatch(result['tag'])[1]
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        for name, value in result.items():
            output.write(f'{name}={value}\n')


if __name__ == '__main__':
    main()
