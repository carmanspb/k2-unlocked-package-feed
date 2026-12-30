"""Verify source-bound component artifacts before candidate APK preparation."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/candidate_sources.py'
SPEC = importlib.util.spec_from_file_location('candidate_sources', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
SOURCE = {'repository': 'owner/component', 'source_commit': 'a' * 40,
          'sha256': 'b' * 64, 'branch': 'develop', 'workflow': '.github/workflows/ci.yml',
          'run_id': 123, 'artifact_id': 456}
PROJECT = {'repository': 'owner/component', 'package': 'component', 'architecture': 'noarch'}
PAYLOAD = b'test component payload'
ENTRY = {'version': '1.0.0-alpha.1', 'release_tag': 'v1.0.0-alpha.1', 'source_commit': 'a' * 40,
         'sha256': hashlib.sha256(PAYLOAD).hexdigest(), 'asset': 'component.tar.gz', 'architecture': 'noarch'}


def artifact(path, *, payload=PAYLOAD, entry=None, extra=None, services=False, include_requires=True, metadata_commit='a' * 40):
    entry = entry or ENTRY
    manifest = {'schema_version': 1, 'source_commit': 'a' * 40, 'release_tag': 'v1.0.0-alpha.1',
                ('services' if services else 'packages'): {'component': entry}}
    metadata = {'schema_version': 1, 'commit': metadata_commit, 'repository': 'owner/component',
                'release_tag': 'v1.0.0-alpha.1', 'requires': []}
    if not include_requires:
        metadata.pop('requires')
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('services-manifest.json' if services else 'component-manifest.json', json.dumps(manifest))
        archive.writestr('release-metadata.json', json.dumps(metadata))
        archive.writestr('component.tar.gz', payload)
        if extra:
            archive.writestr(*extra)
    return dict(SOURCE, sha256=MODULE.digest(path))


class ScopedSourceTests(unittest.TestCase):
    def test_reject_unverified_model_changes(self):
        source = dict(SOURCE, branch='main')
        project = dict(PROJECT, payload_paths=['models/bed', '.github/actions/shared'])
        sibling = {'filename': 'models/other/model.bin'}
        for status, files in [('diverged', [sibling]), ('ahead', [sibling] * 300),
                              ('ahead', [{'filename': '.github/actions/shared/action.yml'}]),
                              ('ahead', [{'filename': 'models/bed/model.bin'}]),
                              ('ahead', [dict(sibling, status='renamed', previous_filename='models/bed/model.bin')])]:
            with self.subTest(status=status, count=len(files)), patch.object(
                    MODULE, 'github_json', return_value={'status': status, 'files': files}):
                with self.assertRaises(ValueError):
                    MODULE.verify_model_source(source, project, 'b' * 40, 'v1.0.0')
        for descriptor, config, tag in [(SOURCE, project, 'v1.0.0'), (source, PROJECT, 'v1.0.0'),
                                        (source, project, 'v1.0.0-beta.1')]:
            with self.assertRaises(ValueError):
                MODULE.verify_model_source(descriptor, config, 'b' * 40, tag)


class CandidateTests(unittest.TestCase):
    def test_source_comparison_failure_exposes_github_stderr_in_traceback(self):
        endpoint = f"repos/{SOURCE['repository']}/compare/{'a' * 40}...{'b' * 40}"
        detail = 'gh: API rate limit exceeded (HTTP 403)\n'
        failure = subprocess.CalledProcessError(1, ['gh', 'api', endpoint], stderr=detail)
        with patch.object(MODULE.subprocess, 'check_output', side_effect=failure):
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                MODULE.source_contains(SOURCE['repository'], 'a' * 40, 'b' * 40)
        self.assertEqual(caught.exception.stderr, detail)
        self.assertEqual(caught.exception.__notes__, [f'GitHub API error for {endpoint}: {detail.strip()!r}'])

    def test_component_inputs_retain_existing_manifest_contract(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = artifact(root / 'input.zip')
            packages, requires = MODULE.unpack_component(root / 'input.zip', source, PROJECT, root / 'out')
            self.assertEqual((root / 'out/component.tar.gz').read_bytes(), PAYLOAD)
            self.assertEqual(packages['component']['version'], ENTRY['version'])
            self.assertEqual(packages['component']['candidate_source'], source)
            self.assertEqual(packages['component']['architecture'], 'noarch')
            self.assertEqual(requires, [])

    def test_checksum_failure_leaves_no_payload_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = artifact(root / 'input.zip', payload=b'corrupt')
            with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                MODULE.unpack_component(root / 'input.zip', source, PROJECT, root / 'out')
            self.assertFalse((root / 'out').exists())

    def test_missing_dependency_metadata_leaves_destination_clean(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = artifact(root / 'input.zip', include_requires=False)
            with self.assertRaisesRegex(ValueError, 'dependency metadata'):
                MODULE.unpack_component(root / 'input.zip', source, PROJECT, root / 'out')
            self.assertFalse((root / 'out').exists())

    def test_wrong_source_and_inventory_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = artifact(root / 'input.zip')
            for source, project in ((dict(source, source_commit='c' * 40), PROJECT),
                                    (source, dict(PROJECT, package='unknown'))):
                with self.subTest(source=source), self.assertRaises(ValueError):
                    MODULE.unpack_component(root / 'input.zip', source, project, root / 'out')

    def test_unsafe_members_are_rejected_before_payload_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ('../escape', '/absolute', 'folder\\file', './component.tar.gz'):
                source = artifact(root / 'input.zip', extra=(name, b'unexpected'))
                with self.subTest(name=name), self.assertRaises(ValueError):
                    MODULE.unpack_component(root / 'input.zip', source, PROJECT, root / 'out')
                self.assertFalse((root / 'out').exists())

    def test_source_build_and_artifact_identity_must_match(self):
        run = {'status': 'completed', 'conclusion': 'success', 'event': 'push',
               'head_repository': {'full_name': SOURCE['repository']},
               'head_sha': SOURCE['source_commit'], 'head_branch': 'develop',
               'path': SOURCE['workflow']}
        record = {'expired': False, 'workflow_run': {'id': 123, 'head_sha': 'a' * 40},
                  'digest': 'sha256:' + SOURCE['sha256']}
        with patch.object(MODULE, 'github_json', side_effect=[run, record]):
            MODULE.validate_source(SOURCE, PROJECT)
        for field, value in (('event', 'pull_request'), ('conclusion', 'failure'),
                             ('head_sha', 'c' * 40), ('head_branch', 'main')):
            bad = dict(run, **{field: value})
            with self.subTest(field=field), patch.object(MODULE, 'github_json', return_value=bad), \
                    self.assertRaisesRegex(ValueError, 'trusted source'):
                MODULE.validate_source(SOURCE, PROJECT)
        bad = copy.deepcopy(record)
        bad['workflow_run']['id'] = 999
        with patch.object(MODULE, 'github_json', side_effect=[run, bad]), \
                self.assertRaisesRegex(ValueError, 'selected build'):
            MODULE.validate_source(SOURCE, PROJECT)

    def test_frozen_successful_attempt_survives_a_later_failed_rerun(self):
        source = dict(SOURCE, run_attempt=1)
        run = {'id': 123, 'run_attempt': 1, 'status': 'completed', 'conclusion': 'success', 'event': 'push',
               'head_repository': {'full_name': SOURCE['repository']}, 'head_sha': SOURCE['source_commit'],
               'head_branch': 'develop', 'path': SOURCE['workflow']}
        record = {'expired': False, 'name': 'component-candidate', 'workflow_run': {'id': 123, 'head_sha': 'a' * 40},
                  'created_at': '2026-12-07T01:01:00Z', 'digest': 'sha256:' + SOURCE['sha256']}
        job = {'run_id': 123, 'head_sha': 'a' * 40, 'name': 'prepare / Prepare component payload',
               'status': 'completed', 'conclusion': 'success',
               'started_at': '2026-12-07T01:00:00Z', 'completed_at': '2026-12-07T01:02:00Z'}
        endpoints = []
        def request(repository, endpoint):
            endpoints.append(endpoint)
            if endpoint == 'actions/runs/123':
                return dict(run, run_attempt=2, conclusion='failure')
            if endpoint == 'actions/runs/123/attempts/1':
                return run
            if endpoint == 'actions/artifacts/456':
                return record
            if endpoint == 'actions/runs/123/attempts/1/jobs?per_page=100&page=1':
                return {'jobs': [job]}
            self.fail(endpoint)
        with patch.object(MODULE, 'github_json', side_effect=request):
            MODULE.validate_source(source, PROJECT)
            with self.assertRaisesRegex(ValueError, 'trusted source'):
                MODULE.validate_source(SOURCE, PROJECT)
        self.assertEqual(endpoints[:2], ['actions/runs/123/attempts/1', 'actions/artifacts/456'])
        # An old successful run record cannot authorize bytes uploaded by a
        # subsequent failed attempt, even with a matching run/commit/digest.
        record['created_at'] = '2026-12-07T02:01:00Z'
        with patch.object(MODULE, 'github_json', side_effect=request), \
                self.assertRaisesRegex(ValueError, 'one exact artifact'):
            MODULE.validate_source(source, PROJECT)
        with patch.object(MODULE, 'github_json', return_value=dict(run, run_attempt=2)), \
                self.assertRaisesRegex(ValueError, 'run attempt differs'):
            MODULE.validate_source(source, PROJECT)

    def test_main_candidate_requires_the_normalized_promotion_source(self):
        source = dict(SOURCE, branch='main', workflow_commit='c' * 40)
        run = {'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
               'head_repository': {'full_name': source['repository']}, 'head_sha': 'c' * 40,
               'head_branch': 'main', 'path': source['workflow']}
        record = {'expired': False, 'workflow_run': {'id': 123, 'head_sha': 'c' * 40},
                  'digest': 'sha256:' + source['sha256']}
        with patch.object(MODULE, 'github_json', side_effect=[run, {'status': 'ahead'}, record]), \
                patch.object(MODULE, 'stable_source', return_value='a' * 40) as normalize:
            MODULE.validate_source(source, PROJECT)
            normalize.assert_called_once_with(source['repository'], 'c' * 40)
        with patch.object(MODULE, 'github_json', return_value=run), \
                patch.object(MODULE, 'stable_source', return_value='d' * 40), \
                self.assertRaisesRegex(ValueError, 'verified promotion source'):
            MODULE.validate_source(source, PROJECT)

    def test_develop_candidate_rejects_an_earlier_workflow_source(self):
        source = dict(SOURCE, workflow_commit='c' * 40)
        run = {'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
               'head_repository': {'full_name': SOURCE['repository']},
               'head_sha': 'c' * 40, 'head_branch': 'develop', 'path': SOURCE['workflow']}
        with patch.object(MODULE, 'github_json', return_value=run), \
                self.assertRaisesRegex(ValueError, 'exact workflow source'):
            MODULE.validate_source(source, PROJECT)

    def test_feed_candidate_uses_main_control_source_without_promotion_normalization(self):
        repository = 'carmanspb/k2-unlocked-package-feed'
        source = dict(SOURCE, repository=repository, branch='main', workflow='.github/workflows/prepare-release.yml')
        run = {'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
               'head_repository': {'full_name': repository}, 'head_sha': 'a' * 40,
               'head_branch': 'main', 'path': source['workflow']}
        record = {'expired': False, 'workflow_run': {'id': 123, 'head_sha': 'a' * 40},
                  'digest': 'sha256:' + source['sha256']}
        with patch.object(MODULE, 'github_json', side_effect=[run, record]), \
                patch.object(MODULE, 'stable_source') as normalize:
            MODULE.validate_source(source, {'repository': repository})
            normalize.assert_not_called()
        run['head_sha'] = 'c' * 40
        with patch.object(MODULE, 'github_json', return_value=run), \
                self.assertRaisesRegex(ValueError, 'exact trusted main control'):
            MODULE.validate_source(dict(source, workflow_commit='c' * 40), {'repository': repository})
        source = dict(source, branch='develop')
        run.update(head_branch='develop', head_sha='a' * 40)
        with patch.object(MODULE, 'github_json', return_value=run), \
                self.assertRaisesRegex(ValueError, 'exact trusted main control'):
            MODULE.validate_source(source, {'repository': repository})

    def test_outer_archive_digest_is_checked_before_unpacking(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            artifact(root / 'input.zip')
            with self.assertRaisesRegex(ValueError, 'archive checksum mismatch'):
                MODULE.unpack_component(root / 'input.zip', SOURCE, PROJECT, root / 'out')
            self.assertFalse((root / 'out').exists())

    def test_legacy_metadata_can_precede_its_metadata_only_merge(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = artifact(root / 'input.zip', metadata_commit='c' * 40)
            comparison = {'status': 'ahead', 'files': [{'filename': 'release-metadata.json'}]}
            with patch.object(MODULE, 'github_json', return_value=comparison):
                MODULE.unpack_component(root / 'input.zip', source, PROJECT, root / 'out')
            changed = {'status': 'ahead', 'files': [{'filename': 'services/component/main.go'}]}
            with patch.object(MODULE, 'github_json', return_value=changed), \
                    self.assertRaisesRegex(ValueError, 'manifests differ'):
                MODULE.unpack_component(root / 'input.zip', source, PROJECT, root / 'other')
            self.assertFalse((root / 'other').exists())

    def test_previous_service_sources_need_ancestry_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entry = dict(ENTRY, source_commit='c' * 40)
            source = artifact(root / 'input.zip', entry=entry, services=True)
            project = {'repository': SOURCE['repository'], 'services': ['component']}
            with patch.object(MODULE, 'github_json', return_value={'status': 'diverged'}), \
                    patch.object(MODULE, 'stable_source', side_effect=ValueError('Unverified promotion')), \
                    self.assertRaisesRegex(ValueError, 'payload source'):
                MODULE.unpack_component(root / 'input.zip', source, project, root / 'out')
            with patch.object(MODULE, 'github_json', return_value={'status': 'ahead'}):
                packages, _ = MODULE.unpack_component(root / 'input.zip', source, project, root / 'out')
            self.assertEqual(packages['component']['source_commit'], 'c' * 40)

    def test_reused_service_from_an_older_verified_promotion_keeps_original_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            entry = dict(ENTRY, source_commit='c' * 40)
            source = artifact(root / 'input.zip', entry=entry, services=True)
            project = {'repository': SOURCE['repository'], 'services': ['component']}
            with patch.object(MODULE, 'github_json', side_effect=[{'status': 'diverged'}, {'status': 'ahead'}]), \
                    patch.object(MODULE, 'stable_source', return_value='d' * 40) as normalize:
                packages, _ = MODULE.unpack_component(root / 'input.zip', source, project, root / 'out')
                normalize.assert_called_once_with(source['repository'], 'c' * 40)
                self.assertEqual(packages['component']['source_commit'], 'c' * 40)
                self.assertEqual(packages['component']['sha256'], ENTRY['sha256'])
                self.assertEqual((root / 'out/component.tar.gz').read_bytes(), PAYLOAD)


class ExplicitNativePreparationTests(unittest.TestCase):
    def test_develop_testing_source_is_exact_workflow_and_receipt_bound(self):
        source = dict(SOURCE, branch='develop', workflow='.github/workflows/prepare-release.yml',
                      workflow_commit='c' * 40, source_commit='c' * 40)
        record = {'schema_version': 1, 'repository': SOURCE['repository'], 'run_id': source['run_id'],
                  'channel': 'alpha', 'source_branch': 'develop', 'source_commit': 'c' * 40,
                  'selected_source_commit': 'c' * 40, 'workflow_commit': 'c' * 40, 'workflow_ref': 'develop'}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'candidate.zip'
            artifact(path, extra=('release-source.json', json.dumps(record)))
            with zipfile.ZipFile(path, 'a') as bundle:
                bundle.writestr('release-tooling.json', json.dumps(MODULE.tooling_receipt(
                    dict(source, tooling_commit='f' * 40, tooling_run_attempt=1))))
            with patch.object(MODULE, 'validate_source') as trusted, patch.object(
                    MODULE, 'download_verified_bytes', return_value=path), patch.object(
                    MODULE, 'verify_explicit_source') as verified:
                selected, archive = MODULE.download_prepared_candidate(source, PROJECT, path, 'alpha')
                self.assertEqual(archive, path)
                self.assertEqual(selected['branch'], 'develop')
                self.assertEqual(selected['source_branch'], 'develop')
                self.assertEqual(selected['source_commit'], 'c' * 40)
                self.assertEqual(selected['workflow_commit'], 'c' * 40)
                self.assertEqual(selected['tooling_commit'], 'f' * 40)
                self.assertEqual(selected['tooling_run_attempt'], 1)
                trusted.assert_called_once_with(source, PROJECT, unresolved_preparation=True)
                verified.assert_called_once_with(selected)
                with self.assertRaisesRegex(ValueError, 'selected channel'):
                    MODULE.download_prepared_candidate(source, PROJECT, path, 'beta')
            with zipfile.ZipFile(path) as bundle:
                MODULE.check_archive_source(selected, bundle, MODULE.members(bundle))
                forged = dict(selected, selected_source_commit='e' * 40)
                with self.assertRaisesRegex(ValueError, 'receipt differs'):
                    MODULE.check_archive_source(forged, bundle, MODULE.members(bundle))


    def test_explicit_native_receipt_cannot_change_workflow_branch_or_channel(self):
        source = dict(SOURCE, branch='develop', source_branch='develop', workflow_ref='develop',
                      channel='alpha', workflow_commit='a' * 40, selected_source_commit='a' * 40)
        for fields in ({'workflow_ref': 'main'}, {'channel': 'stable'}, {'branch': 'main'}):
            with self.subTest(fields=fields), self.assertRaisesRegex(ValueError, 'explicit native release source'):
                MODULE.verify_explicit_source(dict(source, **fields))

    def test_legacy_native_develop_receipt_remains_supported(self):
        source = dict(SOURCE, branch='develop', workflow='.github/workflows/prepare-release.yml',
                      workflow_commit='a' * 40, source_commit='a' * 40)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'candidate.zip'
            artifact(path)
            with patch.object(MODULE, 'validate_source') as trusted, patch.object(
                    MODULE, 'download_verified_bytes', return_value=path):
                self.assertEqual(MODULE.download_prepared_candidate(source, PROJECT, path, 'beta'), (source, path))
                self.assertEqual(trusted.call_count, 2)
                with self.assertRaisesRegex(ValueError, 'branch differs'):
                    MODULE.download_prepared_candidate(source, PROJECT, path, 'stable')
                with self.assertRaisesRegex(ValueError, 'branch differs'):
                    MODULE.download_prepared_candidate(dict(source, branch='main'), PROJECT, path, 'alpha')


class ReusableToolingTests(unittest.TestCase):
    def test_inherited_successful_job_uses_its_actual_attempt_workflow_sha(self):
        source = dict(SOURCE, workflow_commit='c' * 40, run_attempt=3,
                      tooling_commit='d' * 40, tooling_run_attempt=2)
        record = {'id': source['run_id'], 'run_attempt': 2, 'head_sha': 'c' * 40,
                  'head_repository': {'full_name': SOURCE['repository']},
                  'referenced_workflows': [{'path': MODULE.TOOLING_PATH, 'ref': 'refs/heads/main', 'sha': 'd' * 40}]}
        with patch.object(MODULE, 'github_json', return_value=record) as query:
            MODULE.verify_tooling(source)
            query.assert_called_once_with(SOURCE['repository'], 'actions/runs/123/attempts/2')
        record['referenced_workflows'][0]['sha'] = 'e' * 40
        with patch.object(MODULE, 'github_json', return_value=record), self.assertRaisesRegex(ValueError, 'actual referenced workflow'):
            MODULE.verify_tooling(source)
        with self.assertRaisesRegex(ValueError, 'Invalid reusable'):
            MODULE.verify_tooling(dict(source, tooling_run_attempt=4))
