"""Reuse verified component payloads with identical source and recipe inputs."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import importlib.util
import zipfile
import sys
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from release_tags import tag_prefix, version_from_tag
from candidate_sources import release_resolver, record_tooling, verify_tooling, SOURCE_RECEIPT, TOOLING_RECEIPT
from release_assets import redundant_web_asset, retained_web_assets

SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[0-9a-f]{64}')


def api(repository, endpoint):
    return json.loads(subprocess.check_output(
        ['gh', 'api', f'repos/{repository}/{endpoint}'], text=True))


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fingerprint(source, version, package, architecture):
    selected = next((project for project in configured_projects().values()
                     if project.get('package') == package), {})
    paths = selected.get('payload_paths', [])
    entries = subprocess.check_output(['git', 'ls-tree', '-rz', '--full-tree', source, '--', *paths])
    relevant = []
    for entry in entries.split(b'\0'):
        if not entry:
            continue
        path = entry.split(b'\t', 1)[1].decode('utf-8', errors='surrogateescape')
        if (paths and path.endswith('/README.md')) or path.startswith(('docs/', '.agents/', '.github/workflows/', '.github/rulesets/',
                            '.github/ISSUE_TEMPLATE/', 'tests/')) or path in {
                'README.md', 'AGENTS.md', 'CONTRIBUTING.md', 'CHANGELOG.md', 'CODE_OF_CONDUCT.md',
                '.github/CODEOWNERS', '.github/pull_request_template.md', '.github/release.yml',
                'release-metadata.json'}:
            continue
        relevant.append(entry)
    identity = json.dumps([version, package, architecture], separators=(',', ':')).encode()
    return hashlib.sha256(identity + b'\0' + b'\0'.join(relevant)).hexdigest()


def install_assets(staging, destination):
    destination.mkdir(parents=True, exist_ok=True)
    for path in staging.iterdir():
        os.replace(path, destination / path.name)


def additional_assets(manifest):
    assets = manifest.get('additional_assets', {})
    if not isinstance(assets, dict):
        raise ValueError('Invalid additional asset inventory')
    for name, checksum in assets.items():
        if (not isinstance(name, str) or PurePosixPath(name).name != name
                or not name.endswith('.zip') or not isinstance(checksum, str)
                or not DIGEST.fullmatch(checksum)):
            raise ValueError('Invalid additional component asset')
    return assets


def restore_extra_zip_assets(archive, manifest, destination, repository):
    with zipfile.ZipFile(archive) as bundle:
        for name, checksum in additional_assets(manifest).items():
            redundant = redundant_web_asset(repository, name)
            if redundant and name not in bundle.namelist():
                continue
            payload = bundle.read(name)
            if hashlib.sha256(payload).hexdigest() != checksum:
                raise ValueError('Additional candidate payload checksum mismatch')
            if not redundant:
                (destination / name).write_bytes(payload)


def read_payload(archive, package, expected):
    with zipfile.ZipFile(archive) as bundle:
        members = {}
        for info in bundle.infolist():
            path = PurePosixPath(info.filename)
            if (path.is_absolute() or '..' in path.parts or '\\' in info.filename
                    or info.file_size > 1024 ** 3 or info.filename in members):
                raise ValueError('Unsafe candidate archive member')
            members[info.filename] = info
        manifest = json.loads(bundle.read('component-manifest.json'))
        if (manifest.get('schema_version') != 1 or manifest.get('input_sha256') != expected
                or set(manifest.get('packages', {})) != {package}):
            raise ValueError('Candidate input identity differs')
        entry = manifest['packages'][package]
        asset = entry['asset']
        if (not isinstance(asset, str) or PurePosixPath(asset).name != asset
                or asset in {'.', '..', 'component-manifest.json', 'release-metadata.json'}):
            raise ValueError('Invalid component payload asset')
        payload = bundle.read(asset)
        if hashlib.sha256(payload).hexdigest() != entry['sha256']:
            raise ValueError('Candidate payload checksum mismatch')
        return manifest, entry, payload


def build_source(entry, source, version, package, architecture, identity):
    original = entry.get('build_source_commit', source)
    if (not SHA.fullmatch(original) or subprocess.run(
            ['git', 'merge-base', '--is-ancestor', original, source], capture_output=True).returncode
            or fingerprint(original, version, package, architecture) != identity):
        raise ValueError('Original build source does not match verified payload inputs')
    return original


def build_checkout(entry, original, version, package, architecture, identity, repository, request=api):
    selected = entry.get('build_checkout_commit', original)
    if selected == original:
        return original
    if (not SHA.fullmatch(selected) or
            release_resolver().main_release_source(repository, selected, request) != original or
            fingerprint(selected, version, package, architecture) != identity):
        raise ValueError('Original actual build checkout differs from its verified canonical payload source')
    return selected


def normalize_payloads(destination):
    spec = importlib.util.spec_from_file_location('candidate_normalization', Path(__file__).with_name('normalize.py'))
    normalizer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(normalizer)
    normalizer.normalize_payloads(destination)


def unchanged_release(repository, source, channel, package, architecture, request=api, *, prefix="v"):
    identity = fingerprint(source, '', package, architecture)
    # An identical beta can satisfy an alpha request when no alpha matches.
    channels = '(?:alpha|beta)' if channel == 'alpha' else channel
    pattern = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+' +
                         (r'$' if channel == 'stable' else rf'-{channels}\.[0-9]+$'))
    releases = request(repository, 'releases?per_page=100')
    if channel == 'alpha':
        releases = sorted(releases, key=lambda release: '-beta.' in str(release.get('tag_name', '')))
    for release in releases:
        try:
            numeric = version_from_tag(release['tag_name'], prefix)
            if not pattern.fullmatch(numeric) or (channel == 'stable' and release['draft']):
                continue
            original = release_source(repository, release, package)
            if (not subprocess.run(['git', 'merge-base', '--is-ancestor', original, source],
                                   capture_output=True).returncode
                    and fingerprint(original, '', package, architecture) == identity):
                return release['tag_name']
        except (subprocess.CalledProcessError, ValueError, KeyError) as error:
            print(f'Previous release is not a reusable source baseline: {error}')
    return ''


def release_source(repository, release, package):
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / 'component-manifest.json'
        release_asset(repository, release['assets'], path.name, path)
        manifest = json.loads(path.read_text())
    original = manifest['source_commit']
    entry = manifest['packages'][package]
    if (not SHA.fullmatch(original) or manifest['release_tag'] != release['tag_name']
            or entry['source_commit'] != original or not DIGEST.fullmatch(entry['sha256'])):
        raise ValueError('Release source manifest identity differs')
    return original


def release_asset(repository, assets, name, destination):
    selected = [asset for asset in assets if asset['name'] == name]
    if len(selected) != 1:
        raise ValueError(f'Missing unique published asset: {name}')
    asset = selected[0]
    with destination.open('xb') as stream:
        subprocess.run(['gh', 'api', '-H', 'Accept: application/octet-stream',
                        f"repos/{repository}/releases/assets/{asset['id']}"], stdout=stream, check=True)
    checksum = asset.get('digest')
    if checksum and checksum != 'sha256:' + digest(destination):
        raise ValueError('Published asset transport checksum mismatch')
    return asset


def validate_metadata(metadata, repository, source, version):
    commit = metadata.get('commit', '')
    if (metadata.get('schema_version') != 1 or metadata.get('repository') != repository
            or metadata.get('release_tag') != version or not SHA.fullmatch(commit)
            or not isinstance(metadata.get('requires'), list)
            or any(not isinstance(item, dict) for item in metadata['requires'])
            or subprocess.run(['git', 'merge-base', '--is-ancestor', commit, source],
                              capture_output=True).returncode):
        raise ValueError('Prior dependency metadata differs from the verified source')
    return metadata


def read_release_metadata(repository, release, work, source, version):
    path = Path(work) / 'release-metadata.json'
    release_asset(repository, release['assets'], path.name, path)
    return validate_metadata(json.loads(path.read_text()), repository, source, version)


def write_reused_metadata(destination, metadata, notes, repository, source, version):
    metadata = dict(validate_metadata(metadata, repository, source, version))
    metadata['source_metadata_commit'] = metadata['commit']
    metadata['commit'] = source
    (destination / 'release-metadata.json').write_text(json.dumps(metadata, indent=2) + '\n')
    (destination / 'release-notes.md').write_text(notes)


def matching_releases(repository, version, request):
    matches = []
    for page in range(1, 101):
        suffix = '' if page == 1 else f'&page={page}'
        rows = request(repository, 'releases?per_page=100' + suffix)
        matches.extend(row for row in rows if row['tag_name'] == version)
        if len(rows) < 100:
            return matches
    raise ValueError('Release listing exceeded the pagination limit')


def restore_release(repository, source, version, package, architecture, identity, destination, request=api, *, pending=False):
    try:
        release = request(repository, f'releases/tags/{version}')
    except subprocess.CalledProcessError:
        # GitHub's tag endpoint cannot find an unpublished draft without a Git tag.
        matches = matching_releases(repository, version, request)
        if len(matches) != 1:
            raise ValueError('Expected one exact existing channel release')
        release = matches[0]
    if release['tag_name'] != version:
        raise ValueError('Expected the exact existing channel release')
    with tempfile.TemporaryDirectory() as work:
        manifest_path = Path(work) / 'component-manifest.json'
        release_asset(repository, release['assets'], manifest_path.name, manifest_path)
        manifest = json.loads(manifest_path.read_text())
        entry = manifest['packages'][package]
        original = manifest['source_commit']
        if (manifest['release_tag'] != version or not SHA.fullmatch(original)
                or entry['source_commit'] != original or entry['release_tag'] != version
                or entry['architecture'] != architecture or not DIGEST.fullmatch(entry['sha256'])):
            raise ValueError('Published payload identity differs')
        tag = subprocess.run(['git', 'rev-parse', f'{version}^{{commit}}'], capture_output=True, text=True)
        tagged = tag.stdout.strip() if tag.returncode == 0 else release.get('target_commitish')
        if tag.returncode and not release['draft']:
            raise ValueError('Published release tag is missing')
        if tagged != original or subprocess.run(['git', 'merge-base', '--is-ancestor', original, source],
                                               capture_output=True).returncode:
            raise ValueError('Published source does not match its canonical tag history')
        if fingerprint(original, version, package, architecture) != identity:
            raise ValueError('Published payload inputs differ')
        original_build = build_source(entry, original, version, package, architecture, identity)
        original_checkout = build_checkout(entry, original_build, version, package, architecture, identity, repository)
        metadata = read_release_metadata(repository, release, work, original, version)
        name = entry['asset']
        if not isinstance(name, str) or PurePosixPath(name).name != name or not name.endswith('.tar.gz'):
            raise ValueError('Invalid published payload asset')
        payload = Path(work) / name
        asset = release_asset(repository, release['assets'], name, payload)
        if digest(payload) != entry['sha256']:
            raise ValueError('Published payload checksum mismatch')
        staging = Path(work) / 'payloads'
        staging.mkdir()
        (staging / name).write_bytes(payload.read_bytes())
        for extra, checksum in retained_web_assets(repository, additional_assets(manifest)).items():
            extra_path = Path(work) / extra
            release_asset(repository, release['assets'], extra, extra_path)
            if digest(extra_path) != checksum:
                raise ValueError('Additional published payload checksum mismatch')
            (staging / extra).write_bytes(extra_path.read_bytes())
        if pending:
            if original != source:
                project = configured_component(repository, package, architecture)
                if not project.get('payload_paths'):
                    raise ValueError('Pending stable draft differs from the selected exact source')
            if (not release['draft'] or release['prerelease'] or release['target_commitish'] != original
                    or manifest.get('release_required') is not True or manifest.get('input_sha256') != identity):
                raise ValueError('Pending stable draft differs from the selected exact source')
            expected = {name, *retained_web_assets(repository, additional_assets(manifest)), 'component-manifest.json',
                        'release-metadata.json'}
            if {asset['name'] for asset in release['assets']
                    if not redundant_web_asset(repository, asset['name'])} - {'release-notes.md'} != expected:
                raise ValueError('Pending stable draft lacks the complete candidate asset set')
            if any(not str(asset.get('digest', '')).startswith('sha256:') for asset in release['assets']
                   if not redundant_web_asset(repository, asset['name'])):
                raise ValueError('Pending stable draft requires verified asset digests')
            for metadata_name in ('component-manifest.json', 'release-metadata.json'):
                path = Path(work) / metadata_name
                if not path.exists():
                    release_asset(repository, release['assets'], metadata_name, path)
                (staging / metadata_name).write_bytes(path.read_bytes())
        notes = release.get('body') or ''
        if release.get('body') is None and any(asset['name'] == 'release-notes.md' for asset in release['assets']):
            notes_path = Path(work) / 'release-notes.md'
            if not notes_path.exists():
                release_asset(repository, release['assets'], notes_path.name, notes_path)
            notes = notes_path.read_text()
        if pending:
            (staging / 'release-notes.md').write_text(notes)
        install_assets(staging, destination)
    return {'build_source_commit': original_build,
            **({'build_checkout_commit': original_checkout} if original_checkout != original_build else {}),
            'dependency_metadata': metadata, 'release_notes': notes,
            'expected_payload_sha256': entry['sha256'],
            'expected_additional_assets': retained_web_assets(repository, additional_assets(manifest)),
            'reused_from': {'repository': repository, 'release_id': release['id'],
                            'artifact_id': asset['id'], 'sha256': entry['sha256'], 'source_commit': original}}


def restore(repository, source, package, identity, destination, request=api):
    runs = request(repository, 'actions/workflows/prepare-release.yml/runs?status=success&per_page=100')
    for run in runs['workflow_runs']:
        if (run['status'] != 'completed' or run['conclusion'] != 'success'
                or run['event'] != 'workflow_dispatch' or run['head_branch'] not in {'main', 'develop'}
                or run['path'] != '.github/workflows/prepare-release.yml'
                or run['head_repository']['full_name'] != repository):
            continue
        artifacts = request(repository, f"actions/runs/{run['id']}/artifacts?per_page=100")
        for artifact in artifacts['artifacts']:
            if artifact['expired'] or artifact['name'] != 'component-candidate':
                continue
            restored = restore_artifact(repository, source, run, artifact, package, identity, destination, request)
            if restored:
                return restored
    return None


def restore_artifact(repository, selected_source, run, artifact, package, identity, destination, request):
    checksum = artifact.get('digest', '').removeprefix('sha256:')
    if (not DIGEST.fullmatch(checksum) or artifact['workflow_run']['id'] != run['id']
            or artifact['workflow_run']['head_sha'] != run['head_sha']):
        raise ValueError('Candidate artifact has no verified workflow association or digest')
    with tempfile.TemporaryDirectory() as work:
        archive = Path(work) / 'candidate.zip'
        with archive.open('xb') as stream:
            subprocess.run(['gh', 'api', f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"],
                           stdout=stream, check=True)
        if digest(archive) != checksum:
            raise ValueError('Candidate artifact transport checksum mismatch')
        try:
            manifest, entry, payload = read_payload(archive, package, identity)
        except ValueError as error:
            if str(error) == 'Candidate input identity differs':
                return None
            raise
        source = manifest['source_commit']
        if not SHA.fullmatch(source):
            raise ValueError('Invalid candidate source')
        with zipfile.ZipFile(archive) as bundle:
            has_receipt = SOURCE_RECEIPT in bundle.namelist()
            if has_receipt:
                record = json.loads(bundle.read(SOURCE_RECEIPT))
                if (record['repository'] != repository or record['run_id'] != run['id']
                        or record['workflow_commit'] != run['head_sha'] or run['head_branch'] != 'main'
                        or record['source_commit'] != source):
                    raise ValueError('Candidate receipt differs from the exact prior build')
                release_resolver().verify_receipt(record, request=request)
                tooling = {'repository': repository, 'run_id': run['id'],
                           'workflow_commit': run['head_sha'], 'run_attempt': run['run_attempt']}
                record_tooling(tooling, json.loads(bundle.read(TOOLING_RECEIPT)))
                verify_tooling(tooling, request=request)
        if not has_receipt:
            comparison = request(repository, f"compare/{source}...{run['head_sha']}")
            if comparison['status'] not in {'ahead', 'identical'}:
                raise ValueError('Candidate source is not on its trusted workflow history')
        if subprocess.run(['git', 'merge-base', '--is-ancestor', source, selected_source],
                          capture_output=True).returncode:
            return None
        if fingerprint(source, manifest['release_tag'], package, entry['architecture']) != identity:
            raise ValueError('Recorded inputs differ from the actual source tree')
        original_build = build_source(entry, source, manifest['release_tag'], package, entry['architecture'], identity)
        original_checkout = build_checkout(entry, original_build, manifest['release_tag'], package, entry['architecture'], identity, repository, request)
        with zipfile.ZipFile(archive) as bundle:
            metadata = validate_metadata(json.loads(bundle.read('release-metadata.json')),
                                         repository, source, manifest['release_tag'])
            notes = bundle.read('release-notes.md').decode('utf-8')
        staging = Path(work) / 'payloads'
        staging.mkdir()
        restore_extra_zip_assets(archive, manifest, staging, repository)
        (staging / entry['asset']).write_bytes(payload)
        install_assets(staging, destination)
    return {'build_source_commit': original_build,
            **({'build_checkout_commit': original_checkout} if original_checkout != original_build else {}),
            'dependency_metadata': metadata, 'release_notes': notes,
            'expected_payload_sha256': entry['sha256'],
            'expected_additional_assets': retained_web_assets(repository, additional_assets(manifest)),
            'reused_from': {'repository': repository, 'run_id': run['id'],
                            'artifact_id': artifact['id'], 'sha256': checksum,
                            'source_commit': source}}


def finalize(destination, repository, source, version, package, architecture, identity, provenance, changed=True, normalize=False, *, prefix="v"):
    for path in destination.glob('*.zip'):
        if redundant_web_asset(repository, path.name):
            path.unlink()
    if normalize:
        normalize_payloads(destination)
    assets = [p for p in destination.iterdir() if p.is_file() and p.name.endswith('.tar.gz')]
    if len(assets) != 1:
        raise ValueError('Expected exactly one component payload tar.gz')
    asset = assets[0]
    provenance = dict(provenance)
    provenance.pop('rebuilt', None)
    provenance.pop('dependency_metadata', None)
    provenance.pop('release_notes', None)
    expected = provenance.pop('expected_payload_sha256', None)
    expected_extra = provenance.pop('expected_additional_assets', None)
    extra = {p.name: digest(p) for p in destination.glob('*.zip')}
    if expected_extra is not None and extra != retained_web_assets(repository, expected_extra):
        raise ValueError('Rebuilt additional assets differ from the previously verified payloads')
    if expected and digest(asset) != expected:
        raise ValueError('Rebuilt bytes differ from the previously verified payload')
    actual_build = provenance.pop('build_checkout_commit', provenance.get('build_source_commit', os.environ.get('CANDIDATE_BUILD_CHECKOUT', source)))
    entry = {'asset': asset.name, 'sha256': digest(asset), 'version': version_from_tag(version, prefix),
             'release_tag': version, 'source_commit': source, 'architecture': architecture,
             'build_source_commit': source, **provenance}
    if actual_build != entry['build_source_commit']:
        if not SHA.fullmatch(actual_build):
            raise ValueError('Expected an exact actual build checkout')
        entry['build_checkout_commit'] = actual_build
    manifest = {'schema_version': 1, 'repository': repository, 'source_commit': source,
                'release_tag': version, 'input_sha256': identity, 'release_required': changed,
                'additional_assets': extra,
                'packages': {package: entry}}
    (destination / 'component-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')


def reuse_payload(provenance, force, pending):
    if pending and not provenance:
        raise ValueError('A pending stable draft requires verified provenance')
    return provenance is not None and (pending or not force)


def restore_selected(repository, source, version, package, architecture, identity, destination, changed, force, *, pending=False):
    if pending:
        return restore_release(repository, source, version, package, architecture, identity, destination, pending=True)
    if force and changed:
        return None
    provenance = None
    try:
        provenance = restore_release(repository, source, version, package, architecture, identity, destination)
    except (subprocess.CalledProcessError, ValueError, KeyError) as error:
        print(f'Published payload unavailable: {error}')
    if provenance is None:
        try:
            provenance = restore(repository, source, package, identity, destination)
        except (subprocess.CalledProcessError, ValueError, KeyError, zipfile.BadZipFile) as error:
            print(f'Candidate reuse unavailable: {error}')
    if provenance is None and not changed:
        raise ValueError('Unchanged version needs a prior verified payload; no compatible artifact remains')
    if force and provenance is not None:
        assets = list(destination.glob('*.tar.gz'))
        if len(assets) != 1:
            raise ValueError('Expected one reusable payload before forced rebuild')
        provenance['expected_payload_sha256'] = digest(assets[0])
        provenance['rebuilt'] = True
        provenance['expected_additional_assets'] = {p.name: digest(p) for p in destination.glob('*.zip')}
        for path in [assets[0], *destination.glob('*.zip')]:
            path.unlink()
    return provenance


def write_current_metadata(destination, path, original, notes, repository, source, version, changed):
    metadata = dict(validate_metadata(json.loads(Path(path).read_text()), repository, source, version))
    if metadata['commit'] != source:
        raise ValueError('Current dependency metadata must identify the exact prepared source')
    if original is not None:
        metadata.setdefault('source_metadata_commit', original['commit'])
        metadata.setdefault('source_metadata_requires', original['requires'])
    (destination / 'release-metadata.json').write_text(json.dumps(metadata, indent=2) + '\n')
    if not changed:
        if original is None:
            raise ValueError('Unchanged payload requires its verified original metadata')
        (destination / 'release-notes.md').write_text(notes)


def configured_projects():
    path = Path(__file__).resolve().parents[3] / 'config/projects.toml'
    return tomllib.loads(path.read_text())['projects']


def configured_component(repository, package, architecture):
    selected = [project for project in configured_projects().values()
                if project['repository'] == repository and project.get('package') == package]
    if len(selected) != 1 or selected[0].get('architecture') != architecture:
        raise ValueError('Component identity differs from the shared project configuration')
    return selected[0]


def configured_prefix(repository, package, architecture):
    return tag_prefix(configured_component(repository, package, architecture))


def main():
    repository, source, version, package, architecture = [os.environ['CANDIDATE_' + key]
        for key in ('REPOSITORY', 'SOURCE', 'VERSION', 'PACKAGE', 'ARCHITECTURE')]
    project = configured_component(repository, package, architecture)
    prefix = tag_prefix(project)
    if os.environ['CANDIDATE_MODE'] == 'configuration':
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'tag-prefix={prefix}\n')
            paths = project.get('payload_paths', [])
            if paths:
                output.write('change-path=' + ' '.join([*paths, ':(exclude)**/README.md']) + '\n')
        return
    if not SHA.fullmatch(source):
        raise ValueError('Expected an immutable source')
    if os.environ['CANDIDATE_MODE'] == 'baseline':
        tag = unchanged_release(repository, source, os.environ['CANDIDATE_CHANNEL'], package, architecture, prefix=prefix)
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'unchanged-tag={tag}\n')
        return
    version_from_tag(version, prefix)
    destination = Path(os.environ['CANDIDATE_DIRECTORY'])
    identity = fingerprint(source, version, package, architecture)
    state = Path(os.environ['RUNNER_TEMP']) / 'component-candidate-provenance.json'
    changed = os.environ.get('CANDIDATE_CHANGED', 'true') == 'true'
    if os.environ['CANDIDATE_MODE'] == 'restore':
        provenance = restore_selected(repository, source, version, package, architecture, identity,
                                      destination, changed, os.environ['CANDIDATE_FORCE'] == 'true',
                                      pending=os.environ.get('CANDIDATE_PENDING_DRAFT') == 'true')
        destination.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps(provenance or {}))
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            pending = os.environ.get('CANDIDATE_PENDING_DRAFT') == 'true'
            reused = reuse_payload(provenance, os.environ['CANDIDATE_FORCE'] == 'true', pending)
            if pending:
                print('Restored verified stable draft. Preserved payload and edited notes.')
            output.write(f'reused={str(reused).lower()}\ninput-sha256={identity}\n')
    elif os.environ['CANDIDATE_MODE'] == 'finalize':
        provenance = json.loads(state.read_text())
        rebuilt = provenance.pop('rebuilt', not provenance)
        metadata = provenance.pop('dependency_metadata', None)
        notes = provenance.pop('release_notes', '')
        current = os.environ.get('CANDIDATE_METADATA_FILE', '')
        if current:
            write_current_metadata(destination, current, metadata, notes, repository, source, version, changed)
        elif not changed:
            if metadata is None:
                raise ValueError('Unchanged payload requires its verified dependency metadata')
            write_reused_metadata(destination, metadata, notes, repository, source, version)
        finalize(destination, repository, source, version, package, architecture, identity,
                 provenance, changed, normalize=rebuilt, prefix=prefix)
    else:
        raise ValueError('Expected restore or finalize mode')


if __name__ == '__main__':
    main()
