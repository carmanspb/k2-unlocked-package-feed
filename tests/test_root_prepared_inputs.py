"""Root prepared-input transport uses only the fixed main proposer policy."""

import unittest
from unittest.mock import patch

from test_root_feed_relay import SOURCES, SOURCE, PROJECT, RUN, ARTIFACT

POLICY = SOURCES.ROOT_PREPARED_INPUTS
SOURCE = dict(SOURCE, workflow='.github/workflows/propose-release-candidate.yml')
RUN = dict(RUN, path=SOURCE['workflow'])
ARTIFACT = dict(ARTIFACT, name='candidate-assembly-inputs')


class RootPreparedInputsTests(unittest.TestCase):
    def test_exact_fixed_proposer_run_and_artifact_are_accepted(self):
        with patch.object(SOURCES, 'github_json', side_effect=[RUN, ARTIFACT]), \
                patch.object(SOURCES, 'stable_source') as normalize:
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY)
        normalize.assert_not_called()

    def test_repository_branch_workflow_and_source_are_fixed(self):
        for field, value in [('repository', 'other/root'), ('branch', 'develop'),
                             ('workflow', '.github/workflows/prepare-selected-release.yml'),
                             ('workflow_commit', 'c' * 40)]:
            source = dict(SOURCE, **{field: value})
            with self.subTest(field=field), patch.object(SOURCES, 'github_json') as request, \
                    self.assertRaises(ValueError):
                SOURCES.validate_source(source, {'repository': source['repository']}, control_policy=POLICY)
            request.assert_not_called()
        with self.assertRaises(ValueError):
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=SOURCES.ROOT_SIGNED_FEED_RELAY)

    def test_forged_run_or_unsuccessful_run_is_rejected(self):
        for field, value in [('id', 999), ('event', 'push'), ('head_sha', 'c' * 40),
                             ('head_repository', {'full_name': 'other/root'}),
                             ('head_branch', 'develop'), ('conclusion', 'failure'),
                             ('path', '.github/workflows/prepare-selected-release.yml')]:
            with self.subTest(field=field), \
                    patch.object(SOURCES, 'github_json', return_value=dict(RUN, **{field: value})), \
                    self.assertRaises(ValueError):
                SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=180)

    def test_artifact_name_id_owner_head_and_digest_are_checked(self):
        for field, value in [('id', 999), ('name', 'reused-signed-feed'),
                             ('digest', 'sha256:' + 'c' * 64),
                             ('workflow_run', {'id': 999, 'head_sha': 'a' * 40}),
                             ('workflow_run', {'id': 123, 'head_sha': 'c' * 40})]:
            with self.subTest(field=field), \
                    patch.object(SOURCES, 'github_json', side_effect=[RUN, dict(ARTIFACT, **{field: value})]), \
                    self.assertRaises(ValueError):
                SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY)

    def test_known_live_proposer_can_finish_within_the_same_bounded_wait(self):
        active = dict(RUN, status='in_progress', conclusion=None)
        with patch.object(SOURCES, 'github_json', side_effect=[active, RUN, ARTIFACT]), \
                patch.object(SOURCES.time, 'monotonic', side_effect=[0, 0, 5]), \
                patch.object(SOURCES.time, 'sleep') as sleep:
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=180)
        sleep.assert_called_once_with(5)
