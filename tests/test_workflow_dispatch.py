"""Check native workflow handles and safe resumption of exact dispatch requests."""

import importlib.util
from pathlib import Path
import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('workflow_dispatch', Path(__file__).resolve().parents[1] / 'scripts/workflow_dispatch.py')
DISPATCH = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(DISPATCH)
REPO = 'carmanspb/k2-unlocked-config'
RUN = {'event': 'workflow_dispatch', 'head_branch': 'develop', 'head_repository': {'full_name': REPO},
       'path': '.github/workflows/prepare-release.yml', 'head_sha': 'a' * 40}


def receipt():
    return {'schema_version': 1, 'repository': REPO, 'workflow': 'prepare-release.yml',
            'ref': 'develop', 'inputs': {'channel': 'alpha'}, 'run_id': 123,
            'url': f'https://github.com/{REPO}/actions/runs/123'}


class WorkflowDispatchTests(unittest.TestCase):
    def test_dispatch_returns_handle_before_any_observation(self):
        with patch.object(DISPATCH, 'api', return_value={'workflow_run_id': 123}) as api:
            result = DISPATCH.dispatch(REPO, 'prepare-release.yml', 'develop', {'channel': 'alpha'}, {REPO})
        self.assertEqual(result, receipt())
        self.assertEqual(api.call_count, 1)
        self.assertTrue(api.call_args.args[1].endswith('/dispatches'))

    def test_observes_returned_id_without_searching_latest(self):
        with patch.object(DISPATCH, 'api', return_value=RUN) as api:
            result = DISPATCH.observe(receipt())
        api.assert_called_once_with(REPO, 'actions/runs/123')
        self.assertEqual(result['workflow_commit'], 'a' * 40)

    def test_accepted_run_lookup_retries_only_transient_404(self):
        not_visible = subprocess.CalledProcessError(1, ['gh', 'api'], stderr='gh: Not Found (HTTP 404)')
        with patch.object(DISPATCH, 'api', side_effect=[not_visible, not_visible, RUN]) as api, \
                patch.object(DISPATCH.time, 'sleep') as sleep:
            result = DISPATCH.observe(receipt())
        self.assertEqual(result['workflow_commit'], 'a' * 40)
        self.assertEqual(api.call_count, 3)
        self.assertTrue(all(call.args == (REPO, 'actions/runs/123') for call in api.call_args_list))
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_nontransient_or_exhausted_lookup_fails_closed(self):
        for status, count in ((403, 1), (404, 6)):
            error = subprocess.CalledProcessError(1, ['gh', 'api'], stderr=f'gh: HTTP {status}')
            with self.subTest(status=status), patch.object(DISPATCH, 'api', side_effect=error) as api, \
                    patch.object(DISPATCH.time, 'sleep'), self.assertRaises(subprocess.CalledProcessError):
                DISPATCH.observe(receipt())
            self.assertEqual(api.call_count, count)

    def test_resume_retains_existing_run_without_dispatch(self):
        with patch.object(DISPATCH, 'api') as api:
            result = DISPATCH.dispatch(REPO, 'prepare-release.yml', 'develop', {'channel': 'alpha'}, {REPO}, receipt())
        api.assert_not_called()
        self.assertEqual(result['run_id'], 123)

    def test_rejects_changed_inputs_when_resuming(self):
        with patch.object(DISPATCH, 'api') as api, self.assertRaisesRegex(ValueError, 'receipt does not match'):
            DISPATCH.dispatch(REPO, 'prepare-release.yml', 'develop', {'channel': 'beta'}, {REPO}, receipt())
        api.assert_not_called()

    def test_rejects_untrusted_repository_branch_or_workflow(self):
        for repository, workflow, ref in [('external/project', 'prepare.yml', 'main'),
                                         (REPO, '../prepare.yml', 'main'),
                                         (REPO, 'prepare.yml', 'task/branch')]:
            with self.subTest(repository=repository, workflow=workflow, ref=ref), \
                    patch.object(DISPATCH, 'api') as api, self.assertRaises(ValueError):
                DISPATCH.dispatch(repository, workflow, ref, {}, {REPO})
            api.assert_not_called()

    def test_unknown_dispatch_response_is_not_retried(self):
        with patch.object(DISPATCH, 'api', return_value={}) as api, \
                self.assertRaisesRegex(ValueError, 'before retrying'):
            DISPATCH.dispatch(REPO, 'prepare-release.yml', 'develop', {}, {REPO})
        self.assertEqual(api.call_count, 1)

    def test_resumed_wrong_workflow_is_rejected(self):
        with patch.object(DISPATCH, 'api', return_value={**RUN, 'path': '.github/workflows/other.yml'}), \
                self.assertRaisesRegex(ValueError, 'differs'):
            DISPATCH.observe(receipt())

    def test_resumed_workflow_revision_must_match_receipt(self):
        with patch.object(DISPATCH, 'api', return_value=RUN), self.assertRaisesRegex(ValueError, 'differs'):
            DISPATCH.observe({**receipt(), 'workflow_commit': 'b' * 40})

    def test_failed_observation_preserves_accepted_handle_and_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            inputs, output, saved = (root / name for name in ('inputs.json', 'output', 'receipt.json'))
            inputs.write_text(json.dumps({'channel': 'alpha'}))
            with patch.dict(os.environ, {'GITHUB_OUTPUT': str(output)}), \
                    patch.object(DISPATCH, 'api', side_effect=[{'workflow_run_id': 123}, OSError('timeout')]) as api, \
                    self.assertRaisesRegex(OSError, 'timeout'):
                DISPATCH.main(['--repository', REPO, '--workflow', 'prepare-release.yml', '--ref', 'develop',
                               '--inputs', str(inputs), '--receipt', str(saved)])
            self.assertEqual(json.loads(saved.read_text()), receipt())
            self.assertIn('run-id=123', output.read_text())
            self.assertEqual(api.call_count, 2)
