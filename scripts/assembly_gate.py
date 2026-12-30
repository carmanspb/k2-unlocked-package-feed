# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 219259732+carmanspb@users.noreply.github.com
# Source: https://github.com/carmanspb/k2-unlocked-platform
# Adapted for shared prepared release publication, 2026-12-07.
"""Verify firmware assembly receipts before publishing their selected inputs."""

import base64
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tarfile
import zipfile

import candidate_sources as candidates
from candidate_artifacts import select_artifact
from build_feed import valid_feed_schema

DISTRIBUTION = 'carmanspb/k2-unlocked'
FEED = 'carmanspb/k2-unlocked-package-feed'
ASSEMBLE = '.github/workflows/assemble-candidate.yml'
PREPARE = '.github/workflows/prepare-release.yml'


def artifact_source(repository, run_id, workflow, name, artifact_id=None, run_attempt=None):
    if not re.fullmatch('[1-9][0-9]*', str(run_id)):
        raise ValueError('Expected a positive workflow run ID')
    endpoint = f'actions/runs/{run_id}'
    if run_attempt is not None:
        if not re.fullmatch('[1-9][0-9]*', str(run_attempt)):
            raise ValueError('Expected a positive saved assembly run attempt')
        endpoint += f'/attempts/{run_attempt}'
    run = candidates.github_json(repository, endpoint)
    if run_attempt is not None and (run.get('id') != int(run_id) or run.get('run_attempt') != int(run_attempt)):
        raise ValueError('Assembly run differs from the saved attempt')
    if artifact_id is not None:
        if run_attempt is None and 'run_attempt' in run:
            raise ValueError('Saved assembly artifact requires its matching successful run attempt')
        if not re.fullmatch('[1-9][0-9]*', str(artifact_id)):
            raise ValueError('Expected a positive persisted artifact ID')
        asset = candidates.artifact_record(repository, int(artifact_id))
        assets = [asset] if (asset['name'] == name and asset['workflow_run']['id'] == int(run_id)) else []
    elif 'run_attempt' in run:
        if (repository, workflow, name) != (DISTRIBUTION, ASSEMBLE, 'firmware-candidate'):
            raise ValueError('Unknown trusted assembly artifact emitter')
        assets = [select_artifact(repository, run, name,
            'Validate the selected feed and assemble requested firmware', request=candidates.github_json)]
    else:
        matches = candidates.github_json(repository, f'actions/runs/{run_id}/artifacts?name={name}')
        assets = [item for item in matches['artifacts'] if item['name'] == name]
    if len(assets) != 1:
        raise ValueError(f'Expected exactly one {name} artifact')
    asset, = assets
    source = run['head_sha']
    if run['head_branch'] == 'main' and repository not in {FEED, DISTRIBUTION}:
        source = candidates.stable_source(repository, source)
    result = {'repository': repository, 'workflow': workflow, 'run_id': int(run_id),
            'artifact_id': asset['id'], 'sha256': asset['digest'].removeprefix('sha256:'),
            'source_commit': source, 'workflow_commit': run['head_sha'], 'branch': run['head_branch']}
    if 'run_attempt' in run:
        result['run_attempt'] = run['run_attempt']
    return result


def documentation_path(value):
    path = PurePosixPath(value)
    return (path.parts[0] in {'docs', '.agents'} or
            (len(path.parts) == 1 and path.suffix.lower() == '.md'))


def verify_promotion(firmware, channel, promotion_sha=None):
    if channel in {'alpha', 'beta'}:
        if firmware.get('source_branch', firmware['branch']) != 'develop':
            raise ValueError('Candidate releases require distribution assembly on develop')
        target = candidates.github_json(DISTRIBUTION, 'branches/develop')['commit']['sha']
        if not candidates.source_contains(DISTRIBUTION, firmware['source_commit'], target):
            raise ValueError('Assembly source no longer belongs to distribution develop')
        return
    if promotion_sha and not candidates.SHA.fullmatch(promotion_sha):
        raise ValueError('Expected an exact approved promotion snapshot SHA')
    main = promotion_sha or candidates.github_json(DISTRIBUTION, 'branches/main')['commit']['sha']
    promoted = candidates.stable_source(DISTRIBUTION, main)
    comparison = candidates.github_json(DISTRIBUTION, f"compare/{firmware['source_commit']}...{promoted}")
    if comparison['status'] not in {'ahead', 'identical'} or len(comparison['files']) >= 300:
        raise ValueError('Stable assembly must belong to the approved promotion history')
    for item in comparison['files']:
        paths = [item['filename'], item.get('previous_filename', item['filename'])]
        if not all(documentation_path(path) for path in paths):
            raise ValueError('Assembly inputs changed after the validated firmware run')


