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
        return SOURCE.resolve_legacy(REPOSITORY, WORKFLOW, channel, ref, self.request)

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
                SOURCE.resolve_legacy(REPOSITORY, sha, 'stable', 'refs/heads/main', self.request)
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


class MainReleaseSourceTests(unittest.TestCase):
    setUp = ReleaseSourceTests.setUp
    request = ReleaseSourceTests.request
    def test_native_channels_run_existing_selected_branch(self):
        self.responses[f'compare/{WORKFLOW}...{DEVELOP}'] = {'status': 'ahead'}
        for channel in ('alpha', 'beta'):
            self.assertEqual(SOURCE.resolve(REPOSITORY, WORKFLOW, channel, 'refs/heads/develop', self.request),
                             {'source-sha': WORKFLOW, 'release-sha': WORKFLOW, 'workflow-sha': WORKFLOW,
                              'source-branch': 'develop', 'workflow-ref': 'develop'})
            with self.assertRaisesRegex(ValueError, 'execute on develop'):
                SOURCE.resolve(REPOSITORY, WORKFLOW, channel, 'refs/heads/main', self.request)
        self.assertEqual(SOURCE.resolve(REPOSITORY, WORKFLOW, 'stable', 'refs/heads/main', self.request),
                         {'source-sha': PROMOTED, 'release-sha': PROMOTED, 'workflow-sha': WORKFLOW,
                          'source-branch': 'main', 'workflow-ref': 'main'})
        with self.assertRaisesRegex(ValueError, 'execute on main'):
            SOURCE.resolve(REPOSITORY, WORKFLOW, 'stable', 'refs/heads/develop', self.request)

    def test_retry_preserves_dispatch_commit_when_develop_head_moves(self):
        self.responses[f'compare/{WORKFLOW}...{DEVELOP}'] = {'status': 'ahead'}
        resolved = SOURCE.resolve(REPOSITORY, WORKFLOW, 'alpha', 'refs/heads/develop', self.request)
        record = SOURCE.receipt(REPOSITORY, 42, 'alpha', resolved)
        self.assertEqual(SOURCE.verify_receipt(record, self.request), resolved)
        with self.assertRaisesRegex(ValueError, 'exact dispatched workflow'):
            SOURCE.verify_receipt(dict(record, selected_source_commit=DEVELOP), self.request)
        self.responses[f'compare/{WORKFLOW}...{DEVELOP}'] = {'status': 'diverged'}
        with self.assertRaisesRegex(ValueError, 'reachable'):
            SOURCE.verify_receipt(record, self.request)

    def test_existing_stable_main_checkout_receipt_remains_verifiable(self):
        result = SOURCE.resolve(REPOSITORY, WORKFLOW, 'stable', 'refs/heads/main', self.request, selected=WORKFLOW)
        self.assertEqual(result['source-sha'], WORKFLOW)
        self.assertEqual(SOURCE.verify_receipt(SOURCE.receipt(REPOSITORY, 42, 'stable', result), self.request), result)

    def test_main_only_change_requires_exact_reviewed_file(self):
        repo = 'carmanspb/k2-unlocked'
        ci = '5' * 40
        self.responses['git/ref/heads/main']['object']['sha'] = ci
        self.responses[f'compare/{ci}...{ci}'] = {'status': 'identical'}
        self.responses[f'compare/{WORKFLOW}...{ci}'] = {'status': 'ahead', 'files': [
            {'filename': '.github/workflows/assemble-candidate.yml'}]}
        self.responses[f'commits/{ci}'] = {'parents': [{'sha': WORKFLOW}], 'commit': {'tree': {'sha': 'ci-tree'}}}
        self.responses[f'commits/{DEVELOP}'] = {'commit': {'tree': {'sha': 'ci-tree'}}}
        self.responses[f'commits/{ci}/pulls?per_page=100'] = [{
            'merged_at': '2026-12-07', 'merge_commit_sha': ci,
            'base': {'ref': 'main', 'repo': {'full_name': repo}},
            'head': {'ref': 'repo/ci-only-release-tooling', 'repo': {'full_name': repo}, 'sha': DEVELOP}}]
        self.pull['base']['repo']['full_name'] = repo
        self.pull['head']['repo']['full_name'] = repo
        request = lambda repository, endpoint: deepcopy(self.responses[endpoint])
        result = SOURCE.resolve(repo, ci, 'stable', 'refs/heads/main', request)
        self.assertEqual(result['source-sha'], PROMOTED)
        self.assertEqual(result['release-sha'], PROMOTED)
        self.assertEqual(SOURCE.verified_main_promotion(repo, ci, request), (WORKFLOW, PROMOTED))
        self.responses[f'commits/{DEVELOP}']['commit']['tree']['sha'] = 'different'
        with self.assertRaisesRegex(SOURCE.PromotionUnavailable, 'reviewed PR tree'):
            SOURCE.resolve(repo, ci, 'stable', 'refs/heads/main', request)
        self.responses[f'commits/{DEVELOP}']['commit']['tree']['sha'] = 'ci-tree'
        for fields in ([{'filename': 'printer.cfg'}], [{'filename': '.github/workflows/assemble-candidate.yml',
                        'previous_filename': 'printer.cfg'}], [{'filename': '.github/workflows/assemble-candidate.yml'}] * 300):
            self.responses[f'compare/{WORKFLOW}...{ci}']['files'] = fields
            with self.assertRaises(SOURCE.PromotionUnavailable):
                SOURCE.resolve(repo, ci, 'stable', 'refs/heads/main', request)


class SourceCheckpointTests(unittest.TestCase):
    def test_dispatch_channel_cannot_be_coerced(self):
        for channel in ('alpha', 'beta', 'stable'):
            SOURCE.verify_requested_channel({'inputs': {'channel': channel}}, channel)
        with self.assertRaisesRegex(ValueError, 'explicit workflow'):
            SOURCE.verify_requested_channel({'inputs': {'channel': 'alpha'}}, 'stable')
        with self.assertRaisesRegex(ValueError, 'explicit workflow'):
            SOURCE.verify_requested_channel({}, 'stable')

    def test_checkpoint_checksum_and_exact_run_are_bound(self):
        import hashlib
        import io
        import json
        import zipfile
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            archive.writestr('release-source.json', json.dumps({'test': 'receipt'}))
        body = data.getvalue()
        item = {'name': 'release-source', 'expired': False, 'id': 7,
                'workflow_run': {'id': 42, 'head_sha': WORKFLOW},
                'digest': 'sha256:' + hashlib.sha256(body).hexdigest()}
        request = lambda repository, endpoint: {'artifacts': [item]}
        self.assertEqual(SOURCE.restore_checkpoint(REPOSITORY, WORKFLOW, 42, request,
                                                  lambda endpoint: body), {'test': 'receipt'})
        self.assertEqual(SOURCE.restore_checkpoint(REPOSITORY, WORKFLOW, 42, request, lambda endpoint: body, with_id=True), ({'test': 'receipt'}, 7))
        with self.assertRaisesRegex(ValueError, 'checksum'):
            SOURCE.restore_checkpoint(REPOSITORY, WORKFLOW, 42, request, lambda endpoint: b'bad')
        item['workflow_run']['id'] = 43
        with self.assertRaisesRegex(ValueError, 'exact workflow'):
            SOURCE.restore_checkpoint(REPOSITORY, WORKFLOW, 42, request, lambda endpoint: body)
