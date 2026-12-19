"""Reverify staged component payloads before read-only source collection/builds."""

import copy
import json
from pathlib import Path
import re
import shutil
import tempfile

from candidate_sources import digest, validate_manifest

HASH = re.compile(r'[0-9a-f]{64}')


def staged_projects(root):
    record = json.loads((root / 'index.json').read_text())
    if record.get('schema_version') != 1 or not isinstance(record.get('projects'), list):
        raise ValueError('Invalid staged component baseline index')
    return set(record['projects'])


def load_staged_component(source, project, staged, destination):
    record = json.loads((staged / 'candidate-inputs.json').read_text())
    if record.get('schema_version') != 1 or record.get('source') != source:
        raise ValueError('Staged component baseline differs from the selected descriptor')
    manifest_name = 'services-manifest.json' if 'services' in project else 'component-manifest.json'
    manifest = json.loads((staged / manifest_name).read_text())
    metadata = json.loads((staged / 'release-metadata.json').read_text())
    packages = validate_manifest(source, project, copy.deepcopy(manifest), metadata)
    if (packages != record.get('packages') or metadata.get('requires') != record.get('requires')
            or not isinstance(record.get('requires'), list)
            or any(not isinstance(item, dict) for item in record['requires'])):
        raise ValueError('Staged component identity or dependency metadata differs')
    assets = set()
    for entry in packages.values():
        asset = entry['asset']
        if (not isinstance(asset, str) or Path(asset).name != asset or asset in {'.', '..', manifest_name, 'release-metadata.json'}
                or asset in assets or not HASH.fullmatch(entry['sha256']) or (staged / asset).is_symlink()
                or digest(staged / asset) != entry['sha256']):
            raise ValueError('Staged component payload checksum or path differs')
        assets.add(asset)
    if destination.exists():
        raise ValueError('Use a new staged component destination')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        ready = Path(directory) / 'payloads'
        ready.mkdir()
        if (staged / 'release-notes.md').exists():
            assets.add('release-notes.md')
        for name in (*assets, manifest_name, 'release-metadata.json'):
            if (staged / name).is_symlink():
                raise ValueError('Unexpected staged component symlink')
            shutil.copyfile(staged / name, ready / name)
        ready.rename(destination)
    return packages, record['requires']
