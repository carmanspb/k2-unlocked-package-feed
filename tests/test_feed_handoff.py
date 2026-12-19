"""Verify signed feed handoff identities and exact saved-dispatch resumption."""

import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SPEC = importlib.util.spec_from_file_location('handoff_test', ROOT / 'scripts/handoff_candidate_feed.py')
HANDOFF = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HANDOFF)
PROJECT = 'k2-unlocked-camera'
PROJECTS = {PROJECT: {'repository': 'carmanspb/' + PROJECT, 'package': PROJECT}}
RUN = {'id': 41, 'run_attempt': 1, 'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
       'head_repository': {'full_name': HANDOFF.FEED}, 'head_branch': 'main',
       'path': HANDOFF.WORKFLOW, 'head_sha': 'a' * 40}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def fixture(root, mutate=None, manual=False, notes=None):
    component = {'repository': 'carmanspb/' + PROJECT, 'source_commit': 'c' * 40, 'branch': 'develop',
                 'workflow': HANDOFF.WORKFLOW, 'run_id': 7, 'artifact_id': 8, 'sha256': 'f' * 64}
    platform = {'version': '1.0.0-alpha.1', 'source': {'source_commit': 'b' * 40}}
    context = {'request_id': 12, 'workflow_commit': 'd' * 40, 'full_firmware': False,
               'feed_release_tag': 'platform-1.0.0-alpha.1-feed-1', 'release_projects': [PROJECT], 'release_platform': False}
    selection = {'schema_version': 1, 'channel': 'alpha', 'platform': platform,
                 'components': {PROJECT: component}, 'orchestration': context}
    if manual:
        selection.pop('orchestration')
    sources = {'schema_version': 1, 'platform': {'version': platform['version'], 'source_commit': 'b' * 40, 'sha256': '1' * 64},
               'packages': {PROJECT: {'repository': 'carmanspb/' + PROJECT, 'candidate_source': copy.deepcopy(component)}}, 'requires': []}
    plan = {'schema_version': 1, 'sources': copy.deepcopy(sources),
            'sources_sha256': hashlib.sha256(canonical(sources)).hexdigest(), 'dependencies': {PROJECT: []}}
    pub, index, apk = b'public key', b'index bytes', b'APK bytes'
    manifest = {'schema_version': 1, 'signed': True, 'architecture': 'armv7', 'candidate_channel': 'alpha',
                'candidate_sources': copy.deepcopy(sources), 'platform_version': platform['version'],
                'platform_rootfs_sha256': '1' * 64, 'platform_release': 'v' + platform['version'],
                'approved_dependencies_sha256': hashlib.sha256(canonical(plan)).hexdigest(),
                'index_sha256': hashlib.sha256(index).hexdigest(), 'signing_key_sha256': hashlib.sha256(pub).hexdigest(),
                'component_releases': {PROJECT: 'v1.0.0-alpha.1'},
                'packages': {PROJECT: {'asset': 'camera.apk', 'sha256': hashlib.sha256(apk).hexdigest(),
                                       'inputs': {'dependencies': []}}}}
    if mutate:
        mutate(selection, sources, plan, manifest)
    bundle = root / 'apk-feed.tar.gz'
    with tarfile.open(bundle, 'w:gz') as stream:
        extra = {'release-notes.json': notes} if notes else {}
        for name, data in {**extra, 'manifest.json': json.dumps(manifest).encode(), 'armv7/Packages.adb': index,
                           'armv7/camera.apk': apk, 'keys/k2-unlocked.rsa.pub': pub}.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            stream.addfile(item, io.BytesIO(data))
    artifacts, archives = [], {}
    contents = {'candidate-package-sources': {'candidate-selection.json': json.dumps(selection).encode(),
                                             'package-sources.json': json.dumps(sources).encode()},
                'candidate-apk-feed': {'apk-feed.tar.gz': bundle.read_bytes()},
                'dependency-plan': {'dependency-plan.json': json.dumps(plan).encode()}}
    for artifact_id, (name, entries) in enumerate(contents.items(), 1):
        path = root / (name + '.zip')
        with zipfile.ZipFile(path, 'w') as stream:
            for member, data in entries.items():
                stream.writestr(member, data)
        archives[artifact_id] = path
        artifacts.append({'id': artifact_id, 'name': name, 'digest': 'sha256:' + HANDOFF.digest(path)})
    return artifacts, archives


