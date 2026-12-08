"""Trust only the exact manually dispatched Root main signed-feed relay."""

import subprocess
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('root_relay_sources', ROOT / 'scripts/candidate_sources.py')
SOURCES = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SOURCES)
SOURCE = {'repository': 'carmanspb/k2-unlocked', 'branch': 'main',
          'workflow': '.github/workflows/prepare-selected-release.yml',
          'source_commit': 'a' * 40, 'workflow_commit': 'a' * 40,
          'run_id': 123, 'artifact_id': 456, 'sha256': 'b' * 64}
PROJECT = {'repository': SOURCE['repository']}
POLICY = SOURCES.ROOT_SIGNED_FEED_RELAY
RUN = {'id': 123, 'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
       'head_repository': {'full_name': SOURCE['repository']}, 'head_sha': 'a' * 40,
       'head_branch': 'main', 'path': SOURCE['workflow']}
ARTIFACT = {'id': 456, 'name': 'reused-signed-feed', 'expired': False,
            'workflow_run': {'id': 123, 'head_sha': 'a' * 40}, 'digest': 'sha256:' + SOURCE['sha256']}


class RootRelayTests(unittest.TestCase):
    def test_explicit_policy_accepts_exact_control_without_stable_normalization(self):
        with patch.object(SOURCES, 'github_json', side_effect=[RUN, ARTIFACT]), \
                patch.object(SOURCES, 'stable_source') as normalize:
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY)
        normalize.assert_not_called()

    def test_root_relay_does_not_gain_control_trust_by_default(self):
        with patch.object(SOURCES, 'github_json', return_value=RUN), \
                patch.object(SOURCES, 'stable_source', return_value='c' * 40) as normalize, \
                self.assertRaisesRegex(ValueError, 'verified promotion source'):
            SOURCES.validate_source(SOURCE, PROJECT)
        normalize.assert_called_once()

    def test_policy_rejects_wrong_repository_workflow_branch_or_source(self):
        for field, value in [('repository', 'other/k2-unlocked'), ('branch', 'develop'),
                             ('workflow', '.github/workflows/another.yml'),
                             ('workflow_commit', 'c' * 40)]:
            source = dict(SOURCE, **{field: value})
            with self.subTest(field=field), patch.object(SOURCES, 'github_json') as request, \
                    self.assertRaisesRegex(ValueError, 'exact trusted main control'):
                SOURCES.validate_source(source, {'repository': source['repository']}, control_policy=POLICY)
            request.assert_not_called()

    def test_known_control_identity_is_checked_before_any_wait(self):
        changes = [('id', 999), ('event', 'push'), ('head_sha', 'c' * 40),
                   ('head_branch', 'develop'), ('path', '.github/workflows/another.yml'),
                   ('head_repository', {'full_name': 'other/k2-unlocked'})]
        for field, value in changes:
            run = dict(RUN, status='in_progress', conclusion=None, **{field: value})
            with self.subTest(field=field), patch.object(SOURCES, 'github_json', return_value=run), \
                    patch.object(SOURCES.time, 'sleep') as sleep, \
                    self.assertRaisesRegex(ValueError, 'selected trusted control handle'):
                SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=180)
            sleep.assert_not_called()

    def test_failed_or_cancelled_run_is_rejected_without_waiting_or_artifact_lookup(self):
        for conclusion in ('failure', 'cancelled', 'timed_out', 'skipped'):
            with self.subTest(conclusion=conclusion), \
                    patch.object(SOURCES, 'github_json', return_value=dict(RUN, conclusion=conclusion)) as request, \
                    patch.object(SOURCES.time, 'sleep') as sleep, \
                    self.assertRaisesRegex(ValueError, 'successful trusted source'):
                SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=180)
            sleep.assert_not_called()
            self.assertEqual(request.call_count, 1)

    def test_live_known_control_can_finish_during_bounded_read_only_wait(self):
        active = dict(RUN, status='in_progress', conclusion=None)
        with patch.object(SOURCES, 'github_json', side_effect=[active, RUN, ARTIFACT]) as request, \
                patch.object(SOURCES.time, 'monotonic', side_effect=[0, 0, 5]), \
                patch.object(SOURCES.time, 'sleep') as sleep:
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=180)
        sleep.assert_called_once_with(5)
        self.assertEqual(request.call_args_list[0].args, (SOURCE['repository'], 'actions/runs/123'))
        self.assertEqual(request.call_args_list[1].args, (SOURCE['repository'], 'actions/runs/123'))
        self.assertEqual(request.call_args_list[2].args, (SOURCE['repository'], 'actions/artifacts/456'))
        self.assertEqual(request.call_args_list[0].kwargs, {'timeout': 180})
        self.assertEqual(request.call_args_list[1].kwargs, {'timeout': 175})

    def test_wait_is_bounded_and_does_not_fetch_an_unverified_artifact(self):
        active = dict(RUN, status='in_progress', conclusion=None)
        with patch.object(SOURCES, 'github_json', return_value=active) as request, \
                patch.object(SOURCES.time, 'monotonic', side_effect=[0, 0, 5, 180]), \
                patch.object(SOURCES.time, 'sleep') as sleep, \
                self.assertRaisesRegex(ValueError, 'allowed wait'):
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=180)
        sleep.assert_called_once_with(5)
        self.assertEqual(request.call_count, 2)

    def test_slow_control_api_is_bounded_without_durable_fallback(self):
        error = subprocess.TimeoutExpired(['gh', 'api'], 180)
        with patch.object(SOURCES, 'github_json', side_effect=error), \
                self.assertRaisesRegex(ValueError, 'API exceeded the allowed wait'):
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=180)

    def test_invalid_wait_bounds_and_unknown_policy_are_rejected(self):
        for timeout in (-1, 181, True, '180'):
            with self.subTest(timeout=timeout), self.assertRaisesRegex(ValueError, 'wait timeout'):
                SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY, wait_timeout=timeout)
        with self.assertRaisesRegex(ValueError, 'Unknown trusted control'):
            SOURCES.validate_source(SOURCE, PROJECT, control_policy='caller-supplied-repo')
        with self.assertRaisesRegex(ValueError, 'Only an explicit trusted Root'):
            SOURCES.validate_source(SOURCE, PROJECT, wait_timeout=5)

    def test_wrong_artifact_id_name_run_head_and_digest_are_rejected(self):
        changes = [('id', 999), ('name', 'other-artifact'), ('digest', 'sha256:' + 'c' * 64),
                   ('workflow_run', {'id': 999, 'head_sha': 'a' * 40}),
                   ('workflow_run', {'id': 123, 'head_sha': 'c' * 40})]
        for field, value in changes:
            with self.subTest(field=field), \
                    patch.object(SOURCES, 'github_json', side_effect=[RUN, dict(ARTIFACT, **{field: value})]), \
                    self.assertRaises(ValueError):
                SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY)

    def test_expired_artifact_keeps_the_existing_unavailable_signal(self):
        with patch.object(SOURCES, 'github_json', side_effect=[RUN, dict(ARTIFACT, expired=True)]), \
                self.assertRaises(SOURCES.CandidateUnavailable):
            SOURCES.validate_source(SOURCE, PROJECT, control_policy=POLICY)

    def test_download_forwards_policy_and_checks_actual_zip_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'relay.zip'
            payload = b'unchanged signed feed bytes'
            with zipfile.ZipFile(archive, 'w') as stream:
                stream.writestr('apk-feed.tar.gz', payload)
                stream.writestr('apk-feed.tar.gz.sha256', hashlib.sha256(payload).hexdigest())
            source = dict(SOURCE, sha256=SOURCES.digest(archive))
            record = dict(ARTIFACT, digest='sha256:' + source['sha256'])
            def transport(args, **kwargs):
                kwargs['stdout'].write(archive.read_bytes())
            target = Path(directory) / 'selected/relay.zip'
            with patch.object(SOURCES, 'github_json', side_effect=[RUN, record]), \
                    patch.object(SOURCES.subprocess, 'run', side_effect=transport):
                SOURCES.download_candidate(source, PROJECT, target, control_policy=POLICY, wait_timeout=180)
            self.assertEqual(target.read_bytes(), archive.read_bytes())
            source['sha256'] = 'd' * 64
            record['digest'] = 'sha256:' + source['sha256']
            target = Path(directory) / 'corrupt/relay.zip'
            with patch.object(SOURCES, 'github_json', side_effect=[RUN, record]), \
                    patch.object(SOURCES.subprocess, 'run', side_effect=transport), \
                    self.assertRaisesRegex(ValueError, 'Downloaded candidate artifact checksum'):
                SOURCES.download_candidate(source, PROJECT, target, control_policy=POLICY)
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