def verify_identity(firmware, selection, identity, candidate_sha256):
    request = selection.get('orchestration', {}).get('request_id')
    if 'orchestration' in selection:
        if type(request) is not int or request < 1:
            raise ValueError('Coordinated assembly requires a positive request run ID')
        commit = selection['orchestration'].get('workflow_commit', '')
        if not isinstance(commit, str) or not candidates.SHA.fullmatch(commit):
            raise ValueError('Coordinated assembly requires an exact coordinator workflow source')
    if identity is None:
        if 'orchestration' in selection:
            raise ValueError('Coordinated assembly requires an exact release identity receipt')
        return
    if 'verification_only' in identity:
        raise ValueError('Verification-only assembly cannot enter the release publication gate')
    workflow = firmware.get('workflow_commit', firmware['source_commit'])
    expected = {'schema_version': 1, 'repository': DISTRIBUTION, 'channel': selection['channel'],
                'source_commit': firmware['source_commit'] if firmware.get('branch') == 'main' else workflow, 'workflow_commit': workflow,
                'candidate_sha256': candidate_sha256, 'request_id': request}
    if firmware.get('branch') == 'main':
        expected.update(source_branch='develop', workflow_ref='main')
    if any(identity.get(key) != value for key, value in expected.items()):
        raise ValueError('Release identity differs from the exact assembled candidate or workflow')
    if type(selection.get('full_firmware')) is not bool:
        raise ValueError('Release identity requires an explicit firmware assembly choice')
    version, tag = identity.get('version'), identity.get('tag')
    if not selection['full_firmware']:
        if version is not None or tag is not None:
            raise ValueError('Component-only assembly cannot allocate a distribution version')
        return
    number = r'(?:0|[1-9][0-9]*)'
    suffix = '' if selection['channel'] == 'stable' else rf"-{selection['channel']}\.[1-9][0-9]*"
    if not isinstance(version, str) or not re.fullmatch(rf'{number}\.{number}\.{number}{suffix}', version):
        raise ValueError('Firmware release identity version differs from the selected channel')
    if firmware.get('branch') == 'main':
        updater = identity.get('updater_source', '')
        if not isinstance(updater, str) or not candidates.SHA.fullmatch(updater):
            raise ValueError('Current full assembly identity requires the exact updater source')
        platform = selection.get('platform', {})
        if 'source' in platform:
            if updater != platform['source']['source_commit']:
                raise ValueError('Assembly updater source differs from selected Platform')
        else:
            target = candidates.github_json('carmanspb/k2-unlocked-platform', 'branches/main')['commit']['sha']
            if not candidates.source_contains('carmanspb/k2-unlocked-platform', updater, target):
                raise ValueError('Retained Platform updater source no longer belongs to main')
    if tag != 'v' + version or selection.get('version', version) != version:
        raise ValueError('Firmware release tag or legacy version assertion differs from its identity')


