"""Prepare optional display text for exact APK versions in an approved feed."""

import hashlib
import json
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
        if not line or line.startswith('#'):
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
    # Service releases contain repository-wide notes. Only use a unique merged
    # title if its commit touched this service in the selected payload's history.
    try:
        titles = {}
        for row in rows(repository, 'pulls?state=closed&per_page=100',
                        '.[] | select(.merged_at) | [.title, .merge_commit_sha] | @json'):
            title, commit = json.loads(row)
            title = re.sub(r'^[a-z]+(?:\([^)]+\))?!?:\s+', '', title)
            titles[title] = commit if title not in titles else None
    except (subprocess.SubprocessError, OSError, ValueError):
        return {}
    results = {}
    for name, source in selected.items():
        endpoint = f'commits?sha={source}&path=services/{name}/&per_page=100'
        try:
            commits = set(rows(repository, endpoint, '.[].sha'))
        except (subprocess.SubprocessError, OSError):
            continue
        results[name] = plain(item for item in items if titles.get(item) in commits)
    return results


def collect(work, manifest, projects, prior):
    notes = {}
    packages = manifest['packages']
    if prior and 'release_notes_sha256' in prior:
        old = verify((work / 'prior' / FILE).read_bytes(), prior)
        for name, text in old.items():
            if name in packages and all(packages[name][key] == prior['packages'][name][key]
                                        for key in ('version', 'sha256')):
                notes[name] = text
    for key, tag in manifest['component_releases'].items():
        project = projects[key]
        source = work / 'component' / key / 'release-notes.md'
        if not source.is_file():
            continue
        try:
            items = list(lines(source.read_text(encoding='utf-8')))
        except UnicodeDecodeError:
            continue
        if not items:
            continue
        names = project['services'] if 'services' in project else [project['package']]
        selected = {name: packages[name]['source_commit'] for name in names if name in packages
                    and name not in notes and packages[name]['source_release'] == tag
                    and packages[name]['source_repository'] == project['repository']}
        if selected and 'services' in project:
            notes.update(service_notes(project['repository'], selected, items))
        elif selected:
            notes[project['package']] = plain(items)
    return {name: text for name, text in notes.items() if text}


def encode(manifest, notes):
    entries = []
    for name, text in sorted(notes.items()):
        if (name not in manifest['packages'] or not isinstance(text, str) or not text.strip()
                or len(text.encode()) > MAX_NOTE or any(not c.isprintable() and c != '\n' for c in text)):
            raise ValueError('Invalid package release note')
        entries.append({'name': name, 'version': manifest['packages'][name]['version'], 'notes': text})
    document = {'index_sha256': manifest['index_sha256'], 'packages': entries}
    data = (json.dumps(document, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
    if len(data) > MAX_SIZE:
        raise ValueError('Oversized package release notes')
    return data


def verify(data, manifest):
    if len(data) > MAX_SIZE or hashlib.sha256(data).hexdigest() != manifest['release_notes_sha256']:
        raise ValueError('Invalid package release notes checksum or size')
    document = json.loads(data)
    notes = {entry['name']: entry['notes'] for entry in document['packages']}
    if json.loads(encode(manifest, notes)) != document:
        raise ValueError('Package release notes differ from the signed feed')
    return notes
