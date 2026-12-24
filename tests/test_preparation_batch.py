"""Check release selection and recovery from partially dispatched preparations."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location('preparation_batch', SCRIPTS / 'preparation_batch.py')
BATCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BATCH)
PROJECT = 'k2-unlocked-config'
REPOSITORY = 'carmanspb/' + PROJECT
PROJECTS = {PROJECT: {'repository': REPOSITORY}}
PLAN = {'schema_version': 1, 'request_id': 123, 'channel': 'alpha', 'force_rebuild': False,
        'platform': False, 'components': [PROJECT]}
REQUEST = {'repository': REPOSITORY, 'workflow': 'prepare-release.yml', 'ref': 'develop',
           'inputs': {'channel': 'alpha', 'force-rebuild': False, 'request_id': '123'}}
RECEIPT = {**REQUEST, 'schema_version': 1, 'run_id': 456, 'workflow_commit': 'a' * 40,
           'url': f'https://github.com/{REPOSITORY}/actions/runs/456'}
RUN = {'event': 'workflow_dispatch', 'head_branch': 'develop', 'head_repository': {'full_name': REPOSITORY},
       'path': '.github/workflows/prepare-release.yml', 'head_sha': 'a' * 40,
       'status': 'completed', 'conclusion': 'success'}


class PreparationBatchTests(unittest.TestCase):
    def test_selection_uses_channel_branches_and_native_input_names(self):
        self.assertEqual(BATCH.requests(PLAN, PROJECTS), [REQUEST])
        stable = BATCH.requests({**PLAN, 'channel': 'stable'}, PROJECTS)[0]
        self.assertEqual(stable['ref'], 'main')
        self.assertEqual(stable['inputs']['channel'], 'stable')

    def test_model_jobs_have_distinct_checkpoints_in_one_repository(self):
        import tomllib
        projects = tomllib.loads((SCRIPTS.parent / 'config/projects.toml').read_text())['projects']
        names = ['k2-unlocked-print-watch', 'k2-unlocked-print-watch-failed-print']
        selected = BATCH.requests({**PLAN, 'components': names}, projects)
        self.assertEqual(selected[0]['repository'], selected[1]['repository'])
        self.assertEqual(selected[1]['inputs']['model'], 'failed-print')
        repo = selected[0]['repository']
        with tempfile.TemporaryDirectory() as root, patch.object(BATCH, 'observe', side_effect=lambda r: r), \
                patch.object(BATCH, 'dispatch', side_effect=[{**r, 'run_id': i} for i, r in enumerate(selected, 1)]):
            saved = BATCH.start(selected, {repo}, Path(root) / 'out', Path(root) / 'prior')
            self.assertEqual([saved['carmanspb/' + name]['run_id'] for name in names], [1, 2])
            self.assertEqual(len(list((Path(root) / 'out').glob('*.receipt.json'))), 2)
        with patch.object(BATCH, 'api', return_value=RUN) as api, patch.object(BATCH, 'observe'):
            self.assertTrue(BATCH.poll(saved, deadline_seconds=5))
            self.assertEqual([c.args[0] for c in api.call_args_list], [repo, repo])

    def test_platform_major_requires_explicit_platform_selection(self):
        with self.assertRaisesRegex(ValueError, 'Select Platform'):
            BATCH.requests({**PLAN, 'approved_major_version': '2.0.0'}, PROJECTS)
        platform = BATCH.requests({**PLAN, 'platform': True, 'approved_major_version': '2.0.0'}, PROJECTS)[-1]
        self.assertEqual(platform['inputs']['approved-major-version'], '2.0.0')
        self.assertEqual(platform['repository'], 'carmanspb/k2-unlocked-platform')

    def test_rejects_unconfigured_or_duplicate_components(self):
        for selected in [['external'], [PROJECT, PROJECT]]:
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                BATCH.requests({**PLAN, 'components': selected}, PROJECTS)

    def test_timeout_preserves_accepted_receipt_before_observing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(BATCH, 'dispatch', return_value=RECEIPT), \
                    patch.object(BATCH, 'observe', side_effect=OSError('observation timeout')), \
                    self.assertRaisesRegex(OSError, 'observation timeout'):
                BATCH.start([REQUEST], {REPOSITORY}, root / 'new', root / 'previous')
            self.assertEqual(json.loads((root / f'new/{PROJECT}.receipt.json').read_text()), RECEIPT)
            self.assertEqual(json.loads((root / f'new/{PROJECT}.intent.json').read_text()), REQUEST)

    def test_resume_uses_existing_handle_after_observation_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prior = root / 'previous'
            prior.mkdir()
            (prior / 'batch-request.json').write_text(json.dumps([REQUEST]))
            (prior / f'{PROJECT}.receipt.json').write_text(json.dumps(RECEIPT))
            with patch.object(BATCH, 'dispatch', wraps=BATCH.dispatch), \
                    patch.object(BATCH, 'observe', return_value=RECEIPT), \
                    patch('workflow_dispatch.api') as post:
                result = BATCH.start([REQUEST], {REPOSITORY}, root / 'new', prior)
            post.assert_not_called()
            self.assertEqual(result[REPOSITORY]['run_id'], 456)

    def test_ambiguous_prior_dispatch_is_not_repeated(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prior = root / 'previous'
            prior.mkdir()
            (prior / 'batch-request.json').write_text(json.dumps([REQUEST]))
            (prior / f'{PROJECT}.intent.json').write_text(json.dumps(REQUEST))
            with patch.object(BATCH, 'dispatch') as post, self.assertRaisesRegex(ValueError, 'response.*unknown'):
                BATCH.start([REQUEST], {REPOSITORY}, root / 'new', prior)
            post.assert_not_called()

    def test_conflicting_previous_run_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for attempt, run_id in [(1, 456), (2, 789)]:
                path = root / 'previous' / str(attempt)
                path.mkdir(parents=True)
                (path / 'batch-request.json').write_text(json.dumps([REQUEST]))
                (path / f'{PROJECT}.receipt.json').write_text(json.dumps({**RECEIPT, 'run_id': run_id}))
            with patch.object(BATCH, 'dispatch') as post, self.assertRaisesRegex(ValueError, 'Multiple preparation runs'):
                BATCH.start([REQUEST], {REPOSITORY}, root / 'new', root / 'previous')
            post.assert_not_called()

    def test_polling_returns_ready_only_for_successful_verified_runs(self):
        with patch.object(BATCH, 'api', return_value=RUN) as api:
            self.assertTrue(BATCH.poll({REPOSITORY: RECEIPT}, deadline_seconds=1))
        api.assert_called_once_with(REPOSITORY, 'actions/runs/456')
        with patch.object(BATCH, 'api', return_value={**RUN, 'head_sha': 'b' * 40}), \
                self.assertRaisesRegex(ValueError, 'differs'):
            BATCH.poll({REPOSITORY: RECEIPT}, deadline_seconds=1)

    def test_observation_failure_and_running_build_are_not_terminal_or_restarted(self):
        clock = [0]
        def sleep(seconds):
            clock[0] += seconds
        for result in [subprocess.CalledProcessError(1, ['gh']), {**RUN, 'status': 'in_progress', 'conclusion': None}]:
            with self.subTest(result=result), patch.object(BATCH, 'api', side_effect=[result, RUN]), \
                    patch.object(BATCH, 'dispatch') as post:
                self.assertTrue(BATCH.poll({REPOSITORY: RECEIPT}, deadline_seconds=40,
                                          now=lambda: clock[0], sleep=sleep))
                post.assert_not_called()

    def test_bounded_wait_yields_pending_without_restarting_build(self):
        clock = [0]
        with patch.object(BATCH, 'api', return_value={**RUN, 'status': 'queued'}), \
                patch.object(BATCH, 'dispatch') as post:
            self.assertFalse(BATCH.poll({REPOSITORY: RECEIPT}, deadline_seconds=40, now=lambda: clock[0],
                                       sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds)))
            post.assert_not_called()

    def test_poll_reports_all_observed_failures_and_outstanding_runs(self):
        receipts = {name: dict(RECEIPT, url=name) for name in ('camera', 'config', 'platform')}
        runs = [dict(RUN, conclusion='failure'), dict(RUN, conclusion='cancelled'),
                dict(RUN, status='in_progress', conclusion=None)]
        with patch.object(BATCH, 'api', side_effect=runs), self.assertRaises(ValueError) as error:
            BATCH.poll(receipts, deadline_seconds=10)
        self.assertEqual(str(error.exception).splitlines(), [
            'Preparation failure: camera', 'Preparation cancelled: config', 'Still pending: platform'])

    def test_failed_source_run_is_reported_without_restart(self):
        with patch.object(BATCH, 'api', return_value={**RUN, 'conclusion': 'cancelled'}), \
                patch.object(BATCH, 'dispatch') as post, self.assertRaisesRegex(ValueError, 'cancelled'):
            BATCH.poll({REPOSITORY: RECEIPT}, deadline_seconds=40)
        post.assert_not_called()

    def test_removed_or_empty_selection_cannot_abandon_prior_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous = root / 'previous'
            previous.mkdir()
            (previous / 'batch-request.json').write_text(json.dumps([REQUEST]))
            (previous / f'{PROJECT}.intent.json').write_text(json.dumps(REQUEST))
            with patch.object(BATCH, 'dispatch') as post, self.assertRaisesRegex(ValueError, 'complete preparation selection'):
                BATCH.start([], {REPOSITORY}, root / 'new', previous)
            post.assert_not_called()

    def test_changed_batch_is_rejected_before_any_current_project_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            previous = root / 'previous'
            previous.mkdir()
            (previous / 'batch-request.json').write_text(json.dumps([]))
            with patch.object(BATCH, 'dispatch') as post, self.assertRaisesRegex(ValueError, 'complete preparation selection'):
                BATCH.start([REQUEST], {REPOSITORY}, root / 'new', previous)
            post.assert_not_called()