class FeedHandoffTests(unittest.TestCase):
    def run_prepare(self, root, *, mutate=None, manual=False):
        artifacts, archives = fixture(root, mutate, manual)
        with patch.object(HANDOFF, 'github_json', side_effect=[RUN, {'artifacts': artifacts}]), \
                patch.object(HANDOFF, 'select_artifact', side_effect=lambda repo, run, name, labels, **kwargs: next(x for x in artifacts if x['name'] == name)), \
                patch.object(HANDOFF, 'read_archive', side_effect=lambda source, target: archives[source['artifact_id']]) as downloads:
            candidate = HANDOFF.prepare(41, PROJECTS, root / 'handoff')
        return candidate, downloads.call_count

    def test_optional_package_notes_must_match_the_manifest_and_index(self):
        def declare(selection, sources, plan, manifest):
            manifest['release_notes_sha256'] = hashlib.sha256(data).hexdigest()
            manifest['packages'][PROJECT]['version'] = '1.0.0-r0'

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bundle = root / 'apk-feed.tar.gz'
            document = {'index_sha256': hashlib.sha256(b'index bytes').hexdigest(),
                        'packages': [{'name': PROJECT, 'version': '1.0.0-r0', 'notes': 'Improved preview'}]}
            data = json.dumps(document).encode()
            fixture(root, declare, notes=data)
            import assembly_gate
            self.assertIn('release_notes_sha256', HANDOFF.signed_manifest(bundle))
            self.assertEqual(assembly_gate.signed_manifest(bundle), HANDOFF.signed_manifest(bundle))
            for modify, payload in ((None, data), (declare, None), (declare, data + b' ')):
                fixture(root, modify, notes=payload)
                with self.assertRaises(ValueError):
                    HANDOFF.signed_manifest(bundle)
            document['index_sha256'] = 'a' * 64
            data = json.dumps(document).encode()
            fixture(root, declare, notes=data)
            with self.assertRaises(ValueError):
                HANDOFF.signed_manifest(bundle)

    def test_discovery_uses_successful_sign_job_interval_and_pins_attempt(self):
        run = dict(RUN, run_attempt=2)
        job = {'name': 'Sign and verify candidate APK repository', 'run_id': run['id'],
               'head_sha': run['head_sha'], 'status': 'completed', 'conclusion': 'success',
               'started_at': '2026-12-07T02:00:00Z', 'completed_at': '2026-12-07T02:02:00Z'}
        old = {'id': 999, 'name': 'candidate-apk-feed', 'created_at': '2026-12-07T01:01:00Z',
               'digest': 'sha256:' + 'b' * 64, 'expired': False,
               'workflow_run': {'id': run['id'], 'head_sha': run['head_sha']}}
        new = dict(old, id=20, created_at='2026-12-07T02:01:00Z')
        with patch.object(HANDOFF, 'github_json', return_value={'jobs': [job]}):
            source = HANDOFF.artifact_source(run, [old, new], 'candidate-apk-feed')
        self.assertEqual(source['artifact_id'], 20)
        self.assertEqual(source['run_attempt'], 2)
        with patch.object(HANDOFF, 'github_json', return_value=RUN) as request:
            self.assertEqual(HANDOFF.verified_run(41, 1), RUN)
        request.assert_called_once_with(HANDOFF.FEED, 'actions/runs/41/attempts/1')

    def test_exact_successful_feed_produces_versionless_root_handoff(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            candidate, count = self.run_prepare(root)
            self.assertEqual(count, 3)
            self.assertNotIn('version', candidate)
            self.assertIs(candidate['release_feed'], True)
            self.assertEqual(candidate['orchestration'], {'request_id': 12, 'workflow_commit': 'd' * 40})
            self.assertEqual(candidate['release_projects'], [PROJECT])
            self.assertEqual(candidate['feed']['source']['run_id'], 41)
            self.assertEqual(candidate['feed']['bundle_sha256'], HANDOFF.digest(root / 'apk-feed.tar.gz'))
            inputs = json.loads((root / 'handoff/workflow-inputs.json').read_text())
            self.assertEqual(json.loads(inputs['candidate-json']), candidate)

    def test_direct_manual_feed_skips_handoff_and_signed_bundle_download(self):
        with tempfile.TemporaryDirectory() as temp:
            candidate, count = self.run_prepare(Path(temp), manual=True)
            self.assertIsNone(candidate)
            self.assertEqual(count, 1)

    def test_wrong_source_run_fails_before_artifact_work(self):
        for changes in ({'event': 'pull_request'}, {'head_branch': 'develop'}, {'conclusion': 'failure'}, {'path': '.github/workflows/ci.yml'}):
            with self.subTest(changes=changes), patch.object(HANDOFF, 'github_json', return_value={**RUN, **changes}), \
                    patch.object(HANDOFF, 'read_archive') as download:
                with self.assertRaisesRegex(ValueError, 'trusted main'):
                    HANDOFF.verified_run(41)
                download.assert_not_called()

    def test_changed_platform_component_or_approved_map_is_rejected(self):
        mutations = [lambda selection, sources, plan, manifest: manifest.update(platform_rootfs_sha256='2' * 64),
                     lambda selection, sources, plan, manifest: selection['components'][PROJECT].update(source_commit='e' * 40),
                     lambda selection, sources, plan, manifest: plan['dependencies'][PROJECT].append('other>=1')]
        for mutate in mutations:
            with self.subTest(mutate=mutate), tempfile.TemporaryDirectory() as temp, self.assertRaises(ValueError):
                self.run_prepare(Path(temp), mutate=mutate)

    def test_root_request_must_still_point_to_the_exact_coordinator_commit(self):
        candidate = {'orchestration': {'request_id': 12, 'workflow_commit': 'd' * 40}}
        record = {'ref': 'refs/heads/repo/release-request-12', 'object': {'type': 'commit', 'sha': 'd' * 40}}
        with patch.object(HANDOFF, 'github_json', return_value=record) as api:
            self.assertTrue(HANDOFF.active_request(candidate))
            api.assert_called_once_with(HANDOFF.DISTRIBUTION, 'git/ref/heads/repo/release-request-12')
        record['object']['sha'] = 'e' * 40
        with patch.object(HANDOFF, 'github_json', return_value=record):
            self.assertFalse(HANDOFF.active_request(candidate))
        error = subprocess.CalledProcessError(1, ['gh'], stderr='gh: Not Found (HTTP 404)')
        with patch.object(HANDOFF, 'github_json', side_effect=error):
            self.assertFalse(HANDOFF.active_request(candidate))

    def test_saved_prior_attempt_receipt_binds_the_entire_candidate(self):
        candidate = {'schema_version': 1, 'orchestration': {'request_id': 12, 'workflow_commit': 'd' * 40}}
        receipt = {'schema_version': 1, 'repository': HANDOFF.DISTRIBUTION, 'workflow': 'propose-release-candidate.yml',
                   'ref': 'main', 'inputs': {'candidate-json': canonical(candidate).decode()}, 'run_id': 555}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / 'receipt.zip'
            with zipfile.ZipFile(path, 'w') as stream:
                stream.writestr('dispatched-workflow.json', json.dumps(receipt))
            record = {'expired': False, 'workflow_run': {'id': 77}, 'digest': 'sha256:' + HANDOFF.digest(path)}
            available = {'artifacts': [{'id': 80, 'name': 'workflow-dispatch-555-1'}]}
            def download(command, *, stdout, check):
                stdout.write(path.read_bytes())
            with patch.object(HANDOFF, 'github_json', return_value=available), \
                    patch.object(HANDOFF, 'artifact_record', return_value=record), \
                    patch.object(HANDOFF.subprocess, 'run', side_effect=download):
                self.assertTrue(HANDOFF.previous_receipt(77, candidate, root / 'previous.json', 2))
                self.assertEqual(json.loads((root / 'previous.json').read_text()), receipt)
                changed = copy.deepcopy(candidate)
                changed['orchestration']['request_id'] = 13
                with self.assertRaisesRegex(ValueError, 'complete requested selection'):
                    HANDOFF.previous_receipt(77, changed, root / 'changed.json', 2)
                with self.assertRaisesRegex(ValueError, 'prior-attempt'):
                    HANDOFF.previous_receipt(77, candidate, root / 'same-attempt.json', 1)

    def origin_fixture(self, root):
        candidate, _ = self.run_prepare(root)
        selection = json.loads((root / 'handoff/candidate-selection.json').read_text())
        run = {'id': 12, 'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
               'head_repository': {'full_name': HANDOFF.DISTRIBUTION}, 'head_branch': 'main',
               'path': '.github/workflows/prepare-selected-release.yml', 'head_sha': 'd' * 40}
        receipt = {'schema_version': 1, 'repository': HANDOFF.FEED, 'workflow': 'prepare-release.yml', 'ref': 'main',
                   'run_id': 41, 'workflow_commit': 'a' * 40, 'inputs': {'selection-json': json.dumps(selection)}}
        artifacts = {'artifacts': [{'id': 91, 'name': 'workflow-dispatch-41-1'}]}
        return candidate, selection, run, receipt, artifacts

    def test_successful_root_origin_binds_exact_native_feed_dispatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            candidate, selection, run, receipt, artifacts = self.origin_fixture(root)
            archive = root / 'root-receipt.zip'
            with zipfile.ZipFile(archive, 'w') as stream:
                stream.writestr('dispatched-workflow.json', json.dumps(receipt))
            record = {'expired': False, 'workflow_run': {'id': 12, 'head_sha': 'd' * 40},
                      'digest': 'sha256:' + HANDOFF.digest(archive)}
            with patch.object(HANDOFF, 'github_json', side_effect=[run, artifacts]), \
                    patch.object(HANDOFF, 'artifact_record', return_value=record), \
                    patch.object(HANDOFF.subprocess, 'run', side_effect=lambda command, *, stdout, check: stdout.write(archive.read_bytes())):
                HANDOFF.verify_root_origin(candidate, selection)

    def test_wrong_root_request_or_workflow_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            candidate, selection, run, receipt, artifacts = self.origin_fixture(Path(temp))
            for changes in ({'id': 13}, {'conclusion': 'failure'}, {'head_sha': 'e' * 40},
                            {'head_branch': 'develop'}, {'path': '.github/workflows/other.yml'}):
                with self.subTest(changes=changes), patch.object(HANDOFF, 'github_json', return_value={**run, **changes}), \
                        self.assertRaisesRegex(ValueError, 'exact main root'):
                    HANDOFF.verify_root_origin(candidate, selection)

    def test_active_request_cannot_authorize_an_unrelated_manual_feed_run(self):
        with tempfile.TemporaryDirectory() as temp:
            candidate, selection, run, receipt, artifacts = self.origin_fixture(Path(temp))
            artifacts['artifacts'][0]['name'] = 'workflow-dispatch-999-1'
            with patch.object(HANDOFF, 'github_json', side_effect=[run, artifacts]), \
                    self.assertRaisesRegex(ValueError, 'did not record this exact Feed'):
                HANDOFF.verify_root_origin(candidate, selection)

    def test_root_receipt_rejects_wrong_feed_run_or_different_stored_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            candidate, selection, run, receipt, artifacts = self.origin_fixture(Path(temp))
            changed_selection = copy.deepcopy(selection)
            changed_selection['components'][PROJECT]['source_commit'] = 'e' * 40
            bad_receipts = [{**receipt, 'run_id': 42},
                            {**receipt, 'inputs': {'selection-json': json.dumps(changed_selection)}}]
            for bad in bad_receipts:
                with self.subTest(receipt=bad), patch.object(HANDOFF, 'github_json', side_effect=[run, artifacts]), \
                        patch.object(HANDOFF, 'read_dispatch_receipt', return_value=bad), \
                        self.assertRaisesRegex(ValueError, 'complete stored selection'):
                    HANDOFF.verify_root_origin(candidate, selection)

    def test_matching_root_receipts_across_attempts_are_allowed_but_conflicts_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            candidate, selection, run, receipt, artifacts = self.origin_fixture(Path(temp))
            artifacts['artifacts'].append({'id': 92, 'name': 'workflow-dispatch-41-2'})
            with patch.object(HANDOFF, 'github_json', side_effect=[run, artifacts]), \
                    patch.object(HANDOFF, 'read_dispatch_receipt', return_value=receipt) as read:
                HANDOFF.verify_root_origin(candidate, selection)
                self.assertEqual(read.call_count, 2)
            with patch.object(HANDOFF, 'github_json', side_effect=[run, artifacts]), \
                    patch.object(HANDOFF, 'read_dispatch_receipt', side_effect=[receipt, {**receipt, 'ref': 'develop'}]), \
                    self.assertRaisesRegex(ValueError, 'complete stored selection'):
                HANDOFF.verify_root_origin(candidate, selection)

    def test_monitoring_reports_exact_run_failure_without_dispatching_again(self):
        receipt = {'run_id': 555, 'url': 'https://github.com/carmanspb/k2-unlocked/actions/runs/555'}
        observe = Mock()
        with patch.dict(sys.modules, workflow_dispatch=types.SimpleNamespace(observe=observe)), \
                patch.object(HANDOFF, 'github_json', return_value={'status': 'completed', 'conclusion': 'failure'}) as api:
            with self.assertRaisesRegex(ValueError, 'proposal failed'):
                HANDOFF.wait_for_proposal(receipt)
            observe.assert_called_once_with(receipt)
            api.assert_called_once_with(HANDOFF.DISTRIBUTION, 'actions/runs/555')
