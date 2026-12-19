"""Verify a completed signed feed and prepare its exact distribution handoff."""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import tomllib
import zipfile

from build_feed import approved_candidate_dependencies, digest
import package_notes
from candidate_sources import artifact_record, download_candidate, github_json, members, read_json
from candidate_artifacts import EMITTING_JOBS, records, select_artifact

FEED = 'carmanspb/k2-unlocked-package-feed'
DISTRIBUTION = 'carmanspb/k2-unlocked'
SHA = re.compile(r'[0-9a-f]{40}')
HASH = re.compile(r'[0-9a-f]{64}')
TAG = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,199}')
WORKFLOW = '.github/workflows/prepare-release.yml'


def verified_run(run_id, attempt=None):
    if type(run_id) is not int or run_id < 1:
        raise ValueError('Expected the exact completed Feed run ID')
    if attempt is not None and (type(attempt) is not int or attempt < 1):
        raise ValueError('Expected the exact successful Feed run attempt')
    endpoint = f'actions/runs/{run_id}' + (f'/attempts/{attempt}' if attempt is not None else '')
    run = github_json(FEED, endpoint)
    if attempt is not None and run.get('run_attempt') != attempt:
        raise ValueError('Feed run attempt differs from the completed workflow event')
    if (run['id'] != run_id or run['status'] != 'completed' or run['conclusion'] != 'success' or run['event'] != 'workflow_dispatch'
            or run['head_repository']['full_name'] != FEED or run['head_branch'] != 'main'
            or run['path'] != WORKFLOW or not SHA.fullmatch(run['head_sha'])):
        raise ValueError('Handoff requires a successful trusted main Feed preparation run')
    return run


def artifact_source(run, available, name):
    artifact = select_artifact(FEED, run, name, EMITTING_JOBS[name], request=github_json, artifacts=available)
    checksum = artifact.get('digest', '').removeprefix('sha256:')
    if not HASH.fullmatch(checksum):
        raise ValueError('Preparation artifact lacks its immutable API digest')
    return {'repository': FEED, 'branch': 'main', 'workflow': WORKFLOW, 'run_id': run['id'],
            'artifact_id': artifact['id'], 'source_commit': run['head_sha'], 'sha256': checksum,
            'run_attempt': run['run_attempt']}


def read_archive(source, destination):
    return download_candidate(source, {'repository': FEED}, destination)


def request_context(selection, projects):
    context = selection.get('orchestration')
    if context is None:
        return None
    if (not isinstance(context, dict) or type(context.get('request_id')) is not int or context['request_id'] < 1
            or not SHA.fullmatch(context.get('workflow_commit', ''))
            or type(context.get('full_firmware')) is not bool
            or not isinstance(context.get('feed_release_tag'), str) or not TAG.fullmatch(context['feed_release_tag'])
            or type(context.get('release_platform')) is not bool
            or not isinstance(context.get('release_projects'), list)
            or any(not isinstance(project, str) for project in context['release_projects'])
            or len(set(context['release_projects'])) != len(context['release_projects'])
            or not set(context['release_projects']) <= set(projects)):
        raise ValueError('Invalid root release orchestration context')
    return context


def active_request(candidate):
    context = candidate['orchestration']
    ref = f"heads/repo/release-request-{context['request_id']}"
    try:
        record = github_json(DISTRIBUTION, f'git/ref/{ref}')
    except subprocess.CalledProcessError as error:
        if re.search(r'\(HTTP 404\)', error.stderr or ''):
            return False
        raise
    return (record['ref'] == f'refs/{ref}' and record['object']['type'] == 'commit'
            and record['object']['sha'] == context['workflow_commit'])