def read_receipt(run_id, destination, promotion_sha=None, artifact_id=None, run_attempt=None):
    firmware = artifact_source(DISTRIBUTION, run_id, ASSEMBLE, 'firmware-candidate', artifact_id, run_attempt)
    if firmware['branch'] == 'main':
        candidates.validate_source(firmware, {'repository': DISTRIBUTION}, unresolved_preparation=True)
        archive = candidates.download_verified_bytes(firmware, destination / 'firmware.zip')
    else:
        archive = candidates.download_candidate(firmware, {'repository': DISTRIBUTION}, destination / 'firmware.zip')
    with zipfile.ZipFile(archive) as bundle:
        files = candidates.members(bundle)
        selection = candidates.read_json(bundle, files, 'candidate-selection.json')
        inputs = candidates.read_json(bundle, files, 'assembly-inputs.json')
        identity = (candidates.read_json(bundle, files, 'release-identity.json')
                    if 'release-identity.json' in files else None)
        checksum = hashlib.sha256(bundle.read(files['candidate-selection.json'])).hexdigest()
    if selection.get('schema_version') != 1 or inputs.get('schema') != 2:
        raise ValueError('Expected candidate schema 1 and assembly schema 2 receipts')
    if selection.get('channel') not in {'alpha', 'beta', 'stable'}:
        raise ValueError('Invalid assembled release channel')
    if firmware['branch'] == 'main':
        if (not isinstance(identity, dict) or identity.get('source_branch') != 'develop'
                or not candidates.SHA.fullmatch(identity.get('source_commit', ''))):
            raise ValueError('Main assembly requires an exact reviewed develop integration source')
        workflow = firmware['workflow_commit']
        main = candidates.github_json(DISTRIBUTION, 'branches/main')['commit']['sha']
        if not candidates.source_contains(DISTRIBUTION, workflow, main):
            raise ValueError('Assembly workflow no longer belongs to distribution main')
        firmware.update(source_commit=identity['source_commit'], source_branch='develop')
        target = candidates.github_json(DISTRIBUTION, 'branches/develop')['commit']['sha']
        if not candidates.source_contains(DISTRIBUTION, firmware['source_commit'], target):
            raise ValueError('Assembly source no longer belongs to distribution develop')
        selected = candidates.github_json(DISTRIBUTION,
            f"contents/config/release-candidate.json?ref={firmware['source_commit']}")
        if (selected.get('encoding') != 'base64'
                or hashlib.sha256(base64.b64decode(selected['content'])).hexdigest() != checksum):
            raise ValueError('Assembly candidate differs from the exact reviewed develop integration file')
    verify_identity(firmware, selection, identity, checksum)
    verify_promotion(firmware, selection['channel'], promotion_sha)
    return selection, inputs


def signed_manifest(bundle):
    with tarfile.open(bundle, 'r:gz') as archive:
        files = {}
        for member in archive.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or '..' in path.parts or not (member.isdir() or member.isfile()):
                raise ValueError('Missing or unsafe signed feed manifest or member')
            if member.isdir():
                continue
            if str(path) in files or member.size > candidates.MAX_FILE_SIZE:
                raise ValueError('Missing or unsafe signed feed manifest or member')
            files[str(path)] = member
        if 'manifest.json' not in files or files['manifest.json'].size > 4 * 1024 * 1024:
            raise ValueError('Missing or unsafe signed feed manifest')
        manifest = json.load(archive.extractfile(files['manifest.json']))
        if manifest.get('signed') is not True or manifest.get('test_only') or manifest.get('architecture') != 'armv7':
            raise ValueError('Expected a production signed feed')
        expected = {'armv7/Packages.adb': manifest['index_sha256'],
                    'keys/k2-unlocked.rsa.pub': manifest['signing_key_sha256']}
        for entry in manifest['packages'].values():
            if Path(entry['asset']).name != entry['asset']:
                raise ValueError('Unsafe signed APK asset')
            name = 'armv7/' + entry['asset']
            if name in expected:
                raise ValueError('Duplicate signed APK asset')
            expected[name] = entry['sha256']
        if set(files) != {'manifest.json', *expected}:
            raise ValueError('Signed feed inventory differs from its manifest')
        for name, checksum in expected.items():
            if (not candidates.DIGEST.fullmatch(checksum)
                    or hashlib.file_digest(archive.extractfile(files[name]), 'sha256').hexdigest() != checksum):
                raise ValueError('Signed feed member checksum differs')
    return manifest


