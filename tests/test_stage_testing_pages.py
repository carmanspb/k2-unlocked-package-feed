"""Exercise the missing draft path without network access."""
import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import stage_testing_pages as pages


class TestingPages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name) / 'site'
        self.feed = Mock(FEED_REPOSITORY='owner/feed')
        self.feed.digest.side_effect = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w') as package:
            package.writestr('apk-feed.tar.gz', b'signed')
        self.data = archive.getvalue()
        self.entry = dict(release_tag='alpha-5', sha256=hashlib.sha256(b'signed').hexdigest(),
                          source=dict(repository='owner/feed', artifact_id=42,
                                      sha256=hashlib.sha256(self.data).hexdigest()))
        self.feed.channel_entries.side_effect = lambda _, channel: (
            {'0': self.entry} if channel == 'alpha' else {'1': dict(release_tag='beta-1')})
        self.feed.run.return_value = 'beta-1'

    def run_stage(self):
        with patch.dict('os.environ', ARTIFACT_TOKEN='test'), patch.object(pages.subprocess, 'run') as api:
            api.side_effect = lambda args, **kwargs: kwargs['stdout'].write(self.data)
            pages.stage(self.feed, Path('registry'), self.site)
            return api

    def test_only_missing_alpha_uses_candidate(self):
        staged = {}
        def record(registry, site, *, channel, candidate_bundle):
            staged[channel] = candidate_bundle.read_bytes() if candidate_bundle else None
        self.feed.stage.side_effect = record
        api = self.run_stage()
        api.assert_called_once()
        self.assertEqual(api.call_args.args[0][-1], 'repos/owner/feed/actions/artifacts/42/zip')
        self.assertEqual(staged, {'alpha': b'signed', 'beta': None})

    def test_existing_drafts_use_release_assets(self):
        self.feed.run.return_value += '\nalpha-5'
        self.run_stage().assert_not_called()
        self.assertEqual(self.feed.stage.call_count, 2)

    def test_wrong_artifact_or_bundle_stops_staging(self):
        for target in (self.entry['source'], self.entry):
            with self.subTest(target=target), patch.dict(target, sha256='0' * 64):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    self.run_stage()
                self.feed.stage.assert_not_called()
                self.site.rmdir()