def read_dispatch_receipt(repository, run_id, artifact, directory, head_sha=None):
    record = artifact_record(repository, artifact['id'])
    if (record['expired'] or record['workflow_run']['id'] != run_id
            or (head_sha is not None and record['workflow_run']['head_sha'] != head_sha)):
        raise ValueError('Dispatch receipt is unavailable or belongs to another workflow run')
    archive = directory / 'receipt.zip'
    with archive.open('xb') as stream:
        subprocess.run(['gh', 'api', f"repos/{repository}/actions/artifacts/{artifact['id']}/zip"], stdout=stream, check=True)
    if record['digest'] != 'sha256:' + digest(archive):
        raise ValueError('Dispatch receipt archive checksum differs')
    with zipfile.ZipFile(archive) as stream:
        return read_json(stream, members(stream), 'dispatched-workflow.json')


def verify_root_origin(candidate, selection):
    context = candidate['orchestration']
    source = candidate['feed']['source']
    if (candidate.get('release_feed') is not True or source['repository'] != FEED
            or {key: selection['orchestration'][key] for key in ('request_id', 'workflow_commit')} != context):
        raise ValueError('Feed handoff does not identify its original root request')
    run = github_json(DISTRIBUTION, f"actions/runs/{context['request_id']}")
    if (run['id'] != context['request_id'] or run['status'] != 'completed' or run['conclusion'] != 'success'
            or run['event'] != 'workflow_dispatch' or run['head_repository']['full_name'] != DISTRIBUTION
            or run['head_branch'] != 'main' or run['path'] != '.github/workflows/prepare-selected-release.yml'
            or run['head_sha'] != context['workflow_commit']):
        raise ValueError('Feed handoff requires its successful exact main root coordinator run')
    available = github_json(DISTRIBUTION, f"actions/runs/{run['id']}/artifacts?per_page=100")['artifacts']
    matched = [item for item in available if item['name'].startswith(f"workflow-dispatch-{source['run_id']}-")]
    if not matched:
        raise ValueError('Root coordinator did not record this exact Feed dispatch')
    for item in matched:
        marker = re.fullmatch(r'workflow-dispatch-([1-9][0-9]*)-([1-9][0-9]*)', item['name'])
        if marker is None or int(marker[1]) != source['run_id']:
            raise ValueError('Invalid root Feed dispatch receipt identity')
        with tempfile.TemporaryDirectory() as directory:
            receipt = read_dispatch_receipt(DISTRIBUTION, run['id'], item, Path(directory), run['head_sha'])
        if (receipt.get('schema_version') != 1 or receipt.get('repository') != FEED
                or receipt.get('workflow') != 'prepare-release.yml' or receipt.get('ref') != 'main'
                or receipt.get('run_id') != source['run_id']
                or receipt.get('workflow_commit', source['source_commit']) != source['source_commit']
                or not isinstance(receipt.get('inputs'), dict) or set(receipt['inputs']) != {'selection-json'}
                or not isinstance(receipt['inputs']['selection-json'], str)
                or json.loads(receipt['inputs']['selection-json']) != selection):
            raise ValueError('Root Feed dispatch receipt differs from the complete stored selection')


def signed_manifest(bundle):
    with tarfile.open(bundle) as stream:
        files = {}
        for item in stream.getmembers():
            name = PurePosixPath(item.name)
            if name.is_absolute() or '..' in name.parts or not (item.isdir() or item.isfile()):
                raise ValueError('Unsafe signed feed member')
            if item.isdir():
                continue
            if str(name) in files or item.size > 1024 * 1024 * 1024:
                raise ValueError('Duplicate or oversized signed feed member')
            files[str(name)] = item
        if 'manifest.json' not in files or files['manifest.json'].size > 4 * 1024 * 1024:
            raise ValueError('Missing or oversized signed feed manifest')
        manifest = json.load(stream.extractfile(files['manifest.json']))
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
        if 'release_notes_sha256' in manifest:
            member = files.get(package_notes.FILE)
            if not member or member.size > package_notes.MAX_SIZE:
                raise ValueError('Missing or oversized package release notes')
            package_notes.verify(stream.extractfile(member).read(), manifest)
            files.pop(package_notes.FILE)
        if set(files) != {'manifest.json', *expected}:
            raise ValueError('Signed feed inventory differs from its manifest')
        for name, checksum in expected.items():
            if not HASH.fullmatch(checksum) or hashlib.file_digest(stream.extractfile(files[name]), 'sha256').hexdigest() != checksum:
                raise ValueError('Signed feed member checksum differs')
    return manifest