def feed_transport(selection):
    source = selection['feed']['source']
    if source['repository'] == FEED and source['workflow'] == PREPARE:
        return FEED, 'candidate-apk-feed', {}
    request = selection.get('orchestration', {})
    if (source['repository'] != DISTRIBUTION or selection.get('release_feed') is not False
            or source['run_id'] != request.get('request_id')
            or source['source_commit'] != request.get('workflow_commit')):
        raise ValueError('Reused signed feed differs from its exact Root request relay')
    return DISTRIBUTION, 'reused-signed-feed', {
        'control_policy': candidates.ROOT_SIGNED_FEED_RELAY, 'wait_timeout': 180}


def verify_stable_inventory(selection, manifest):
    if selection['channel'] != 'stable':
        return
    number = r'(?:0|[1-9][0-9]*)'
    version = rf'{number}\.{number}\.{number}'
    if not re.fullmatch(version, selection['platform']['version']):
        raise ValueError('Stable firmware requires a stable Platform version')
    for package, entry in manifest['packages'].items():
        if not isinstance(entry.get('version'), str) or not re.fullmatch(version + r'-r[0-9]+', entry['version']):
            raise ValueError(f'Stable firmware requires a stable APK version: {package}')


def verify_feed(selection, inputs, destination):
    selected = selection['feed']
    source = selected['source']
    repository, artifact_name, policy = feed_transport(selection)
    archive = candidates.download_candidate(source, {'repository': repository}, destination / 'feed.zip', **policy)
    artifact = candidates.github_json(repository, f"actions/artifacts/{source['artifact_id']}")
    if artifact['name'] != artifact_name:
        raise ValueError('Incorrect signed feed artifact name')
    with zipfile.ZipFile(archive) as bundle:
        files = candidates.members(bundle)
        target = destination / 'apk-feed.tar.gz'
        with bundle.open(files['apk-feed.tar.gz']) as incoming, target.open('xb') as output:
            shutil.copyfileobj(incoming, output)
    checksum = candidates.digest(target)
    required = {'repository': repository, 'branch': source['branch'], 'revision': source['source_commit'],
                'filename': target.name, 'sha256': checksum}
    if selected['bundle_sha256'] != checksum or any(
            inputs['artifacts']['apk-feed'].get(key) != value for key, value in required.items()):
        raise ValueError('Assembled APK feed differs from the approved signed candidate')
    manifest = signed_manifest(target)
    if (not valid_feed_schema(manifest) or manifest.get('signed') is not True
            or (repository == FEED and manifest.get('candidate_channel') != selection['channel'])):
        raise ValueError('Expected the signed feed for the assembled release channel')
    verify_stable_inventory(selection, manifest)
    platform = inputs['artifacts']['platform']
    recorded = manifest['candidate_sources']['platform']
    if (manifest['platform_rootfs_sha256'] != platform['sha256']
            or recorded['sha256'] != platform['sha256'] or recorded['source_commit'] != platform['revision']
            or recorded['version'] != selection['platform']['version']):
        raise ValueError('Signed feed Platform differs from the actual assembly input')
    selected_platform = selection['platform'].get('source', {})
    if candidates.explicit_source(selected_platform) and not candidates.same_prepared_source(recorded.get('candidate_source'), selected_platform):
        raise ValueError('Signed feed Platform source receipt differs from the approved selection')
    return manifest


def verify_assembly(run_id, destination, promotion_sha=None, artifact_id=None, run_attempt=None):
    destination.mkdir(parents=True)
    selection, inputs = read_receipt(run_id, destination, promotion_sha, artifact_id, run_attempt)
    return selection, inputs, verify_feed(selection, inputs, destination)


def verify_package_sources(selection, feed, project_name, packages):
    source = selection['components'][project_name]
    selected = feed['candidate_sources']['packages']
    for name, package in packages.items():
        record = selected[name]
        if record.get('candidate_source') != source:
            raise ValueError(f'Assembled feed used another candidate for {name}')
        fields = ('asset', 'sha256', 'version', 'release_tag', 'source_commit')
        if any(record.get(key) != package[key] for key in fields):
            raise ValueError(f'Assembled feed payload identity differs for {name}')
