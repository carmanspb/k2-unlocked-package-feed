"""Recover exact approved component payloads after trusted CI artifacts expire."""

import copy
import json
from pathlib import Path
import re
import tempfile
import tomllib
import zipfile

from release_tags import package_version, version_from_tag

from build_feed import valid_feed_schema, apk_version, digest, download, release_commit, releases
from candidate_sources import (CandidateUnavailable, download_candidate, members,
                               release_source_contains, unpack_component, verify_model_source)
from plan_dependencies import validate as validate_sources

SHA = re.compile(r'[0-9a-f]{40}')
HASH = re.compile(r'[0-9a-f]{64}')
TAG = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,199}')
DESCRIPTOR_FIELDS = ('repository', 'branch', 'workflow', 'run_id', 'artifact_id', 'source_commit', 'sha256')


def configured_projects():
    path = Path(__file__).resolve().parents[1] / 'config/projects.toml'
    return tomllib.loads(path.read_text())['projects']


def package_names(project):
    return set(project['services'] if 'services' in project else [project['package']])


def descriptor_identity(source):
    result = {key: source[key] for key in DESCRIPTOR_FIELDS}
    result['workflow_commit'] = source.get('workflow_commit', source['source_commit'])
    for field in ('run_attempt', 'source_branch', 'selected_source_commit', 'workflow_ref', 'channel', 'tooling_commit', 'tooling_run_attempt'):
        if field in source:
            result[field] = source[field]
    return result


def requirements_for(sources, project):
    name = project['repository'].split('/')[-1]
    consumers = {name} | {name + '/' + package for package in package_names(project)}
    requires = sources.get('requires')
    if not isinstance(requires, list) or any(not isinstance(item, dict) for item in requires):
        raise ValueError('Prior signed Feed lacks valid dependency requirements')
    return [copy.deepcopy(item) for item in requires if item.get('consumer') in consumers]


def validate_previous(previous, projects):
    if (not valid_feed_schema(previous) or previous.get('signed') is not True
            or previous.get('test_only') or previous.get('architecture') != 'armv7'):
        raise ValueError('Component recovery requires a production signed Feed manifest')
    sources = previous.get('candidate_sources')
    if not isinstance(sources, dict):
        raise ValueError('Prior signed Feed lacks its attested source map')
    requires = sources.get('requires')
    if (not isinstance(requires, list) or any(not isinstance(item, dict)
            or not isinstance(item.get('consumer'), str) or not isinstance(item.get('provider'), str)
            or type(item.get('pull_request')) is not int or item['pull_request'] < 1 for item in requires)):
        raise ValueError('Prior signed Feed dependency declarations are invalid')
    packages = validate_sources(sources, projects, historical=True)
    if (set(previous['packages']) != set(packages)
            or previous['platform_version'] != sources['platform']['version']
            or previous['platform_rootfs_sha256'] != sources['platform']['sha256']):
        raise ValueError('Prior signed Feed differs from its complete source inventory')
    for name, source in packages.items():
        package = previous['packages'][name]
        inputs = package['inputs']
        if (inputs['source_sha256'] != source['sha256'] or inputs['source_repository'] != source['repository']
                or inputs['version'] != apk_version(source['version'])
                or inputs['architecture'] != source['architecture'] or inputs['license'] != source['license']
                or not HASH.fullmatch(package['sha256'])
                or not re.fullmatch(re.escape(inputs['version']) + r'-r[0-9]+', package['version'])):
            raise ValueError(f'Prior signed APK inputs differ from source inventory: {name}')
    return sources


def attested_component(source, project, previous, projects):
    sources = validate_previous(previous, projects)
    repository = project['repository']
    name = repository.split('/')[-1]
    if 'model' in project:
        name += '-' + project['model']
    tag = source.get('fallback_release_tag', '')
    if (not isinstance(tag, str) or not TAG.fullmatch(tag)
            or previous['component_releases'].get(name) != tag):
        raise ValueError('Fallback must select the exact attested component collection release')
    packages = {name: copy.deepcopy(sources['packages'][name]) for name in package_names(project)}
    for name, entry in packages.items():
        if descriptor_identity(entry['candidate_source']) != descriptor_identity(source):
            raise ValueError(f'Fallback source differs from signed Feed attestation: {name}')
        expected_architecture = project.get('service_architectures', {}).get(name, project.get('architecture', 'armv7'))
        if entry['architecture'] != expected_architecture or entry['license'] != project.get('license', 'GPL-3.0-only'):
            raise ValueError(f'Attested package configuration differs: {name}')
        if 'services' not in project and entry['source_commit'] != source['source_commit']:
            verify_model_source(source, project, entry['source_commit'], tag)
    for entry in packages.values():
        entry['candidate_source'] = copy.deepcopy(source)
    return packages, requirements_for(sources, project), tag


def exact_release(repository, tag):
    selected = [release for release in releases(repository) if release['tag_name'] == tag]
    if len(selected) != 1:
        raise ValueError('Expected one exact durable component release, including drafts')
    release = selected[0]
    commit = release['target_commitish'] if release['draft'] else release_commit(repository, tag)
    if not isinstance(commit, str) or not SHA.fullmatch(commit):
        raise ValueError('Durable draft must target an exact immutable component source')
    return release, commit


def manifest_file(repository, release, name, destination):
    if sum(asset['name'] == name for asset in release['assets']) != 1:
        raise ValueError(f'Missing unique durable component asset: {name}')
    path = download(repository, release, name, destination)
    if path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError('Oversized durable component metadata')
    return json.loads(path.read_text())


def original_source(entry):
    source = entry.get('build_source_commit', entry.get('reused_from', {}).get('source_commit', entry['source_commit']))
    if not isinstance(source, str) or not SHA.fullmatch(source):
        raise ValueError('Missing original component build source')
    return source