def verify_selection(selection, sources, plan, manifest, projects):
    if (selection.get('schema_version') != 1 or selection.get('channel') not in {'alpha', 'beta', 'stable'}
            or set(selection['components']) != set(projects) or manifest.get('schema_version') != 1
            or manifest['candidate_channel'] != selection['channel'] or manifest['candidate_sources'] != sources):
        raise ValueError('Signed feed differs from its verified selection and source map')
    platform = selection['platform']
    if (sources['platform']['version'] != platform['version'] or manifest['platform_version'] != platform['version']
            or manifest['platform_rootfs_sha256'] != sources['platform']['sha256']
            or manifest['platform_release'] != platform.get('release_tag', 'v' + platform['version'])):
        raise ValueError('Signed feed Platform identity differs')
    if 'source' in platform and sources['platform']['source_commit'] != platform['source']['source_commit']:
        raise ValueError('Signed feed Platform source differs')
    dependencies = approved_candidate_dependencies(plan, sources, manifest['approved_dependencies_sha256'])
    expected = {package: project for project, config in projects.items()
                for package in config.get('services', [config.get('package')])}
    if set(sources['packages']) != set(expected) or set(manifest['packages']) != set(expected):
        raise ValueError('Signed feed must contain the complete configured package inventory')
    for package, project in expected.items():
        selected, entry = selection['components'][project], sources['packages'][package]
        if entry['repository'] != projects[project]['repository']:
            raise ValueError('Signed feed package repository differs')
        if 'release_tag' in selected:
            if manifest['component_releases'][project] != selected['release_tag']:
                raise ValueError('Signed feed published component baseline differs')
        elif entry.get('candidate_source') != selected:
            raise ValueError('Signed feed candidate component descriptor differs')
        if manifest['packages'][package]['inputs']['dependencies'] != dependencies[package]:
            raise ValueError('Signed feed package dependencies differ from the approved map')


def prepare(run_id, projects, output, attempt=None):
    output.mkdir()
    run = verified_run(run_id, attempt)
    available = records(FEED, f'actions/runs/{run_id}/artifacts', 'artifacts', github_json)
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        selected_source = artifact_source(run, available, 'candidate-package-sources')
        selection_archive = read_archive(selected_source, work / 'selection.zip')
        with zipfile.ZipFile(selection_archive) as stream:
            files = members(stream)
            selection = read_json(stream, files, 'candidate-selection.json')
            sources = read_json(stream, files, 'package-sources.json')
        context = request_context(selection, projects)
        if context is None:
            return None
        signed_source = artifact_source(run, available, 'candidate-apk-feed')
        signed_archive = read_archive(signed_source, work / 'signed.zip')
        bundle = work / 'apk-feed.tar.gz'
        with zipfile.ZipFile(signed_archive) as stream:
            files = members(stream)
            with stream.open(files['apk-feed.tar.gz']) as incoming, bundle.open('xb') as target:
                shutil.copyfileobj(incoming, target)
        manifest = signed_manifest(bundle)
        plan_source = artifact_source(run, available, 'dependency-plan')
        plan_archive = read_archive(plan_source, work / 'plan.zip')
        with zipfile.ZipFile(plan_archive) as stream:
            plan = read_json(stream, members(stream), 'dependency-plan.json')
        verify_selection(selection, sources, plan, manifest, projects)
        candidate = {'schema_version': 1, 'channel': selection['channel'], 'full_firmware': context['full_firmware'],
                     'platform': selection['platform'], 'feed': {'release_tag': context['feed_release_tag'],
                     'bundle_sha256': digest(bundle), 'source': signed_source}, 'components': selection['components'],
                     'orchestration': {key: context[key] for key in ('request_id', 'workflow_commit')},
                     'release_projects': context['release_projects'], 'release_platform': context['release_platform'], 'release_feed': True}
        (output / 'candidate-selection.json').write_text(json.dumps(selection, indent=2, sort_keys=True) + '\n')
        (output / 'candidate.json').write_text(json.dumps(candidate, indent=2, sort_keys=True) + '\n')
        payload = {'candidate-json': json.dumps(candidate, sort_keys=True, separators=(',', ':'), allow_nan=False)}
        (output / 'workflow-inputs.json').write_text(json.dumps(payload, sort_keys=True) + '\n')
    return candidate


