"""Verify exact signed feed retrieval before read-only package preparation."""

import hashlib
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SPEC = importlib.util.spec_from_file_location('previous_feed_test', ROOT / 'scripts/read_previous_feed.py')
PREVIOUS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PREVIOUS)
BUNDLE = b'synthetic signed feed bundle'
SOURCE = {'repository': PREVIOUS.REPOSITORY, 'branch': 'main', 'workflow': '.github/workflows/prepare-release.yml',
          'source_commit': 'a' * 40, 'run_id': 10, 'artifact_id': 20, 'sha256': 'b' * 64}
SELECTION = {'source': SOURCE, 'sha256': hashlib.sha256(BUNDLE).hexdigest(), 'release_tag': 'platform-1.0.0-alpha.1-feed-2'}


class PreviousFeedTests(unittest.TestCase):
    def test_exact_ci_bundle_is_materialized_without_release_access(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / 'candidate.zip'
            with zipfile.ZipFile(archive, 'w') as stream:
                stream.writestr('apk-feed.tar.gz', BUNDLE)
            with patch.object(PREVIOUS, 'download_candidate', return_value=archive) as download, \
                    patch.object(PREVIOUS, 'from_release') as release:
                result = PREVIOUS.read_previous(SELECTION, root / 'selected/apk-feed.tar.gz')
                self.assertEqual(result.read_bytes(), BUNDLE)
                self.assertEqual(download.call_args.args[1], {'repository': PREVIOUS.REPOSITORY})
                release.assert_not_called()

    def test_expired_ci_falls_back_to_the_exact_draft_and_expected_source(self):
        draft = {'tag_name': SELECTION['release_tag'], 'draft': True, 'target_commitish': 'a' * 40}
        other = {'tag_name': 'platform-1.0.0-alpha.1-feed-3', 'draft': True, 'target_commitish': 'c' * 40}
        def download(repo, release, name, folder, expected):
            self.assertEqual(release, draft)
            self.assertEqual(expected, SELECTION['sha256'])
            folder.mkdir()
            path = folder / name
            path.write_bytes(BUNDLE)
            return path
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(PREVIOUS, 'from_candidate', side_effect=PREVIOUS.CandidateUnavailable('Expired')), \
                patch.object(PREVIOUS, 'releases', return_value=[other, draft]), \
                patch.object(PREVIOUS, 'download', side_effect=download):
            result = PREVIOUS.read_previous(SELECTION, Path(temp) / 'apk-feed.tar.gz')
            self.assertEqual(result.read_bytes(), BUNDLE)

    def test_untrusted_run_or_corrupt_ci_does_not_trigger_durable_fallback(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(PREVIOUS, 'from_candidate', side_effect=ValueError('Untrusted run')), \
                patch.object(PREVIOUS, 'from_release') as release:
            with self.assertRaisesRegex(ValueError, 'Untrusted run'):
                PREVIOUS.read_previous(SELECTION, Path(temp) / 'apk-feed.tar.gz')
            release.assert_not_called()

    def test_durable_draft_must_identify_the_selected_control_commit(self):
        wrong = {'tag_name': SELECTION['release_tag'], 'draft': True, 'target_commitish': 'main'}
        with tempfile.TemporaryDirectory() as temp, patch.object(PREVIOUS, 'releases', return_value=[wrong]), \
                patch.object(PREVIOUS, 'download') as download:
            with self.assertRaisesRegex(ValueError, 'control source'):
                PREVIOUS.from_release(SELECTION, Path(temp))
            download.assert_not_called()

    def test_changed_inner_ci_bundle_is_rejected_without_leaving_an_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / 'candidate.zip'
            with zipfile.ZipFile(archive, 'w') as stream:
                stream.writestr('apk-feed.tar.gz', b'changed bundle')
            with patch.object(PREVIOUS, 'download_candidate', return_value=archive), \
                    self.assertRaisesRegex(ValueError, 'checksum differs'):
                PREVIOUS.read_previous(SELECTION, root / 'selected/apk-feed.tar.gz')
            self.assertFalse((root / 'selected/apk-feed.tar.gz').exists())

    def test_only_missing_or_expired_artifacts_are_unavailable(self):
        import candidate_sources
        for status in (404, 410):
            error = subprocess.CalledProcessError(1, ['gh'], stderr=f'gh: Not Found (HTTP {status})')
            with self.subTest(status=status), patch.object(candidate_sources, 'github_json', side_effect=error), \
                    self.assertRaises(candidate_sources.CandidateUnavailable):
                candidate_sources.artifact_record(PREVIOUS.REPOSITORY, 20)
        error = subprocess.CalledProcessError(1, ['gh'], stderr='gh: Forbidden (HTTP 403)')
        with patch.object(candidate_sources, 'github_json', side_effect=error), \
                self.assertRaises(subprocess.CalledProcessError):
            candidate_sources.artifact_record(PREVIOUS.REPOSITORY, 20)