def equivalent_source(repository, first, second):
    # Legacy promotion commits and their verified identical development parents
    # represent the same source tree. Ordinary ancestor relationships do not.
    return first == second or (release_source_contains(repository, first, second)
                               and release_source_contains(repository, second, first))


def validate_payload(repository, name, actual, expected, project, collection_source):
    if (actual['asset'] != expected['asset'] or actual['sha256'] != expected['sha256']
            or package_version(actual['version']) != package_version(expected['version'])
            or actual['release_tag'] != expected['release_tag']
            or ('services' not in project and package_version(actual['version']) != version_from_tag(actual['release_tag'], project))):
        raise ValueError(f'Durable payload differs from signed Feed byte/version identity: {name}')
    asset = actual['asset']
    if not isinstance(asset, str) or Path(asset).name != asset or '\\' in asset or not HASH.fullmatch(actual['sha256']):
        raise ValueError('Unsafe durable component payload asset')
    if not release_source_contains(repository, original_source(actual), actual['source_commit']):
        raise ValueError(f'Durable original build source is outside its payload history: {name}')
    if not equivalent_source(repository, original_source(actual), original_source(expected)):
        raise ValueError(f'Durable original build source differs from signed Feed: {name}')
    if 'services' in project:
        if actual['source_commit'] != expected['source_commit']:
            raise ValueError(f'Durable service payload source changed: {name}')
    elif actual['source_commit'] != collection_source or actual['architecture'] != expected['architecture']:
        raise ValueError(f'Durable component source or architecture differs: {name}')
    if not release_source_contains(repository, actual['source_commit'], collection_source):
        raise ValueError(f'Durable payload source is outside its collection history: {name}')


def validate_release(manifest, metadata, release, commit, project, expected):
    repository = project['repository']
    if (manifest['schema_version'] != 1 or metadata['schema_version'] != 1
            or manifest['release_tag'] != release['tag_name'] or metadata['release_tag'] != release['tag_name']
            or manifest['source_commit'] != commit or metadata['repository'] != repository
            or not release_source_contains(repository, metadata['commit'], commit)):
        raise ValueError('Durable release manifests differ from their exact release source')
    packages = manifest['services' if 'services' in project else 'packages']
    if set(packages) != set(expected):
        raise ValueError('Durable component package inventory differs from signed Feed')
    actual_requires = metadata.get('requires')
    if (not isinstance(actual_requires, list) or any(not isinstance(item, dict)
            or not isinstance(item.get('consumer'), str) or not isinstance(item.get('provider'), str)
            or type(item.get('pull_request')) is not int or item['pull_request'] < 1 for item in actual_requires)):
        raise ValueError('Durable component requirements are invalid')
    for name, entry in packages.items():
        validate_payload(repository, name, entry, expected[name], project, commit)
    return packages


def restore_release(source, project, previous, destination, projects):
    expected, requires, tag = attested_component(source, project, previous, projects)
    repository = project['repository']
    release, commit = exact_release(repository, tag)
    manifest_name = 'services-manifest.json' if 'services' in project else 'component-manifest.json'
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        work = Path(directory)
        metadata = manifest_file(repository, release, 'release-metadata.json', work / 'metadata')
        manifest = manifest_file(repository, release, manifest_name, work / 'manifest')
        entries = validate_release(manifest, metadata, release, commit, project, expected)
        staging = work / 'payloads'
        staging.mkdir()
        for name, entry in entries.items():
            if sum(asset['name'] == entry['asset'] for asset in release['assets']) != 1:
                raise ValueError('Missing unique durable payload asset')
            download(repository, release, entry['asset'], staging, expected[name]['sha256'])
        collection = source['source_commit'] if 'services' in project else expected[project['package']]['source_commit']
        manifest.update(source_commit=collection, release_required=False,
                        durable_source={'repository': repository, 'release_tag': tag, 'release_id': release['id'],
                                        'source_commit': commit})
        manifest['services' if 'services' in project else 'packages'] = copy.deepcopy(expected)
        metadata.update(source_metadata_commit=metadata['commit'],
                        source_metadata_requires=copy.deepcopy(metadata['requires']),
                        commit=collection, requires=requires)
        (staging / manifest_name).write_text(json.dumps(manifest, indent=2) + '\n')
        (staging / 'release-metadata.json').write_text(json.dumps(metadata, indent=2) + '\n')
        (staging / 'release-notes.md').write_text(release.get('body') or '')
        staging.rename(destination)
    return expected, requires


def materialize_component(source, project, previous_manifest, destination, *, projects=None):
    """Load CI bytes or recover an exact signed-Feed-attested durable baseline.

    The caller verifies the previous signed bundle against its selected checksum
    and trusted signing registry before passing its manifest to this function.
    """
    destination = Path(destination)
    if destination.exists():
        raise ValueError('Use a new materialized component directory')
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            work = Path(directory)
            archive = download_candidate(source, project, work / 'candidate.zip')
            staging = work / 'payloads'
            packages, requires = unpack_component(archive, source, project, staging)
            with zipfile.ZipFile(archive) as bundle:
                files = members(bundle)
                if 'release-notes.md' in files:
                    if files['release-notes.md'].file_size > 4 * 1024 * 1024:
                        raise ValueError('Oversized component release notes')
                    (staging / 'release-notes.md').write_bytes(bundle.read(files['release-notes.md']))
            staging.rename(destination)
        return packages, requires
    except CandidateUnavailable:
        if not source.get('fallback_release_tag'):
            raise
    return restore_release(source, project, previous_manifest, destination, projects or configured_projects())