def previous_receipt(run_id, candidate, destination, attempt):
    available = github_json(FEED, f'actions/runs/{run_id}/artifacts?per_page=100')['artifacts']
    receipts = []
    expected = {'candidate-json': json.dumps(candidate, sort_keys=True, separators=(',', ':'), allow_nan=False)}
    for item in available:
        if not item['name'].startswith('workflow-dispatch-'):
            continue
        marker = re.fullmatch(r'workflow-dispatch-([1-9][0-9]*)-([1-9][0-9]*)', item['name'])
        if marker is None or int(marker[2]) >= attempt:
            raise ValueError('Expected an exact prior-attempt handoff receipt')
        with tempfile.TemporaryDirectory() as directory:
            receipt = read_dispatch_receipt(FEED, run_id, item, Path(directory))
        if (receipt.get('repository') != DISTRIBUTION or receipt.get('workflow') != 'propose-release-candidate.yml'
                or receipt.get('ref') != 'main' or receipt.get('inputs') != expected
                or type(receipt.get('run_id')) is not int or receipt['run_id'] != int(marker[1])):
            raise ValueError('Existing handoff receipt differs from the complete requested selection')
        receipts.append(receipt)
    if len({receipt['run_id'] for receipt in receipts}) > 1:
        raise ValueError('Multiple accepted handoffs require owner review before retrying')
    if receipts:
        destination.write_text(json.dumps(receipts[-1], sort_keys=True) + '\n')
    return bool(receipts)


def wait_for_proposal(receipt, timeout=1800):
    from workflow_dispatch import observe
    observe(receipt)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = github_json(DISTRIBUTION, f"actions/runs/{receipt['run_id']}")
        if run['status'] == 'completed':
            if run['conclusion'] != 'success':
                raise ValueError(f"Distribution proposal failed: {receipt['url']}")
            return
        time.sleep(10)
    raise TimeoutError('Distribution proposal is still running; resume this callback using its saved receipt')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    prepare_parser = commands.add_parser('prepare')
    prepare_parser.add_argument('--run-id', type=int, required=True)
    prepare_parser.add_argument('--attempt', type=int)
    prepare_parser.add_argument('--output', type=Path, required=True)
    active_parser = commands.add_parser('active')
    active_parser.add_argument('--candidate', type=Path, required=True)
    origin_parser = commands.add_parser('origin')
    origin_parser.add_argument('--candidate', type=Path, required=True)
    origin_parser.add_argument('--selection', type=Path, required=True)
    resume_parser = commands.add_parser('resume')
    resume_parser.add_argument('--candidate', type=Path, required=True)
    resume_parser.add_argument('--run-id', type=int, required=True)
    resume_parser.add_argument('--output', type=Path, required=True)
    resume_parser.add_argument('--attempt', type=int, required=True)
    wait_parser = commands.add_parser('wait')
    wait_parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    if args.command == 'prepare':
        projects = tomllib.loads((Path(__file__).resolve().parents[1] / 'config/projects.toml').read_text())['projects']
        candidate = prepare(args.run_id, projects, args.output, args.attempt)
        if os.environ.get('GITHUB_OUTPUT'):
            with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
                output.write(f'handoff={str(candidate is not None).lower()}\n')
    elif args.command == 'active':
        active = active_request(json.loads(args.candidate.read_text()))
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'active={str(active).lower()}\n')
    elif args.command == 'origin':
        verify_root_origin(json.loads(args.candidate.read_text()), json.loads(args.selection.read_text()))
    elif args.command == 'resume':
        previous_receipt(args.run_id, json.loads(args.candidate.read_text()), args.output, args.attempt)
    else:
        wait_for_proposal(json.loads(args.receipt.read_text()))
