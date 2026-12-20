"""Collect current component release descriptions when deploying verified APK feeds."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

FILE = 'release-notes.json'
MAX_SIZE = 256 * 1024
MAX_NOTE = 1024


def lines(markdown):
    for raw in markdown.splitlines():
        line = raw.strip()
        if line == '---' or line.startswith('**Full Changelog**'):
            break
        if not line or line.startswith(('#', '<!--')):
            continue
        yield re.sub(r'^[-*+]\s+', '', line)


def plain(items):
    result = []
    for item in items:
        text = re.sub(r'!?\[([^]]*)\]\([^)]+\)', r'\1', item)
        text = re.sub(r'https?://\S+|\*\*|`', '', text)
        text = ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split())
        if text and text not in result:
            result.append(text)
            if sum(map(len, result)) > MAX_NOTE:
                break
    text = '\n'.join(result)
    if len(text.encode()) <= MAX_NOTE:
        return text
    return text.encode()[:MAX_NOTE - 3].decode('utf-8', 'ignore').rstrip() + '…'


def rows(repository, endpoint, query):
    data = subprocess.check_output(['gh', 'api', '--paginate', f'repos/{repository}/{endpoint}',
                                    '--jq', query], text=True, timeout=45)
    return data.splitlines()


def service_notes(repository, selected, items):
    # Path history contains the original commits for merge PRs and the
    # squashed subject for squash PRs. Neither requires the merge SHA.
    results = {}
    pull_titles = None
    for name, source in selected.items():
        if not re.fullmatch(r'[a-f0-9]{40}', source or '') or not re.fullmatch(r'k2-[a-z0-9-]+', name):
            continue
        endpoint = f'commits?sha={source}&path=services/{name}/&per_page=100'
        subjects = rows(repository, endpoint, r'.[] | .commit.message | split("\n")[0]')
        titles = set()
        for subject in subjects:
            title = re.sub(r'^[a-z]+(?:\([^)]+\))?!?:\s+', '', subject)
            # Squash commits can have a different subject from the release bullet.
            squash = re.search(r' \(#(\d+)\)$', title)
            if squash:
                if pull_titles is None:
                    pulls = rows(repository, 'pulls?state=closed&per_page=100',
                                 '.[] | select(.merged_at) | [.number, .title] | @json')
                    pull_titles = dict(map(json.loads, pulls))
                original = pull_titles.get(int(squash[1]), '')
                titles.add(re.sub(r'^[a-z]+(?:\([^)]+\))?!?:\s+', '', original))
                title = title[:squash.start()]
            titles.add(title)
        results[name] = plain(item for item in items if item in titles)
    return results


SERVICES = 'carmanspb/k2-unlocked-platform-services'


def descriptions(repository, drafts):
    releases = {}
    for row in rows(repository, 'releases?per_page=100', '.[] | [.tag_name, .draft, .body] | @json'):
        tag, draft, body = json.loads(row)
        if draft and not drafts:
            continue
        # Never guess between duplicate draft tags.
        releases[tag] = None if tag in releases else body
    return releases


def reviewed_services(selected, body):
    # Explicit package headings preserve editorial rewrites. For generated
    # bullets without a heading, use the service paths from the merged PR.
    scoped, general = {}, []
    current = None
    for line in body.splitlines():
        line = line.strip()
        if line == '---' or line.startswith('**Full Changelog**'):
            break
        if line.startswith('#'):
            heading = line.lstrip('# ').strip('`')
            current = heading if heading.startswith('k2-') else None
        elif current:
            scoped.setdefault(current, []).append(line)
        else:
            general.append(line)
    result = {name: plain(lines('\n'.join(scoped[name]))) for name in selected if name in scoped}
    unscoped = {name: sha for name, sha in selected.items() if name not in scoped}
    items = list(lines('\n'.join(general)))
    if items and unscoped:
        result.update(service_notes(SERVICES, unscoped, items))
    return result


def collect(manifest, catalog, drafts):
    groups = {}
    for name, package in manifest['packages'].items():
        repo, tag = package.get('source_repository'), package.get('source_release')
        if not tag or not re.fullmatch(r'carmanspb/k2-unlocked-[a-z0-9-]+', repo or ''):
            continue
        groups.setdefault((repo, tag), {})[name] = package.get('source_commit')
    entries = []
    for (repo, tag), selected in groups.items():
        if repo not in catalog:
            catalog[repo] = descriptions(repo, drafts)
        body = catalog[repo].get(tag)
        if not body:
            continue
        if repo == SERVICES:
            notes = reviewed_services(selected, body)
        else:
            notes = dict.fromkeys(selected, plain(lines(body)))
        for name, text in notes.items():
            if text:
                entries.append(dict(name=name, version=manifest['packages'][name]['version'], notes=text))
    return sorted(entries, key=lambda entry: entry['name'])


def stage(roots, drafts=False):
    catalog = {}
    for root in roots:
        for path in sorted(root.glob('v*/manifest.json')):
            manifest = json.loads(path.read_bytes())
            arch = path.parent / 'armv7'
            index = hashlib.sha256((arch / 'Packages.adb').read_bytes()).hexdigest()
            if index != manifest['index_sha256']:
                raise ValueError('Staged APK index differs from its manifest')
            entries = collect(manifest, catalog, drafts)
            data = (json.dumps(dict(index_sha256=index, packages=entries), ensure_ascii=False) + '\n').encode()
            if len(data) > MAX_SIZE:
                raise ValueError('Oversized package release notes')
            (arch / FILE).write_bytes(data)
            print(f'Collected notes for {len(entries)} packages in {arch}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--drafts', action='store_true')
    parser.add_argument('roots', type=Path, nargs='+')
    args = parser.parse_args()
    stage(args.roots, args.drafts)
