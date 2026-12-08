"""Bind artifact discovery to effective successful jobs across workflow reruns."""

import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from candidate_artifacts import records, select_artifact

REPO = 'owner/component'
RUN = {'id': 12, 'run_attempt': 2, 'status': 'completed', 'conclusion': 'success',
       'head_repository': {'full_name': REPO}, 'head_sha': 'a' * 40}
JOB = {'run_id': 12, 'head_sha': 'a' * 40, 'name': 'prepare / Prepare component payload',
       'status': 'completed', 'conclusion': 'success',
       'started_at': '2026-12-07T02:00:00Z', 'completed_at': '2026-12-07T02:02:00Z'}


def artifact(number, time):
    return {'id': number, 'name': 'component-candidate', 'created_at': time, 'expired': False,
            'digest': 'sha256:' + 'b' * 64, 'workflow_run': {'id': 12, 'head_sha': 'a' * 40}}


class CandidateArtifactTests(unittest.TestCase):
    def select(self, artifacts, jobs=None, run=None):
        request = Mock(return_value={'jobs': jobs if jobs is not None else [JOB]})
        result = select_artifact(REPO, run or RUN, 'component-candidate', 'Prepare component payload',
                                 request=request, artifacts=artifacts)
        request.assert_called_once_with(REPO, 'actions/runs/12/attempts/2/jobs?per_page=100&page=1')
        return result

    def test_full_rerun_selects_new_emitting_interval_not_largest_id(self):
        old = artifact(999, '2026-12-07T01:01:00Z')
        new = artifact(20, '2026-12-07T02:01:00Z')
        self.assertEqual(self.select([old, new]), new)
        self.assertEqual(old['id'], 999)

    def test_failed_jobs_only_rerun_keeps_successful_inherited_job_artifact(self):
        inherited = dict(JOB, started_at='2026-12-07T01:00:00Z', completed_at='2026-12-07T01:02:00Z')
        old = artifact(10, '2026-12-07T01:01:00Z')
        unrelated = artifact(20, '2026-12-07T02:01:00Z')
        self.assertEqual(self.select([old, unrelated], [inherited]), old)

    def test_untrusted_or_failed_emitter_cannot_supply_an_artifact(self):
        for changes in ({'conclusion': 'failure'}, {'head_sha': 'c' * 40}, {'run_id': 99}, {'name': 'untrusted'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'emitting job'):
                self.select([artifact(20, '2026-12-07T02:01:00Z')], [dict(JOB, **changes)])

    def test_duplicate_or_outside_interval_artifacts_are_rejected(self):
        item = artifact(20, '2026-12-07T02:01:00Z')
        for items in ([item, dict(item, id=21)], [artifact(10, '2026-12-07T01:01:00Z')]):
            with self.subTest(items=items), self.assertRaisesRegex(ValueError, 'one exact artifact'):
                self.select(items)

    def test_selected_artifact_api_identity_and_checksum_are_mandatory(self):
        for changes in ({'expired': True}, {'digest': ''}, {'workflow_run': {'id': 99, 'head_sha': 'a' * 40}}):
            item = dict(artifact(20, '2026-12-07T02:01:00Z'), **changes)
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'run identity'):
                self.select([item])

    def test_mutually_exclusive_platform_emitting_jobs_are_explicit(self):
        request = Mock(return_value={'jobs': [dict(JOB, name='Attach unchanged verified Platform assets')]})
        item = artifact(20, '2026-12-07T02:01:00Z')
        self.assertEqual(select_artifact(REPO, RUN, item['name'],
            ('Build and verify artifacts', 'Attach unchanged verified Platform assets'),
            request=request, artifacts=[item]), item)

    def test_unverified_latest_run_is_rejected_before_enumeration(self):
        request = Mock()
        with self.assertRaisesRegex(ValueError, 'successful trusted run'):
            select_artifact(REPO, dict(RUN, conclusion='failure'), 'component-candidate', 'Prepare component payload', request=request)
        request.assert_not_called()

    def test_complete_enumeration_includes_later_pages(self):
        first = [{'id': i} for i in range(100)]
        request = Mock(side_effect=[{'total_count': 101, 'jobs': first}, {'total_count': 101, 'jobs': [{'id': 100}]}])
        self.assertEqual(len(records(REPO, 'endpoint', 'jobs', request)), 101)
        request.assert_called_with(REPO, 'endpoint?per_page=100&page=2')
