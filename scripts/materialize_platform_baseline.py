"""Recover complete exact Platform assets against an approved signed Feed."""

import copy
import json
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from build_feed import valid_feed_schema, digest, download, release_commit, releases
from candidate_sources import CandidateUnavailable, download_candidate, members, read_json, release_source_contains

REPOSITORY = 'carmanspb/k2-unlocked-platform'
SHA = re.compile(r'[0-9a-f]{40}')
HASH = re.compile(r'[0-9a-f]{64}')
VERSION = re.compile(r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:alpha|beta|rc|pre)\.?[1-9][0-9]*)?')
PAYLOADS = {'rootfs.tar', 'kernel-bundle.tar', 'platform-tools.tar'}
SIDECAR = 'platform-inputs.json'


def safe_name(name):
    return isinstance(name, str) and Path(name).name == name and name not in {'.', '..', SIDECAR} and '\\' not in name


def approved_platform(platform, manifest):
    source = platform.get('source', {})
    if not isinstance(platform.get('version'), str) or not VERSION.fullmatch(platform['version']):
        raise ValueError('Select an exact Platform version')
    if (not valid_feed_schema(manifest)
            or manifest.get('signed') is not True or manifest.get('test_only')
            or manifest.get('architecture') != 'armv7'):
        raise ValueError('Platform recovery requires an approved production signed Feed manifest')
    expected = manifest.get('candidate_sources', {}).get('platform', {})
    if (source.get('repository') != REPOSITORY or not SHA.fullmatch(source.get('source_commit', ''))
            or platform.get('version') != manifest.get('platform_version')
            or platform.get('version') != expected.get('version')
            or source['source_commit'] != expected.get('source_commit')
            or not HASH.fullmatch(expected.get('sha256', ''))
            or expected['sha256'] != manifest.get('platform_rootfs_sha256')):
        raise ValueError('Selected Platform differs from the signed Feed authority')
    from candidate_sources import same_prepared_source
    if 'source_branch' in source and not same_prepared_source(expected.get('candidate_source'), source):
        raise ValueError('Selected Platform source receipt differs from signed Feed authority')
    return copy.deepcopy(expected)


def validate_manifest(platform, manifest, folder, expected=None):
    if (manifest.get('schema') != 1 or manifest.get('platform_version') != platform['version']
            or manifest.get('source_revision') != platform['source']['source_commit']
            or not isinstance(manifest.get('files'), dict) or not PAYLOADS <= set(manifest['files'])):
        raise ValueError('Platform distribution manifest differs from the selected identity')
    checksums = dict(manifest['files'])
    compatibility = manifest.get('compatibility_check', {}).get('files', {})
    if not isinstance(compatibility, dict):
        raise ValueError('Invalid Platform compatibility inventory')
    for path, checksum in compatibility.items():
        name = Path(path).name
        if name in checksums and checksums[name] != checksum:
            raise ValueError('Ambiguous Platform asset checksum')
        checksums[name] = checksum
    for name, checksum in checksums.items():
        if (not safe_name(name) or not isinstance(checksum, str) or not HASH.fullmatch(checksum)
                or (folder / name).is_symlink() or digest(folder / name) != checksum):
            raise ValueError('Platform asset differs from its full distribution manifest')
    if (folder / 'kernel-test.zip.sha256').is_file():
        values = (folder / 'kernel-test.zip.sha256').read_text().split()
        if not values or values[0] != digest(folder / 'kernel-test.zip'):
            raise ValueError('Platform compatibility archive checksum differs')
    if expected and manifest['files']['rootfs.tar'] != expected['sha256']:
        raise ValueError('Platform rootfs differs from the approved signed Feed')
    return manifest


def from_candidate(platform, folder):
    archive = download_candidate(platform['source'], {'repository': REPOSITORY}, folder.parent / 'candidate.zip')
    with zipfile.ZipFile(archive) as stream:
        files = members(stream)
        from candidate_sources import check_archive_source
        check_archive_source(platform['source'], stream, files)
        manifest = read_json(stream, files, 'distribution-assets.json')
        for name, info in files.items():
            if not safe_name(name):
                raise ValueError('Platform candidate must contain flat safe assets')
            with stream.open(info) as incoming, (folder / name).open('xb') as output:
                shutil.copyfileobj(incoming, output)
    validate_manifest(platform, manifest, folder)
    return manifest


