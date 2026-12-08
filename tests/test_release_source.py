"""Reject promotions that cannot reuse the verified develop source."""

from copy import deepcopy
import importlib.util
from pathlib import Path
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / '.github/actions/release-source/resolve.py'
SPEC = importlib.util.spec_from_file_location('release_source', SCRIPT)
SOURCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SOURCE)
REPOSITORY = 'owner/component'
WORKFLOW, PROMOTED, MAIN, DEVELOP = (digit * 40 for digit in '1234')


class ReleaseSourceTests(unittest.TestCase):
    def setUp(self):
        repo = {'full_name': REPOSITORY}
        self.pull = {'merged_at': '2026-12-07T00:00:00Z', 'merge_commit_sha': WORKFLOW,
                     'base': {'ref': 'main', 'repo': repo},
                     'head': {'ref': 'develop', 'repo': repo, 'sha': PROMOTED}}
        self.responses = {
            f'commits/{WORKFLOW}': {'parents': [{'sha': MAIN}, {'sha': PROMOTED}],
                                   'commit': {'tree': {'sha': 'tree'}}},
            f'commits/{PROMOTED}': {'commit': {'tree': {'sha': 'tree'}}},
            f'commits/{WORKFLOW}/pulls?per_page=100': [self.pull],
            'git/ref/heads/main': {'object': {'sha': MAIN}},
            'git/ref/heads/develop': {'object': {'sha': DEVELOP}},
            f'compare/{WORKFLOW}...{MAIN}': {'status': 'ahead'},
            f'compare/{PROMOTED}...{DEVELOP}': {'status': 'ahead'},
        }

    def request(self, repository, endpoint):
        self.assertEqual(repository, REPOSITORY)
        return deepcopy(self.responses[endpoint])

    def resolve(self, channel='stable', ref='refs/heads/main'):
        return SOURCE.resolve(REPOSITORY, WORKFLOW, channel, ref, self.request)

    def test_exact_promotion_preserves_separate_workflow_and_source(self):
        self.assertEqual(self.resolve(), {'source-sha': PROMOTED, 'workflow-sha': WORKFLOW})

    def test_candidates_preserve_develop_identity_without_api(self):
        for channel in ('alpha', 'beta'):
            self.responses.clear()
            self.assertEqual(self.resolve(channel, 'refs/heads/develop')['source-sha'], WORKFLOW)

    def test_stable_ref_and_candidate_ref_are_enforced(self):
        for channel, ref in [('stable', 'refs/heads/develop'), ('beta', 'refs/heads/main')]:
            with self.assertRaises(ValueError):
                self.resolve(channel, ref)

    def test_unmerged_wrong_branch_and_fork_prs_are_rejected(self):
        for part, field, value in [('top', 'merged_at', None), ('top', 'merge_commit_sha', MAIN),
                                   ('base', 'ref', 'other'), ('head', 'ref', 'other'),
                                   ('head', 'repo', {'full_name': 'fork/component'}),
                                   ('head', 'repo', None), ('head', 'sha', MAIN)]:
            with self.subTest(part=part, field=field):
                pull = deepcopy(self.pull)
                target = pull if part == 'top' else pull[part]
                target[field] = value
                self.responses[f'commits/{WORKFLOW}/pulls?per_page=100'] = [pull]
                with self.assertRaises(ValueError):
                    self.resolve()

    def test_squash_rebase_and_octopus_merges_are_rejected(self):
        for count in (0, 1, 3):
            self.responses[f'commits/{WORKFLOW}']['parents'] = [{'sha': MAIN}] * count
            with self.assertRaises(ValueError):
                self.resolve()

    def test_merge_resolution_changes_are_rejected(self):
        self.responses[f'commits/{PROMOTED}']['commit']['tree']['sha'] = 'different'
        with self.assertRaisesRegex(ValueError, 'complete develop tree'):
            self.resolve()

    def test_rewritten_main_or_develop_is_rejected(self):
        for branch in (f'compare/{WORKFLOW}...{MAIN}', f'compare/{PROMOTED}...{DEVELOP}'):
            for status in ('behind', 'diverged'):
                self.responses[branch]['status'] = status
                with self.assertRaisesRegex(ValueError, 'reachable'):
                    self.resolve()
            self.responses[branch]['status'] = 'identical'

    def test_invalid_sha_and_channel_are_rejected(self):
        for sha in ('main', '-invalid', 'a' * 39, 'A' * 40):
            with self.assertRaises(ValueError):
                SOURCE.resolve(REPOSITORY, sha, 'stable', 'refs/heads/main', self.request)
        with self.assertRaises(ValueError):
            self.resolve('release')

    def test_missing_or_ambiguous_promotion_is_rejected(self):
        for pulls in ([], [self.pull, self.pull]):
            self.responses[f'commits/{WORKFLOW}/pulls?per_page=100'] = pulls
            with self.assertRaises(ValueError):
                self.resolve()

    def test_exact_authoritative_main_and_develop_head_needs_no_dummy_promotion(self):
        self.responses = {'git/ref/heads/main': {'object': {'sha': WORKFLOW}},
                          'git/ref/heads/develop': {'object': {'sha': WORKFLOW}},
                          f'commits/{WORKFLOW}': {'parents': [{'sha': MAIN}]},
                          f'commits/{WORKFLOW}/pulls?per_page=100': []}
        self.assertEqual(self.resolve(), {'source-sha': WORKFLOW, 'workflow-sha': WORKFLOW})

    def test_equal_branch_refs_cannot_authorize_a_different_workflow_commit(self):
        self.responses['git/ref/heads/develop']['object']['sha'] = MAIN
        self.responses[f'commits/{WORKFLOW}']['parents'] = [{'sha': MAIN}]
        with self.assertRaisesRegex(ValueError, 'two-parent'):
            self.resolve()

    def test_one_matching_ref_cannot_bypass_normal_promotion_checks(self):
        for matching in ('main', 'develop'):
            self.responses['git/ref/heads/main']['object']['sha'] = MAIN
            self.responses['git/ref/heads/develop']['object']['sha'] = DEVELOP
            self.responses[f'git/ref/heads/{matching}']['object']['sha'] = WORKFLOW
            self.responses[f'commits/{WORKFLOW}']['parents'] = [{'sha': MAIN}]
            with self.subTest(matching=matching), self.assertRaisesRegex(ValueError, 'two-parent'):
                self.resolve()

    def test_valid_promotion_normalizes_to_parent_even_when_both_refs_equal_workflow(self):
        self.responses['git/ref/heads/main']['object']['sha'] = WORKFLOW
        self.responses['git/ref/heads/develop']['object']['sha'] = WORKFLOW
        self.responses[f'compare/{WORKFLOW}...{WORKFLOW}'] = {'status': 'identical'}
        self.responses[f'compare/{PROMOTED}...{WORKFLOW}'] = {'status': 'ahead'}
        self.assertEqual(self.resolve()['source-sha'], PROMOTED)
