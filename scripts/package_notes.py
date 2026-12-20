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
MAX_RELEASE = 8192


def lines(markdown):
    for raw in markdown.splitlines():
        line = raw.strip()
        if line == '---' or line.startswith('**Full Changelog**'):
            break
        if not line or line.startswith(('#', '<!--')):
            continue
        yield re.sub(r'^[-*+]\s+', '', line)


def plain(items, limit=MAX_NOTE):
    result = []
    for item in items:
        text = re.sub(r'!?\[([^]]*)\]\([^)]+\)', r'\1', item)
        text = re.sub(r'https?://\S+|\*\*|`', '', text)
        text = ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split())
        if text and text not in result:
            result.append(text)
            if sum(map(len, result)) > limit:
                break
    text = '\n'.join(result)
    if len(text.encode()) <= limit:
        return text
    return text.encode()[:limit - 3].decode('utf-8', 'ignore').rstrip() + '…'


def rows(repository, endpoint, query):
    data = subprocess.check_output(['gh', 'api', '--paginate', f'repos/{repository}/{endpoint}',
                                    '--jq', query], text=True, timeout=45)
    return data.splitlines()


def descriptions(repository, drafts):
    releases = {}
    for row in rows(repository, 'releases?per_page=100', '.[] | [.tag_name, .draft, .body] | @json'):
        tag, draft, body = json.loads(row)
        if draft and not drafts:
            continue
        # Never guess between duplicate draft tags.
        releases[tag] = None if tag in releases else body
    return releases


def collect(manifest, catalog, drafts):
    groups = {}
    for name, package in manifest['packages'].items():
        repo, tag = package.get('source_repository'), package.get('source_release')
        if not tag or not re.fullmatch(r'carmanspb/k2-unlocked-[a-z0-9-]+', repo or ''):
            continue
        groups.setdefault((repo, tag), []).append(dict(name=name, version=package['version']))
    packages, releases = [], []
    for (repo, tag), selected in sorted(groups.items()):
        if repo not in catalog:
            catalog[repo] = descriptions(repo, drafts)
        body = catalog[repo].get(tag) or ''
        if len(selected) == 1:
            text = plain(lines(body))
            if text:
                packages.append(dict(selected[0], notes=text))
        else:
            releases.append(dict(repository=repo, tag=tag, notes=plain(lines(body), MAX_RELEASE),
                                 packages=sorted(selected, key=lambda item: item['name'])))
    return dict(packages=sorted(packages, key=lambda item: item['name']), releases=releases)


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
            data = (json.dumps(dict(index_sha256=index, **entries), ensure_ascii=False) + '\n').encode()
            if len(data) > MAX_SIZE:
                raise ValueError('Oversized package release notes')
            (arch / FILE).write_bytes(data)
            print(f"Collected {len(entries['packages'])} package notes and {len(entries['releases'])} releases in {arch}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--drafts', action='store_true')
    parser.add_argument('roots', type=Path, nargs='+')
    args = parser.parse_args()
    stage(args.roots, args.drafts)
