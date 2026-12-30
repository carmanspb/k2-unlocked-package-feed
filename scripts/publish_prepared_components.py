# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 219259732+carmanspb@users.noreply.github.com
# Source: https://github.com/carmanspb/k2-unlocked-platform
# Adapted for shared prepared release publication, 2026-12-07.
"""Publish exact prepared component and Services assets after firmware validation."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
import zipfile
from urllib.parse import urlencode

import assembly_gate as gate
import candidate_sources as candidates
from release_tags import version_from_tag
from release_assets import redundant_web_asset

ROOT = Path(__file__).resolve().parents[1]
VERSION = r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)'


def configured_projects():
    return tomllib.loads((ROOT / 'config/projects.toml').read_text())['projects']


def projects(selected):
    configured = configured_projects()
    if (not isinstance(selected, list) or not selected or any(not isinstance(name, str) for name in selected)
            or len(selected) != len(set(selected)) or set(selected) - configured.keys()):
        raise ValueError('Select a nonempty unique list of configured component project names')
    return {name: configured[name] for name in selected}


def channel_tag(tag, channel, namespace='', project='v'):
    if namespace and not tag.endswith(namespace):
        raise ValueError('Prepared service tag differs from its namespace')
    version = version_from_tag(tag.removesuffix(namespace) if namespace else tag, project, allow_legacy=False)
    suffix = '' if channel == 'stable' else rf'-{channel}\.[1-9][0-9]*'
    if not re.fullmatch(rf'{VERSION}{suffix}', version):
        raise ValueError('Prepared version differs from the assembled release channel')


def service_tags(source, manifest, build, plan, metadata):
    if type(build.get('release_required')) is not bool:
        raise ValueError('Services preparation must record release_required explicitly')
    fields = ('repository', 'source_commit', 'workflow_commit', 'run_id', 'branch', 'workflow')
    expected = dict(source, workflow_commit=source.get('workflow_commit', source['source_commit']))
    if any(build.get(key) != expected[key] for key in fields):
        raise ValueError('Services build identity differs from the selected workflow')
    services = manifest['services']
    if candidates.explicit_source(source) and manifest.get('selected_source_commit') != source['selected_source_commit']:
        raise ValueError('Services manifest differs from the actual selected checkout')
    if (not isinstance(plan, list) or len(plan) != len(services)
            or {row['service'] for row in plan} != set(services)):
        raise ValueError('Services version plan differs from the complete payload inventory')
    if metadata['service_versions'] != {name: entry['version'] for name, entry in services.items()}:
        raise ValueError('Services dependency metadata differs from the payload versions')
    tags = {}
    for row in plan:
        entry = services[row['service']]
        if type(row['changed']) is not bool or row['version'] != entry['version']:
            raise ValueError('Services version plan differs from the prepared payload')
        if (row['changed'] and build['release_required'] and candidates.explicit_source(source)
                and entry.get('selected_source_commit') != source['selected_source_commit']):
            raise ValueError('Fresh service payload differs from the selected checkout')
        if row['changed'] and build['release_required'] and source.get('source_branch', source['branch']) == 'main':
            if row['source_commit'] != source['source_commit'] or entry['source_commit'] != source['source_commit']:
                raise ValueError('Changed service tags must identify the canonical payload source')
            if row['tag'] != f"v{row['version']}-{row['service']}":
                raise ValueError('Independent service tag differs from the prepared version')
            tags[row['tag']] = row['source_commit']
    return build['release_required'], tags


def inventory(bundle, files, source, project, manifest, metadata):
    services = 'services' in project
    packages = candidates.validate_manifest(source, project, manifest, metadata)
    checksums = {entry['asset']: entry['sha256'] for entry in packages.values()}
    required = {'release-metadata.json', 'release-notes.md'}
    candidates.check_archive_source(source, bundle, files)
    if candidates.explicit_source(source):
        required.add(candidates.SOURCE_RECEIPT)
        if 'tooling_commit' in source:
            required.add(candidates.TOOLING_RECEIPT)
    if services:
        build = candidates.read_json(bundle, files, 'candidate-build.json')
        plan = candidates.read_json(bundle, files, 'service-version-plan.json')
        release_required, tags = service_tags(source, manifest, build, plan, metadata)
        aggregate = 'k2-platform-services-linux-armv7.tar.gz'
        checksum_file = aggregate + '.sha256'
        if files[checksum_file].file_size > 1024:
            raise ValueError('Oversized aggregate Services checksum record')
        checksum = bundle.read(files[checksum_file]).decode().strip().split()
        if len(checksum) != 2 or checksum[1] != aggregate or not candidates.DIGEST.fullmatch(checksum[0]):
            raise ValueError('Invalid aggregate Services checksum record')
        checksums[aggregate] = checksum[0]
        required |= {'services-manifest.json', 'candidate-build.json', 'service-version-plan.json', checksum_file}
    else:
        if type(manifest.get('release_required')) is not bool:
            raise ValueError('Component preparation must record release_required explicitly')
        release_required, tags = manifest['release_required'], {}
        checksums.update({name: checksum for name, checksum in manifest.get('additional_assets', {}).items()
                          if name in files or not redundant_web_asset(source['repository'], name)})
        required.add('component-manifest.json')
    if required & checksums.keys() or set(files) != required | checksums.keys():
        raise ValueError('Unexpected or incomplete prepared release asset set')
    return packages, checksums, release_required, tags


def extract_assets(bundle, files, checksums, destination):
    destination.mkdir()
    for name, info in files.items():
        if Path(name).name != name:
            raise ValueError('Prepared release assets must use flat filenames')
        with bundle.open(info) as incoming, (destination / name).open('xb') as output:
            shutil.copyfileobj(incoming, output)
    actual = {path.name: candidates.digest(path) for path in destination.iterdir()}
    if any(not isinstance(value, str) or not candidates.DIGEST.fullmatch(value)
           or actual[name] != value for name, value in checksums.items()):
        raise ValueError('Prepared release payload checksum mismatch')
    notes = destination / 'release-notes.md'
    if notes.stat().st_size > 4 * 1024 * 1024:
        raise ValueError('Missing or oversized prepared release notes')
    return actual


def prepare_project(name, project, selection, feed, work):
    source = selection['components'][name]
    if 'release_tag' in source:
        return None
    expected_branch = 'main' if selection['channel'] == 'stable' else 'develop'
    if source.get('source_branch', source['branch']) != expected_branch or source['workflow'] != gate.PREPARE:
        raise ValueError('Component source differs from the release channel preparation workflow')
    folder = work / name
    folder.mkdir()
    archive = candidates.download_candidate(source, project, folder / 'candidate.zip')
    artifact = candidates.github_json(source['repository'], f"actions/artifacts/{source['artifact_id']}")
    artifact_name = 'service-release-assets' if 'services' in project else 'component-candidate'
    if artifact['name'] != artifact_name:
        raise ValueError('Incorrect prepared component artifact name')
    with zipfile.ZipFile(archive) as bundle:
        files = candidates.members(bundle)
        manifest_name = 'services-manifest.json' if 'services' in project else 'component-manifest.json'
        manifest = candidates.read_json(bundle, files, manifest_name)
        metadata = candidates.read_json(bundle, files, 'release-metadata.json')
        packages, checksums, required, tags = inventory(bundle, files, source, project, manifest, metadata)
        gate.verify_package_sources(selection, feed, name, packages)
        if required:
            channel_tag(manifest['release_tag'], selection['channel'], project=project)
            for tag in tags:
                service = next(row for row in project['services'] if tag.endswith('-' + row))
                channel_tag(tag, selection['channel'], '-' + service)
            tags[manifest['release_tag']] = manifest['source_commit']
        actual = extract_assets(bundle, files, checksums, folder / 'assets')
    return {'repository': source['repository'], 'source': source, 'tag': manifest['release_tag'],
            'release_required': required, 'tags': tags, 'checksums': actual,
            'assets': str(folder / 'assets'), 'channel': selection['channel']}


def verify(run_id, selected, destination, promotion_sha=None, artifact_id=None, run_attempt=None):
    chosen = projects(selected)
    selection, _, feed = gate.verify_assembly(run_id, destination / 'assembly', promotion_sha, artifact_id, run_attempt)
    releases = [prepare_project(name, project, selection, feed, destination)
                for name, project in chosen.items()]
    receipt = {'schema_version': 1, 'assembly_run_id': run_id,
               'releases': [record for record in releases if record is not None]}
    (destination / 'verified.json').write_text(json.dumps(receipt, indent=2) + '\n')
    return receipt


def existing_release(repository, tag):
    pages = json.loads(subprocess.check_output(['gh', 'api', '--paginate', '--slurp',
                                              f'repos/{repository}/releases?per_page=100']))
    matches = [release for page in pages for release in page if release['tag_name'] == tag]
    if len(matches) > 1:
        raise ValueError('Multiple releases use the selected component version')
    return matches[0] if matches else None


def existing_tag(repository, tag):
    refs = candidates.github_json(repository, 'git/matching-refs/tags/' + tag)
    matches = [ref for ref in refs if ref['ref'] == 'refs/tags/' + tag]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError('Multiple refs use the selected tag')
    obj = matches[0]['object']
    for _ in range(10):
        if obj['type'] == 'commit':
            return obj['sha']
        if obj['type'] != 'tag':
            break
        obj = candidates.github_json(repository, 'git/tags/' + obj['sha'])['object']
    raise ValueError('Invalid or excessively nested release tag')


def release_notes(record):
    notes = Path(record['assets']) / 'release-notes.md'
    return notes.read_text()


def internal_only(repository, name):
    return name in {'release-notes.md', candidates.SOURCE_RECEIPT, candidates.TOOLING_RECEIPT} or redundant_web_asset(repository, name)


def public_checksums(repository, checksums):
    return {name: checksum for name, checksum in checksums.items() if not internal_only(repository, name)}


def withdrawn(release):
    # A release converted back to a draft retains its original publication time.
    return release is not None and release['draft'] and bool(release.get('published_at'))


def public_testing_firmware(record):
    if record['repository'] != gate.DISTRIBUTION or record['channel'] == 'stable':
        return False
    if record['channel'] not in {'alpha', 'beta'} or record.get('release_required') is not True:
        raise ValueError('Expected an approved full testing firmware release')
    channel_tag(record['tag'], record['channel'])
    firmware = f"k2-unlocked-{record['tag']}.zip"
    required = {firmware, firmware + '.sha256', 'updater.cpio.gz', 'assembly-inputs.json',
                'release-identity.json', 'apk-feed-manifest.json'}
    if not required <= set(record['checksums']):
        raise ValueError('Public testing firmware requires the complete approved firmware and updater assets')
    return True


def preflight(record, release_id=None):
    testing_firmware = public_testing_firmware(record)
    assets = Path(record['assets'])
    actual = {path.name: candidates.digest(path) for path in assets.iterdir()}
    if actual != record['checksums']:
        raise ValueError('Verified prepared assets changed before publication')
    missing = []
    for tag, source in record['tags'].items():
        previous = existing_tag(record['repository'], tag)
        if previous is None:
            missing.append(tag)
        elif previous != source:
            raise ValueError('Existing tag identifies another canonical source')
    release = (existing_release(record['repository'], record['tag']) if release_id is None
               else candidates.github_json(record['repository'], f'releases/{release_id}'))
    if release is not None:
        repository = record['repository']
        prerelease = record['channel'] != 'stable'
        remote = {asset['name']: asset.get('digest') for asset in release['assets']
                  if not internal_only(repository, asset['name'])}
        expected = {name: 'sha256:' + checksum for name, checksum in public_checksums(repository, actual).items()}
        if (release['prerelease'] != prerelease
                or (prerelease and not release['draft'] and not testing_firmware)
                or (release['draft'] and release['target_commitish'] != record['tags'][record['tag']])):
            raise ValueError('Existing release differs from the approved prepared candidate')
        if any(expected.get(name) != checksum for name, checksum in remote.items()):
            raise ValueError('Existing release assets differ from the approved prepared bytes')
        if withdrawn(release):
            if repository in {gate.DISTRIBUTION, gate.FEED}:
                raise ValueError(f"Refusing to reopen withdrawn release {repository}@{record['tag']}")
            if missing:
                raise ValueError(f"Withdrawn component {repository} is missing approved tags {missing}")
        if (not release['draft'] or withdrawn(release)) and remote != expected:
            raise ValueError('Published release lacks approved prepared assets')
    return release


def ensure_tags(record):
    for tag, source in record['tags'].items():
        if existing_tag(record['repository'], tag) is None:
            subprocess.run(['gh', 'api', '--method', 'POST', f"repos/{record['repository']}/git/refs",
                            '-f', 'ref=refs/tags/' + tag, '-f', 'sha=' + source, '--silent'], check=True)


def upload_release_assets(record, release):
    if withdrawn(release):
        return release
    repository, tag = record['repository'], record['tag']
    if release is None:
        payload = {'tag_name': tag, 'name': tag, 'target_commitish': record['tags'][tag],
                   'body': release_notes(record), 'draft': True, 'prerelease': record['channel'] != 'stable'}
        release = json.loads(subprocess.check_output(
            ['gh', 'api', '--method', 'POST', f'repos/{repository}/releases', '--input', '-'],
            input=json.dumps(payload), text=True))
    release_id = release['id']
    remote = {asset['name'] for asset in release['assets']}
    missing = sorted(public_checksums(repository, record['checksums']).keys() - remote)
    for name in missing:
        upload = f'https://uploads.github.com/repos/{repository}/releases/{release_id}/assets'
        subprocess.run(['gh', 'api', '--method', 'POST', f'{upload}?{urlencode({"name": name})}',
                        '-H', 'Content-Type: application/octet-stream', '--input',
                        str(Path(record['assets']) / name)], check=True)
    checked = preflight(record, release_id)
    expected = {name: 'sha256:' + checksum for name, checksum in public_checksums(repository, record['checksums']).items()}
    if {asset['name']: asset['digest'] for asset in checked['assets'] if not internal_only(repository, asset['name'])} != expected:
        raise ValueError('Uploaded release does not contain the exact prepared asset set')
    if checked['draft'] and not withdrawn(checked):
        for asset in checked['assets']:
            if internal_only(repository, asset['name']):
                subprocess.run(['gh', 'api', '--method', 'DELETE',
                                f"repos/{repository}/releases/assets/{asset['id']}"], check=True)
    return checked


def publish_one(record, release):
    if withdrawn(release):
        print(f"Preserved withdrawn component {record['repository']}@{record['tag']}")
        return
    ensure_tags(record)
    checked = upload_release_assets(record, release)
    repository, release_id = record['repository'], checked['id']
    testing_firmware = public_testing_firmware(record)
    # Owners publish stable distribution firmware manually after reviewing its notes.
    stable_component_or_feed = record['channel'] == 'stable' and repository != gate.DISTRIBUTION
    if (stable_component_or_feed or testing_firmware) and checked['draft'] and not withdrawn(checked):
        publication = {'draft': False}
        if testing_firmware:
            publication['prerelease'] = True
        subprocess.run(['gh', 'api', '--method', 'PATCH', f'repos/{repository}/releases/{release_id}', '--input', '-'],
                       input=json.dumps(publication), text=True, check=True)
        if testing_firmware:
            published = preflight(record, release_id)
            if published['draft'] or not published['prerelease']:
                raise ValueError('Testing firmware was not published as a prerelease')


def preserve_component_draft(repository, package, channel, tag, source_commit, artifact_digest, assets):
    """Persist the verified same-run candidate without creating any Git tags."""
    matches = [project for name, project in configured_projects().items()
               if project['repository'] == repository and project.get('package', name) == package]
    if len(matches) != 1:
        raise ValueError('Draft preparation must identify one configured repository and package')
    project, = matches
    if channel not in {'alpha', 'beta', 'stable'} or not candidates.SHA.fullmatch(source_commit):
        raise ValueError('Invalid draft source or channel')
    if not candidates.DIGEST.fullmatch(artifact_digest):
        raise ValueError('Invalid artifact digest')
    channel_tag(tag, channel, project=project)
    services = 'services' in project
    manifest_name = 'services-manifest.json' if services else 'component-manifest.json'
    manifest = json.loads((assets / manifest_name).read_text())
    metadata = json.loads((assets / 'release-metadata.json').read_text())
    source = {'repository': repository, 'source_commit': source_commit, 'sha256': artifact_digest}
    if manifest['release_tag'] != tag:
        raise ValueError('Expected newly prepared assets with the selected tag')
    packages = candidates.validate_manifest(source, project, manifest, metadata)
    payloads = {entry['asset']: entry['sha256'] for entry in packages.values()}
    required = {manifest_name, 'release-metadata.json', 'release-notes.md'}
    receipt_file = assets / candidates.SOURCE_RECEIPT
    if receipt_file.is_file():
        source.update(workflow_commit=os.environ['GITHUB_SHA'], run_id=int(os.environ['GITHUB_RUN_ID']),
                      branch=os.environ['GITHUB_REF_NAME'], workflow=gate.PREPARE)
        saved = json.loads(receipt_file.read_text())
        source.update({key: saved[key] for key in candidates.SOURCE_FIELDS})
        if saved != candidates.release_receipt(source) or saved['channel'] != channel:
            raise ValueError('Draft source receipt differs from the exact candidate')
        if not services:
            candidates.record_tooling(source, json.loads((assets / candidates.TOOLING_RECEIPT).read_text()))
            required.add(candidates.TOOLING_RECEIPT)
        candidates.verify_explicit_source(source)
        required.add(candidates.SOURCE_RECEIPT)
    if services:
        build = json.loads((assets / 'candidate-build.json').read_text())
        plan = json.loads((assets / 'service-version-plan.json').read_text())
        source.update(workflow_commit=os.environ['GITHUB_SHA'], run_id=int(os.environ['GITHUB_RUN_ID']),
                      branch=os.environ['GITHUB_REF_NAME'], workflow=gate.PREPARE)
        changed, _ = service_tags(source, manifest, build, plan, metadata)
        if not changed:
            raise ValueError('Expected newly prepared Services release')
        aggregate = 'k2-platform-services-linux-armv7.tar.gz'
        checksum_file = aggregate + '.sha256'
        checksum = (assets / checksum_file).read_text().split()
        if len(checksum) != 2 or checksum[1] != aggregate or not candidates.DIGEST.fullmatch(checksum[0]):
            raise ValueError('Invalid aggregate Services checksum record')
        payloads[aggregate] = checksum[0]
        required |= {'candidate-build.json', 'service-version-plan.json', checksum_file}
    else:
        if manifest.get('release_required') is not True:
            raise ValueError('Expected a newly prepared component release')
        extras = manifest.get('additional_assets', {})
        if not isinstance(extras, dict) or payloads.keys() & extras.keys():
            raise ValueError('Invalid additional asset inventory')
        payloads.update({name: checksum for name, checksum in extras.items()
                         if (assets / name).is_file() or not redundant_web_asset(repository, name)})
    actual = {path.name: candidates.digest(path) for path in assets.iterdir() if path.is_file()}
    if set(actual) != required | payloads.keys() or required & payloads.keys():
        raise ValueError('Unexpected or incomplete prepared component asset set')
    if any(actual[name] != checksum for name, checksum in payloads.items()):
        raise ValueError('Prepared component checksum mismatch')
    record = {'repository': repository, 'tag': tag, 'source': source, 'tags': {tag: source_commit},
              'assets': str(assets), 'checksums': actual, 'channel': channel}
    release = preflight(record)
    if release is not None and not release['draft']:
        raise ValueError('Refusing to replace a published release')
    return upload_release_assets(record, release)


def publish(receipt):
    if receipt.get('schema_version') != 1:
        raise ValueError('Unsupported verified publication receipt')
    required = [record for record in receipt['releases'] if record['release_required']]
    ready = [(record, preflight(record)) for record in required]
    for record, release in ready:
        publish_one(record, release)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('verify', 'publish', 'repositories', 'draft'))
    parser.add_argument('--assembly-run-id')
    parser.add_argument('--promotion-sha', default='')
    parser.add_argument('--assembly-artifact-id', default='')
    parser.add_argument('--assembly-run-attempt', default='')
    parser.add_argument('--projects-json', default='[]')
    parser.add_argument('--work', type=Path, default=Path('work/publication'))
    args = parser.parse_args()
    if args.mode == 'repositories':
        chosen = projects(json.loads(args.projects_json))
        names = sorted({project['repository'].split('/')[1] for project in chosen.values()})
        if any(project['repository'].split('/')[0] != 'carmanspb' for project in chosen.values()):
            raise ValueError('Publication repositories must belong to the release owner')
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write('write=' + ','.join(names) + '\n')
            output.write('read=' + ','.join(sorted(set(names) | {'k2-unlocked', 'k2-unlocked-package-feed'})) + '\n')
    elif args.mode == 'draft':
        release = preserve_component_draft(
            os.environ['GITHUB_REPOSITORY'], os.environ['PACKAGE'], os.environ['CHANNEL'],
            os.environ['RELEASE_TAG'], os.environ['SOURCE_SHA'], os.environ['ARTIFACT_DIGEST'], args.work)
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            summary.write(f"Draft release: [{release['tag_name']}]({release['html_url']})\n")
    elif args.mode == 'verify':
        verify(args.assembly_run_id, json.loads(args.projects_json), args.work.resolve(),
               args.promotion_sha or None, args.assembly_artifact_id or None, args.assembly_run_attempt or None)
    else:
        publish(json.loads((args.work / 'verified.json').read_text()))


if __name__ == '__main__':
    main()
