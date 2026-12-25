"""Recover earlier validated Platform rootfs assets for APK compatibility checks."""

import argparse
import json
import os
from pathlib import Path
import re
import tarfile

from build_feed import digest, download, platform_checksums, release_commit, releases
from materialize_platform_baseline import VERSION

REPOSITORY = 'carmanspb/k2-unlocked-platform'
SHA = re.compile(r'[0-9a-f]{40}')
HASH = re.compile(r'[0-9a-f]{64}')


def prior_bases(selection, bundle):
    if not selection.get('previous_feed'):
        return {}
    if digest(bundle) != selection['previous_feed']['sha256']:
        raise ValueError('Prior feed differs from the approved baseline')
    with tarfile.open(bundle) as stream:
        manifest = json.load(stream.extractfile('manifest.json'))
    if not manifest.get('signed') or manifest.get('test_only'):
        raise ValueError('Expected an approved signed production feed')
    # Testing feeds have a separate URL for each exact Platform version.
    # The previous signed feed remains an APK reuse cache, not a supported base.
    if selection.get('channel') in {'alpha', 'beta'}:
        return {}
    selected = selection['platform']['version']
    if manifest['platform_version'].split('.')[0] != selected.split('.')[0]:
        return {}
    return {version: checksum for version, checksum in platform_checksums(manifest).items()
            if version != selected}


def unpublished_bases(bases):
    # Published roots are already checked in the read-only APK build.
    published = {record['tag_name'] for record in releases(REPOSITORY) if not record['draft']} if bases else set()
    return {version: checksum for version, checksum in bases.items() if 'v' + version not in published}


def materialize(bases, destination):
    records = releases(REPOSITORY) if bases else []
    for version, checksum in sorted(bases.items()):
        if not VERSION.fullmatch(version) or not HASH.fullmatch(checksum):
            raise ValueError('Invalid previously validated Platform identity')
        matches = [record for record in records if record['tag_name'] == 'v' + version
                   and record['prerelease'] == ('-' in version)]
        if len(matches) != 1:
            raise ValueError(f'Previously validated Platform {version} requires its exact durable release')
        record, = matches
        source = record['target_commitish'] if record['draft'] else release_commit(REPOSITORY, record['tag_name'])
        if not SHA.fullmatch(source):
            raise ValueError('Previous Platform release must identify its exact source')
        folder = destination / version
        folder.mkdir(parents=True)
        assets = [asset for asset in record['assets'] if asset['name'] == 'distribution-assets.json']
        if len(assets) != 1:
            raise ValueError('Previous Platform release lacks its distribution manifest')
        expected = (assets[0].get('digest') or '').removeprefix('sha256:')
        if not HASH.fullmatch(expected):
            raise ValueError('Previous Platform manifest requires an immutable checksum')
        download(REPOSITORY, record, 'distribution-assets.json', folder, expected)
        manifest = json.loads((folder / 'distribution-assets.json').read_text())
        if (manifest.get('schema') != 1 or manifest.get('source_revision') != source
                or manifest.get('platform_version') != version
                or manifest.get('files', {}).get('rootfs.tar') != checksum):
            raise ValueError('Previous Platform manifest differs from the approved baseline')
        download(REPOSITORY, record, 'rootfs.tar', folder, checksum)


def staged_base(root, version, checksum):
    if not VERSION.fullmatch(version) or not HASH.fullmatch(checksum):
        raise ValueError('Invalid previously validated Platform identity')
    folder = root / version
    archive = folder / 'rootfs.tar'
    manifest = json.loads((folder / 'distribution-assets.json').read_text())
    if (manifest.get('schema') != 1 or manifest.get('platform_version') != version
            or not SHA.fullmatch(manifest.get('source_revision', ''))
            or manifest.get('files', {}).get('rootfs.tar') != checksum
            or digest(archive) != checksum):
        raise ValueError('Staged previous Platform differs from the approved baseline')
    return archive, manifest['source_revision']


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['probe', 'materialize'])
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--previous-bundle', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    bases = unpublished_bases(prior_bases(json.loads(args.selection.read_text()), args.previous_bundle))
    if args.mode == 'probe':
        with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
            output.write(f'required={str(bool(bases)).lower()}\n')
    else:
        materialize(bases, args.output)
