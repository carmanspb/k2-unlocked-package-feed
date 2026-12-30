"""Verify component payloads transported through GitHub Actions artifacts."""

import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile
import time
import zipfile

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_tags import package_version, version_from_tag

SHA = re.compile(r'[0-9a-f]{40}')
DIGEST = re.compile(r'[0-9a-f]{64}')
MAX_FILE_SIZE = 1024 * 1024 * 1024
ROOT_SIGNED_FEED_RELAY = 'root-signed-feed-relay'
ROOT_PREPARED_INPUTS = 'root-prepared-inputs'
ROOT_RELAY_REPOSITORY = 'carmanspb/k2-unlocked'
ROOT_RELAY_WORKFLOW = '.github/workflows/prepare-selected-release.yml'
ROOT_CONTROL_POLICIES = {
    ROOT_SIGNED_FEED_RELAY: (ROOT_RELAY_WORKFLOW, 'reused-signed-feed'),
    ROOT_PREPARED_INPUTS: ('.github/workflows/propose-release-candidate.yml', 'candidate-assembly-inputs'),
}


class CandidateUnavailable(ValueError):
    """The verified run's temporary artifact expired or was removed."""


def github_json(repository, endpoint, *, timeout=None):
    api_path = f'repos/{repository}/{endpoint}'
    try:
        response = subprocess.check_output(['gh', 'api', api_path],
                                           text=True, stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or '').strip()
        if detail:
            error.add_note(f'GitHub API error for {api_path}: {detail!r}')
        raise
    return json.loads(response)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def release_resolver():
    script = Path(__file__).resolve().parents[1] / '.github/actions/release-source/resolve.py'
    spec = importlib.util.spec_from_file_location('release_source', script)
    resolver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resolver)
    return resolver


def verified_main_promotion(repository, workflow_commit):
    return release_resolver().verified_main_promotion(repository, workflow_commit, request=github_json)


def stable_source(repository, workflow_commit, *, historical_bootstrap=False):
    resolver = release_resolver()
    try:
        return resolver.resolve_legacy(repository, workflow_commit, 'stable', 'refs/heads/main',
                                request=github_json)['source-sha']
    except resolver.PromotionUnavailable:
        if not historical_bootstrap:
            raise
        for branch in ('main', 'develop'):
            target = github_json(repository, f'git/ref/heads/{branch}')['object']['sha']
            if not source_contains(repository, workflow_commit, target):
                raise ValueError('Historical bootstrap source must remain in both protected branch histories')
        return workflow_commit


def artifact_record(repository, artifact_id):
    try:
        return github_json(repository, f'actions/artifacts/{artifact_id}')
    except subprocess.CalledProcessError as error:
        if re.search(r'\(HTTP (?:404|410)\)', error.stderr or ''):
            raise CandidateUnavailable('Candidate artifact is no longer available') from error
        raise


def source_identity(source, project):
    repository = source['repository']
    if repository != project['repository']:
        raise ValueError('Candidate repository differs from project configuration')
    if not SHA.fullmatch(source['source_commit']) or not DIGEST.fullmatch(source['sha256']):
        raise ValueError('Candidate needs exact source and artifact SHA-256 values')
    if source['branch'] not in {'main', 'develop'}:
        raise ValueError('Candidate must come from main or develop')
    if not source['workflow'].startswith('.github/workflows/') or '..' in source['workflow']:
        raise ValueError('Invalid candidate workflow path')
    for key in ('run_id', 'artifact_id'):
        if type(source[key]) is not int or source[key] < 1:
            raise ValueError(f'Invalid candidate {key}')
    if 'run_attempt' in source and (type(source['run_attempt']) is not int or source['run_attempt'] < 1):
        raise ValueError('Invalid candidate run_attempt')
    workflow_commit = source.get('workflow_commit', source['source_commit'])
    if not SHA.fullmatch(workflow_commit):
        raise ValueError('Expected an exact workflow source commit')
    return repository, workflow_commit


def validate_control_policy(source, control_policy, wait_timeout):
    if (type(wait_timeout) not in (int, float) or not 0 <= wait_timeout <= 180):
        raise ValueError('Candidate wait timeout must be between zero and 180 seconds')
    if control_policy is None:
        if wait_timeout:
            raise ValueError('Only an explicit trusted Root relay may wait for completion')
        if (source['repository'] == ROOT_RELAY_REPOSITORY
                and source['workflow'] in {entry[0] for entry in ROOT_CONTROL_POLICIES.values()}):
            raise ValueError('Root control artifacts require an explicit named policy')
        return
    if control_policy not in ROOT_CONTROL_POLICIES:
        raise ValueError('Unknown trusted control policy')
    if (source['repository'] != ROOT_RELAY_REPOSITORY or source['branch'] != 'main'
            or source['workflow'] != ROOT_CONTROL_POLICIES[control_policy][0]
            or source['source_commit'] != source.get('workflow_commit', source['source_commit'])):
        raise ValueError('Root relay must identify its exact trusted main control workflow')


