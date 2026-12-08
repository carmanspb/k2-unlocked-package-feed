"""Preserve prepared bootstrap snapshots without weakening new allocation."""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import candidate_sources as sources

REPOSITORY = 'owner/component'
WORKFLOW, MAIN, DEVELOP, PROMOTED = (digit * 40 for digit in '1234')


class HistoricalBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.responses = {
            'git/ref/heads/main': {'object': {'sha': MAIN}},
            'git/ref/heads/develop': {'object': {'sha': DEVELOP}},
            f'commits/{WORKFLOW}': {'parents': [{'sha': '0' * 40}], 'commit': {'tree': {'sha': 'tree'}}},
            f'commits/{WORKFLOW}/pulls?per_page=100': [],
            f'compare/{WORKFLOW}...{MAIN}': {'status': 'ahead'},
            f'compare/{WORKFLOW}...{DEVELOP}': {'status': 'ahead'},
        }
        self.calls = []

    def request(self, repository, endpoint):
        self.assertEqual(repository, REPOSITORY)
        self.calls.append(endpoint)
        if endpoint not in self.responses:
            raise ValueError('Missing authoritative reference')
        return deepcopy(self.responses[endpoint])

    def resolve(self, historical=True):
        with patch.object(sources, 'github_json', side_effect=self.request):
            return sources.stable_source(REPOSITORY, WORKFLOW, historical_bootstrap=historical)

    def promotion(self):
        self.responses[f'commits/{WORKFLOW}']['parents'].append({'sha': PROMOTED})
        self.responses[f'commits/{PROMOTED}'] = {'commit': {'tree': {'sha': 'tree'}}}
        self.responses[f'compare/{PROMOTED}...{DEVELOP}'] = {'status': 'ahead'}
        self.responses[f'commits/{WORKFLOW}/pulls?per_page=100'] = [{
            'merged_at': '2026-12-07', 'merge_commit_sha': WORKFLOW,
            'base': {'ref': 'main', 'repo': {'full_name': REPOSITORY}},
            'head': {'ref': 'develop', 'sha': PROMOTED, 'repo': {'full_name': REPOSITORY}}}]

    def artifact(self):
        source = {'repository': REPOSITORY, 'branch': 'main', 'source_commit': WORKFLOW,
                  'sha256': 'a' * 64, 'workflow': '.github/workflows/prepare-release.yml', 'run_id': 7, 'artifact_id': 8}
        self.responses['actions/runs/7'] = {'status': 'completed', 'conclusion': 'success',
            'event': 'workflow_dispatch', 'head_repository': {'full_name': REPOSITORY},
            'head_sha': WORKFLOW, 'head_branch': 'main', 'path': source['workflow']}
        self.responses['actions/artifacts/8'] = {'expired': False,
            'workflow_run': {'id': 7, 'head_sha': WORKFLOW}, 'digest': 'sha256:' + source['sha256']}
        return source

    def test_prepared_identity_survives_both_protected_branches_advancing(self):
        self.assertEqual(self.resolve(), WORKFLOW)
        with self.assertRaises(ValueError):
            self.resolve(historical=False)

    def test_missing_or_divergent_either_branch_rejects_history(self):
        for branch in (MAIN, DEVELOP):
            endpoint = f'compare/{WORKFLOW}...{branch}'
            for status in ('diverged', 'behind'):
                self.responses[endpoint]['status'] = status
                with self.assertRaisesRegex(ValueError, 'both protected branch histories'):
                    self.resolve()
            self.responses[endpoint]['status'] = 'ahead'
        del self.responses['git/ref/heads/develop']
        with self.assertRaises(ValueError):
            self.resolve()

    def test_valid_promotion_keeps_parent_and_rejects_wrong_declared_source(self):
        self.promotion()
        self.assertEqual(self.resolve(), PROMOTED)
        with patch.object(sources, 'github_json', side_effect=self.request), self.assertRaisesRegex(ValueError, 'verified promotion source'):
            sources.validate_release_source({'repository': REPOSITORY, 'branch': 'main', 'source_commit': WORKFLOW}, WORKFLOW)

    def test_invalid_promotion_parent_or_tree_cannot_use_history_fallback(self):
        self.promotion()
        self.responses[f'commits/{PROMOTED}']['commit']['tree']['sha'] = 'different'
        with self.assertRaisesRegex(ValueError, 'complete develop tree'):
            self.resolve()
        self.responses[f'commits/{PROMOTED}']['commit']['tree']['sha'] = 'tree'
        self.responses[f'commits/{WORKFLOW}/pulls?per_page=100'][0]['head']['sha'] = '5' * 40
        with self.assertRaisesRegex(ValueError, 'same-repository'):
            self.resolve()

    def test_candidate_verifies_run_and_artifact_before_enabling_historical_identity(self):
        source = self.artifact()
        with patch.object(sources, 'github_json', side_effect=self.request):
            sources.validate_source(source, {'repository': REPOSITORY})
        self.assertLess(self.calls.index('actions/artifacts/8'), self.calls.index('git/ref/heads/main'))

    def test_wrong_artifact_cannot_reach_historical_normalization(self):
        source = self.artifact()
        self.responses['actions/artifacts/8']['digest'] = 'sha256:' + 'b' * 64
        with patch.object(sources, 'github_json', side_effect=self.request), self.assertRaisesRegex(ValueError, 'artifact does not match'):
            sources.validate_source(source, {'repository': REPOSITORY})
        self.assertNotIn('git/ref/heads/main', self.calls)

    def test_expired_attempt_remains_unavailable_for_durable_recovery(self):
        source = dict(self.artifact(), run_attempt=1)
        self.responses['actions/runs/7/attempts/1'] = dict(self.responses['actions/runs/7'], id=7, run_attempt=1)
        self.responses['actions/artifacts/8']['expired'] = True
        with patch.object(sources, 'github_json', side_effect=self.request), self.assertRaises(sources.CandidateUnavailable):
            sources.validate_source(source, {'repository': REPOSITORY})

    def test_expiry_cannot_classify_a_divergent_bootstrap_as_recoverable(self):
        source = self.artifact()
        self.responses['actions/artifacts/8']['expired'] = True
        self.responses[f'compare/{WORKFLOW}...{MAIN}']['status'] = 'diverged'
        with patch.object(sources, 'github_json', side_effect=self.request), self.assertRaisesRegex(ValueError, 'both protected branch histories'):
            sources.validate_source(source, {'repository': REPOSITORY})

    def test_deleted_artifact_still_requires_valid_history_before_recovery(self):
        source = self.artifact()
        with (patch.object(sources, 'github_json', side_effect=self.request),
              patch.object(sources, 'artifact_record', side_effect=sources.CandidateUnavailable('deleted'))):
            with self.assertRaises(sources.CandidateUnavailable):
                sources.validate_source(source, {'repository': REPOSITORY})
            self.responses[f'compare/{WORKFLOW}...{DEVELOP}']['status'] = 'behind'
            with self.assertRaisesRegex(ValueError, 'both protected branch histories'):
                sources.validate_source(source, {'repository': REPOSITORY})
            del self.responses['git/ref/heads/develop']
            with self.assertRaisesRegex(ValueError, 'Missing authoritative'):
                sources.validate_source(source, {'repository': REPOSITORY})