def from_release(platform, authority, folder):
    version = platform.get('version', '')
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError('Select an exact Platform version for durable recovery')
    tag = 'v' + version
    selected = [item for item in releases(REPOSITORY) if item['tag_name'] == tag]
    if len(selected) != 1:
        raise ValueError('Expected one exact durable Platform release, including drafts')
    release = selected[0]
    commit = release['target_commitish'] if release['draft'] else release_commit(REPOSITORY, tag)
    if (not isinstance(commit, str) or not SHA.fullmatch(commit)
            or not release_source_contains(REPOSITORY, commit, platform['source']['source_commit'])):
        raise ValueError('Durable Platform source is not on the approved source history')
    assets = release['assets']
    names = [item['name'] for item in assets]
    if (len(set(names)) != len(names) or not PAYLOADS | {'distribution-assets.json'} <= set(names)
            or any(not safe_name(name) for name in names)):
        raise ValueError('Durable Platform release has an unsafe or incomplete inventory')
    for asset in assets:
        checksum = (asset.get('digest') or '').removeprefix('sha256:')
        if not HASH.fullmatch(checksum):
            raise ValueError('Durable Platform assets require immutable API SHA-256 digests')
        download(REPOSITORY, release, asset['name'], folder, checksum)
    original = json.loads((folder / 'distribution-assets.json').read_text())
    if original.get('source_revision') != commit:
        raise ValueError('Durable Platform manifest differs from its exact release source')
    original_selection = dict(platform, source=dict(platform['source'], source_commit=commit))
    validate_manifest(original_selection, original, folder, authority)
    manifest = copy.deepcopy(original)
    manifest.update(source_revision=platform['source']['source_commit'], release_required=False,
                    durable_source={'release_tag': tag, 'release_id': release['id'], 'source_revision': commit,
                                    'manifest_sha256': digest(folder / 'distribution-assets.json')})
    (folder / 'distribution-assets.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    return manifest, original


def materialize_platform(platform, approved_signed_manifest, destination):
    """Write verified full assets; fall back only when a trusted CI artifact expired."""
    if destination.exists():
        raise ValueError('Use a new Platform materialization destination')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        folder = Path(directory) / 'assets'
        folder.mkdir()
        authority = approved_platform(platform, approved_signed_manifest)
        original = None
        try:
            manifest = from_candidate(platform, folder)
            validate_manifest(platform, manifest, folder, authority)
        except CandidateUnavailable:
            manifest, original = from_release(platform, authority, folder)
        checksums = {path.name: digest(path) for path in folder.iterdir() if path.is_file()}
        record = {'schema_version': 1, 'selection': platform, 'approved_platform': authority,
                  'manifest': manifest, 'files': checksums}
        if original is not None:
            record['source_manifest'] = original
        (folder / SIDECAR).write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
        folder.rename(destination)
    return manifest


def load_staged_platform(platform, staged, destination, *, approved_signed_manifest=None):
    """Reverify staged identity/checksums before copying into a read-only consumer."""
    if (staged / SIDECAR).is_symlink():
        raise ValueError('Unexpected staged Platform sidecar symlink')
    record = json.loads((staged / SIDECAR).read_text())
    if record.get('schema_version') != 1 or record.get('selection') != platform:
        raise ValueError('Staged Platform differs from its exact selected descriptor')
    checksums = record.get('files')
    if (not isinstance(checksums, dict) or not PAYLOADS | {'distribution-assets.json'} <= set(checksums)
            or {p.name for p in staged.iterdir()} != set(checksums) | {SIDECAR}):
        raise ValueError('Staged Platform inventory differs')
    for name, checksum in checksums.items():
        if (not safe_name(name) or not isinstance(checksum, str) or not HASH.fullmatch(checksum)
                or (staged / name).is_symlink() or digest(staged / name) != checksum):
            raise ValueError('Staged Platform asset checksum or path differs')
    manifest = json.loads((staged / 'distribution-assets.json').read_text())
    if manifest != record['manifest']:
        raise ValueError('Staged Platform manifest differs')
    authority = record.get('approved_platform')
    if (not isinstance(authority, dict) or authority.get('version') != platform['version']
            or authority.get('source_commit') != platform['source']['source_commit']
            or not HASH.fullmatch(authority.get('sha256', ''))):
        raise ValueError('Staged Platform lacks its exact approved identity')
    if approved_signed_manifest is not None and authority != approved_platform(platform, approved_signed_manifest):
        raise ValueError('Staged Platform differs from the approved Feed authority')
    validate_manifest(platform, manifest, staged, authority)
    if destination.exists():
        raise ValueError('Use a new staged Platform destination')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        ready = Path(directory) / 'assets'
        ready.mkdir()
        for name in checksums:
            shutil.copyfile(staged / name, ready / name)
        ready.rename(destination)
    return manifest