def run_endpoint(source):
    endpoint = f"actions/runs/{source['run_id']}"
    if 'run_attempt' in source:
        endpoint += f"/attempts/{source['run_attempt']}"
    return endpoint


def root_run_record(source, timeout):
    try:
        return github_json(ROOT_RELAY_REPOSITORY, run_endpoint(source), timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError('Trusted Root relay API exceeded the allowed wait') from error


def root_control_run(source, run, wait_timeout, started, control_policy):
    deadline = started + wait_timeout
    while True:
        if (run.get('id') != source['run_id'] or run['event'] != 'workflow_dispatch'
                or run['head_repository']['full_name'] != ROOT_RELAY_REPOSITORY
                or run['head_sha'] != source['source_commit'] or run['head_branch'] != 'main'
                or run['path'] != ROOT_CONTROL_POLICIES[control_policy][0]):
            raise ValueError('Root relay run differs from the selected trusted control handle')
        if run['status'] == 'completed':
            return run
        if (run['status'] not in {'queued', 'in_progress', 'waiting', 'requested', 'pending'}
                or run.get('conclusion') is not None):
            raise ValueError('Root relay is not a known active control run')
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('Trusted Root relay run did not complete within the allowed wait')
        time.sleep(min(5, remaining))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError('Trusted Root relay run did not complete within the allowed wait')
        run = root_run_record(source, remaining)


SOURCE_RECEIPT = 'release-source.json'
TOOLING_RECEIPT = 'release-tooling.json'
TOOLING_PATH = 'carmanspb/k2-unlocked-package-feed/.github/workflows/prepare-component-candidate.yml@main'
SOURCE_FIELDS = ('source_branch', 'selected_source_commit', 'workflow_ref', 'channel')


def explicit_source(source):
    return any(field in source for field in SOURCE_FIELDS)


def selected_branch(source):
    return source.get('source_branch', source['branch'])


def release_receipt(source):
    return {'schema_version': 1, 'repository': source['repository'], 'run_id': source['run_id'],
            'channel': source['channel'], 'source_branch': source['source_branch'],
            'source_commit': source['source_commit'], 'selected_source_commit': source['selected_source_commit'],
            'workflow_commit': source['workflow_commit'], 'workflow_ref': source['workflow_ref']}


def same_prepared_source(left, right):
    # A durable fallback tag may be attached after the artifact is approved.
    # It cannot change any of the original immutable preparation receipt fields.
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    return ({key: value for key, value in left.items() if key != 'fallback_release_tag'}
            == {key: value for key, value in right.items() if key != 'fallback_release_tag'})


def tooling_receipt(source):
    return {'schema_version': 1, 'repository': 'carmanspb/k2-unlocked-package-feed',
            'workflow_path': TOOLING_PATH, 'workflow_ref': 'refs/heads/main',
            'workflow_commit': source['tooling_commit'], 'run_id': source['run_id'],
            'run_attempt': source['tooling_run_attempt']}


def verify_tooling(source, request=None):
    expected = tooling_receipt(source)
    attempt = expected['run_attempt']
    if (type(attempt) is not int or attempt < 1 or attempt > source.get('run_attempt', attempt)
            or not SHA.fullmatch(expected['workflow_commit'])):
        raise ValueError('Invalid reusable release tooling receipt')
    request = request or github_json
    run = request(source['repository'], f"actions/runs/{source['run_id']}/attempts/{attempt}")
    workflows = run.get('referenced_workflows') or []
    exact = {'path': TOOLING_PATH, 'ref': 'refs/heads/main', 'sha': expected['workflow_commit']}
    if (run.get('id') != source['run_id'] or run.get('run_attempt') != attempt
            or run.get('head_sha') != source['workflow_commit']
            or run['head_repository']['full_name'] != source['repository']
            or sum(all(row.get(key) == value for key, value in exact.items()) for row in workflows) != 1):
        raise ValueError('Reusable release tooling receipt differs from the actual referenced workflow')


def record_tooling(source, record):
    source.update(tooling_commit=record['workflow_commit'], tooling_run_attempt=record['run_attempt'])
    if record != tooling_receipt(source):
        raise ValueError('Reusable release tooling receipt differs from the selected native run')


def verify_explicit_source(source):
    if (not all(field in source for field in SOURCE_FIELDS)
            or source['branch'] != source['workflow_ref']
            or source['branch'] != ('main' if source['channel'] == 'stable' else 'develop')):
        raise ValueError('Incomplete or incorrect explicit native release source')
    release_resolver().verify_receipt(release_receipt(source), request=github_json)
    if 'tooling_commit' in source or 'tooling_run_attempt' in source:
        verify_tooling(source)


def check_archive_source(source, archive, files):
    if explicit_source(source):
        if read_json(archive, files, SOURCE_RECEIPT) != release_receipt(source):
            raise ValueError('Prepared artifact source receipt differs from the selected source')
        if 'tooling_commit' in source:
            if read_json(archive, files, TOOLING_RECEIPT) != tooling_receipt(source):
                raise ValueError('Prepared artifact tooling receipt differs from the selected source')
        elif TOOLING_RECEIPT in files:
            raise ValueError('Prepared tooling receipt is missing from the selection')
    elif SOURCE_RECEIPT in files:
        raise ValueError('Prepared source receipt is missing from the selection')


def validate_release_source(source, workflow_commit):
    repository = source['repository']
    if explicit_source(source):
        verify_explicit_source(source)
        return
    if repository == 'carmanspb/k2-unlocked-package-feed':
        if (source['branch'] != 'main' or source['workflow'] != '.github/workflows/prepare-release.yml'
                or source['source_commit'] != workflow_commit):
            raise ValueError('Feed candidate must identify its exact trusted main control workflow')
    elif source['branch'] == 'develop':
        if source['source_commit'] != workflow_commit:
            raise ValueError('Development candidate must identify its exact workflow source')
    else:
        historical = source['source_commit'] == workflow_commit
        resolved = (stable_source(repository, workflow_commit, historical_bootstrap=True) if historical
                    else stable_source(repository, workflow_commit))
        if resolved != source['source_commit']:
            raise ValueError('Stable candidate source differs from the verified promotion source')


def validate_source(source, project, *, control_policy=None, wait_timeout=0, unresolved_preparation=False):
    repository, workflow_commit = source_identity(source, project)
    validate_control_policy(source, control_policy, wait_timeout)
    if control_policy is not None:
        started = time.monotonic()
        run = root_control_run(source, root_run_record(source, wait_timeout or 30), wait_timeout, started, control_policy)
    else:
        run = github_json(repository, run_endpoint(source))
    if ('run_attempt' in source and (run.get('id') != source['run_id'] or run.get('run_attempt') != source['run_attempt'])):
        raise ValueError('Candidate run attempt differs from the selected successful build')
    if (run['status'] != 'completed' or run['conclusion'] != 'success'
            or run['event'] not in {'push', 'workflow_dispatch'}
            or run['head_repository']['full_name'] != repository
            or run['head_sha'] != workflow_commit or run['head_branch'] != source['branch']
            or run['path'] != source['workflow']):
        raise ValueError('Candidate is not a successful trusted source build')
    if unresolved_preparation:
        if (control_policy is not None or (source['workflow'] != '.github/workflows/prepare-release.yml'
                    and (repository, source['workflow']) !=
                    (ROOT_RELAY_REPOSITORY, '.github/workflows/assemble-candidate.yml'))
                or (source['workflow'] == '.github/workflows/assemble-candidate.yml' and source['branch'] != 'main')
                or run['event'] != 'workflow_dispatch' or source['source_commit'] != workflow_commit):
            raise ValueError('Unresolved preparation must be an exact native or main assembly workflow dispatch')
        validate_candidate_artifact(repository, source, run, workflow_commit, False, None)
        return
    historical = (not explicit_source(source) and control_policy is None and repository not in {'carmanspb/k2-unlocked-package-feed', ROOT_RELAY_REPOSITORY}
                  and source['branch'] == 'main' and source['source_commit'] == workflow_commit)
    if control_policy is None and not historical:
        validate_release_source(source, workflow_commit)
    if not explicit_source(source) and not source_contains(repository, source['source_commit'], workflow_commit):
        raise ValueError('Effective source is not on the trusted workflow history')
    validate_candidate_artifact(repository, source, run, workflow_commit, historical, control_policy)


def validate_candidate_artifact(repository, source, run, workflow_commit, historical, control_policy):
    try:
        artifact = artifact_record(repository, source['artifact_id'])
    except CandidateUnavailable:
        if historical:
            validate_release_source(source, workflow_commit)
        raise
    if (artifact['workflow_run']['id'] != source['run_id']
            or artifact['workflow_run']['head_sha'] != workflow_commit
            or artifact['digest'] != f"sha256:{source['sha256']}"):
        raise ValueError('Candidate artifact does not match the selected build')
    if control_policy is not None and (
            artifact.get('id') != source['artifact_id'] or artifact.get('name') != ROOT_CONTROL_POLICIES[control_policy][1]):
        raise ValueError('Root relay must select the exact signed-feed relay artifact')
    if artifact['expired']:
        if historical:
            validate_release_source(source, workflow_commit)
        raise CandidateUnavailable('Candidate artifact has expired')
    if 'run_attempt' in source:
        from candidate_artifacts import validate_artifact_attempt
        validate_artifact_attempt(repository, run, artifact, request=github_json)
    if historical:
        validate_release_source(source, workflow_commit)


def download_candidate(source, project, destination, *, control_policy=None, wait_timeout=0):
    validate_source(source, project, control_policy=control_policy, wait_timeout=wait_timeout)
    return download_verified_bytes(source, destination)


def download_verified_bytes(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as work:
        downloaded = Path(work) / 'artifact.zip'
        with downloaded.open('xb') as output:
            subprocess.run(['gh', 'api', '-H', 'Accept: application/vnd.github+json',
                            f"repos/{source['repository']}/actions/artifacts/{source['artifact_id']}/zip"],
                           stdout=output, check=True)
        if digest(downloaded) != source['sha256']:
            raise ValueError('Downloaded candidate artifact checksum mismatch')
        os.link(downloaded, destination)
    return destination


def download_prepared_candidate(source, project, destination, channel):
    if channel not in {'alpha', 'beta', 'stable'}:
        raise ValueError('Expected an explicit selected release channel')
    if source['branch'] != ('main' if channel == 'stable' else 'develop'):
        raise ValueError('Preparation workflow branch differs from the selected channel')
    validate_source(source, project, unresolved_preparation=True)
    archive = download_verified_bytes(source, destination)
    with zipfile.ZipFile(archive) as bundle:
        files = members(bundle)
        if SOURCE_RECEIPT in files:
            record = read_json(bundle, files, SOURCE_RECEIPT)
            selected = dict(source)
            selected.update({key: record[key] for key in (*SOURCE_FIELDS, 'source_commit')})
            if record != release_receipt(selected) or selected['channel'] != channel:
                raise ValueError('Prepared artifact source differs from dispatch or selected channel')
            if 'services' not in project and source['repository'] != 'carmanspb/k2-unlocked-platform':
                record_tooling(selected, read_json(bundle, files, TOOLING_RECEIPT))
            verify_explicit_source(selected)
            return selected, archive
        if source['branch'] == 'develop':
            validate_source(source, project)
            return source, archive
        old = dict(source, source_commit=stable_source(source['repository'], source['workflow_commit'], historical_bootstrap=True))
        validate_source(old, project)
        return old, archive


def members(archive):
    result = {}
    for info in archive.infolist():
        name = PurePosixPath(info.filename)
        mode = info.external_attr >> 16
        if (name.is_absolute() or '..' in name.parts or '\\' in info.filename
                or stat.S_ISLNK(mode) or info.file_size > MAX_FILE_SIZE):
            raise ValueError('Unsafe candidate artifact member')
        if info.is_dir():
            continue
        normalized = str(name)
        if normalized in result:
            raise ValueError('Duplicate candidate artifact member')
        result[normalized] = info
    return result


def read_json(archive, files, name):
    info = files.get(name)
    if info is None or info.file_size > 4 * 1024 * 1024:
        raise ValueError(f'Missing or oversized candidate manifest: {name}')
    return json.loads(archive.read(info))


def source_contains(repository, base, head):
    return base == head or github_json(repository, f'compare/{base}...{head}')['status'] in {'ahead', 'identical'}


def release_source_contains(repository, base, head):
    if source_contains(repository, base, head):
        return True
    try:
        promoted = stable_source(repository, base)
    except ValueError:
        return False
    return source_contains(repository, promoted, head)


def metadata_matches_source(repository, commit, source):
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        return False
    if commit == source:
        return True
    comparison = github_json(repository, f'compare/{commit}...{source}')
    return (comparison['status'] in {'ahead', 'identical'}
            and all(file['filename'] == 'release-metadata.json' for file in comparison['files']))


def verify_model_source(source, project, original, tag):
    """Only a stable model with unchanged scoped inputs may retain an older release commit."""
    paths = project.get('payload_paths')
    if (source.get('source_branch', source.get('branch')) != 'main' or not paths
            or source['repository'] != project['repository'] or not SHA.fullmatch(original)
            or '-' in version_from_tag(tag, project, allow_legacy=False)):
        raise ValueError('Candidate manifests differ from the selected source')
    comparison = github_json(source['repository'], f"compare/{original}...{source['source_commit']}")
    files = comparison['files']
    # GitHub caps the comparison at 300 files. Never trust a possibly truncated list.
    if comparison['status'] != 'ahead' or len(files) >= 300:
        raise ValueError('Cannot verify complete model source history')
    for change in files:
        names = {change['filename']}
        if change.get('status') == 'renamed':
            names.add(change['previous_filename'])
        for name in names:
            if not name.endswith('/README.md') and any(name == path or name.startswith(path + '/') for path in paths):
                raise ValueError('Model payload inputs changed since the draft')


def validate_manifest(source, project, manifest, metadata):
    original = manifest['source_commit']
    if original != source['source_commit']:
        if (manifest.get('repository') != source['repository']
                or not DIGEST.fullmatch(manifest.get('input_sha256', ''))
                or (manifest.get('release_required') is not True and not source.get('fallback_release_tag'))):
            raise ValueError('Candidate manifests differ from the selected source')
        verify_model_source(source, project, original, manifest['release_tag'])
    if (manifest['schema_version'] != 1 or metadata['schema_version'] != 1
            or not metadata_matches_source(source['repository'], metadata['commit'], original)
            or metadata['repository'] != source['repository']
            or manifest['release_tag'] != metadata['release_tag']):
        raise ValueError('Candidate manifests differ from the selected source')
    packages = manifest['services' if 'services' in project else 'packages']
    expected = set(project['services'] if 'services' in project else [project['package']])
    if set(packages) != expected:
        raise ValueError('Candidate package inventory differs from project configuration')
    for name, entry in packages.items():
        if 'services' not in project and (
                entry['source_commit'] != original
                or entry['architecture'] != project['architecture']
                or entry['release_tag'] != manifest['release_tag']
                or package_version(entry['version']) != version_from_tag(manifest['release_tag'], project)):
            raise ValueError(f'Candidate package identity differs for {name}')
        ancestry = release_source_contains if 'services' in project else source_contains
        if (not SHA.fullmatch(entry['source_commit']) or not DIGEST.fullmatch(entry['sha256'])
                or not ancestry(source['repository'], entry['source_commit'], original)):
            raise ValueError(f'Candidate payload source differs for {name}')
        entry.update(repository=source['repository'],
                     architecture=project.get('service_architectures', {}).get(name, project.get('architecture', 'armv7')),
                     license=project.get('license', 'GPL-3.0-only'), candidate_source=dict(source))
    return packages


def unpack_component(artifact, source, project, destination):
    """Materialize only declared payloads after validating manifests and checksums."""
    if digest(artifact) != source['sha256']:
        raise ValueError('Candidate archive checksum mismatch')
    if destination.exists():
        raise ValueError('Use a new candidate payload directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as work, zipfile.ZipFile(artifact) as archive:
        files = members(archive)
        check_archive_source(source, archive, files)
        manifest_name = 'services-manifest.json' if 'services' in project else 'component-manifest.json'
        manifest = read_json(archive, files, manifest_name)
        if ('services' in project and explicit_source(source)
                and manifest.get('selected_source_commit') != source['selected_source_commit']):
            raise ValueError('Services manifest differs from the actual selected checkout')
        metadata = read_json(archive, files, 'release-metadata.json')
        requires = metadata.get('requires')
        if not isinstance(requires, list) or any(not isinstance(item, dict) for item in requires):
            raise ValueError('Candidate dependency metadata is missing or invalid')
        packages = validate_manifest(source, project, manifest, metadata)
        staging = Path(work) / 'payloads'
        staging.mkdir()
        for entry in packages.values():
            asset = entry['asset']
            if not isinstance(asset, str) or Path(asset).name != asset or asset not in files:
                raise ValueError('Missing or unsafe candidate payload asset')
            target = staging / asset
            with archive.open(files[asset]) as incoming, target.open('xb') as output:
                shutil.copyfileobj(incoming, output)
            if digest(target) != entry['sha256']:
                raise ValueError('Candidate payload checksum mismatch')
        for name in (manifest_name, 'release-metadata.json'):
            with (staging / name).open('xb') as output:
                output.write(archive.read(files[name]))
        staging.rename(destination)
    return packages, requires


def load_component(source, project, destination):
    with tempfile.TemporaryDirectory() as work:
        artifact = download_candidate(source, project, Path(work) / 'candidate.zip')
        return unpack_component(artifact, source, project, destination)
