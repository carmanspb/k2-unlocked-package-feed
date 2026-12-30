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
        self.feed.publication_entries.side_effect = lambda _, channel: (
            {'0': self.entry} if channel == 'alpha' else {'1': dict(release_tag='beta-1')})
        self.feed.run.return_value = 'beta-1'

    def run_stage(self):
        with patch.dict('os.environ', ARTIFACT_TOKEN='test'), patch.object(pages.subprocess, 'run') as api:
            api.side_effect = lambda args, **kwargs: kwargs['stdout'].write(self.data)
            pages.stage(self.feed, Path('registry'), self.site)
            return api

    def test_only_missing_alpha_uses_candidate(self):
        staged = {}
        def record(registry, site, *, channel, candidate_bundles):
            staged[channel] = [bundle.read_bytes() for bundle in candidate_bundles.values()]
        self.feed.stage.side_effect = record
        api = self.run_stage()
        api.assert_called_once()
        self.assertEqual(api.call_args.args[0][-1], 'repos/owner/feed/actions/artifacts/42/zip')
        self.assertEqual(staged, {'alpha': [b'signed'], 'beta': []})
        self.assertEqual((self.site / 'CNAME').read_text(), 'dev.k2unlocked.org\n')
        self.assertTrue((self.site / '.nojekyll').is_file())

    def test_multiple_archived_artifacts_are_recovered_for_one_pages_deployment(self):
        old = {**self.entry, 'release_tag': 'alpha-4', 'sha256': 'b' * 64}
        self.feed.publication_entries.side_effect = lambda _, channel: (
            {'v1': old, 'v1.1.0-alpha.1': self.entry} if channel == 'alpha' else {})
        def recover(entry, directory, feed):
            bundle = directory / 'bundle'
            bundle.write_text(entry['release_tag'])
            return bundle
        with patch.object(pages, 'recover_bundle', side_effect=recover) as recovered:
            pages.stage(self.feed, Path('registry'), self.site)
        self.assertEqual(recovered.call_count, 2)
        self.assertEqual(set(self.feed.stage.call_args_list[0].kwargs['candidate_bundles']),
                         {old['sha256'], self.entry['sha256']})

    def test_existing_drafts_use_release_assets(self):
        self.feed.run.return_value += '\nalpha-5'
        self.run_stage().assert_not_called()
        self.assertEqual(self.feed.stage.call_count, 2)

    def test_existing_pages_workflow_signs_only_testing_channels(self):
        workflow = (Path(__file__).resolve().parents[1]
                    / '.github/workflows/development-pages.yml').read_text()
        trusted = workflow.split('      - name: Check out trusted distribution tooling', 1)[1]
        trusted = trusted.split('      - name: Read the reviewed development registry', 1)[0]
        self.assertIn('ref: main', trusted)
        self.assertIn('path: distribution', trusted)
        step = workflow.split('      - name: Stage signed testing firmware metadata', 1)[1]
        step = step.split('      - name: Read reviewed component drafts', 1)[0]
        self.assertIn('distribution/packaging/firmware_pages.py --site site --channel alpha --channel beta', step)
        self.assertIn('APK_SIGNING_PRIVATE_KEY: ${{ secrets.APK_SIGNING_PRIVATE_KEY }}', step)
        self.assertIn('GH_TOKEN: ${{ github.token }}', step)
        self.assertNotIn('steps.access.outputs.token', step)
        self.assertIn('test ! -e site/firmware/latest.json', step)
        self.assertIn('test ! -e site/firmware/latest.json.sig', step)
        self.assertIn('test ! -e site/apk', step)

    def test_wrong_artifact_or_bundle_stops_staging(self):
        for target in (self.entry['source'], self.entry):
            with self.subTest(target=target), patch.dict(target, sha256='0' * 64):
                with self.assertRaisesRegex(ValueError, 'checksum'):
                    self.run_stage()
                self.feed.stage.assert_not_called()
                (self.site / 'CNAME').unlink()
                (self.site / '.nojekyll').unlink()
                self.site.rmdir()
