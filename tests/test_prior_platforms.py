"""Prior draft Platform roots remain exact compatibility inputs."""

import hashlib
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import materialize_prior_platforms as prior


class PriorPlatformTests(unittest.TestCase):
    def test_previous_signed_feed_selects_other_bases_in_same_major(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = {'signed': True, 'platform_version': '0.1.1-alpha.1',
                        'platform_rootfs_sha256': 'a' * 64,
                        'compatible_platforms': {'0.1.0-alpha.1': 'b' * 64,
                                                 '0.1.1-alpha.1': 'a' * 64,
                                                 '0.1.0': 'c' * 64}}
            (root / 'manifest.json').write_text(json.dumps(manifest))
            bundle = root / 'feed.tar.gz'
            with tarfile.open(bundle, 'w:gz') as stream:
                stream.add(root / 'manifest.json', arcname='manifest.json')
            selection = {'platform': {'version': '0.1.1-alpha.1'},
                         'previous_feed': {'sha256': prior.digest(bundle)}}
            self.assertEqual(prior.prior_bases(selection, bundle), {'0.1.0-alpha.1': 'b' * 64, '0.1.0': 'c' * 64})
            for channel in ('alpha', 'beta'):
                selection['channel'] = channel
                self.assertEqual(prior.prior_bases(selection, bundle), {})
            selection.pop('channel')
            selection['platform']['version'] = '1.0.0-alpha.1'
            self.assertEqual(prior.prior_bases(selection, bundle), {})
            selection['previous_feed']['sha256'] = 'd' * 64
            with self.assertRaisesRegex(ValueError, 'differs from the approved'):
                prior.prior_bases(selection, bundle)

    def test_only_missing_drafts_need_privileged_reads(self):
        bases = {'2.0.1': 'a' * 64, '2.0.2': 'b' * 64}
        published = {'tag_name': 'v2.0.1', 'draft': False}
        draft = {'tag_name': 'v2.0.2', 'draft': True}
        with patch.object(prior, 'releases', return_value=[published, draft]):
            self.assertEqual(prior.unpublished_bases(bases), {'2.0.2': 'b' * 64})
            draft['draft'] = False
            self.assertEqual(prior.unpublished_bases(bases), {})

    def test_exact_untagged_draft_is_recovered_and_reverified(self):
        for version in ('0.1.0-alpha.1', '2.0.2'):
            with self.subTest(version=version):
                self.check_recovery(version)

    def check_recovery(self, version):
        source = 'a' * 40
        payload = b'previous Platform root'
        checksum = hashlib.sha256(payload).hexdigest()
        manifest = json.dumps({'schema': 1, 'platform_version': version,
                               'source_revision': source, 'files': {'rootfs.tar': checksum}}).encode()
        record = {'tag_name': 'v' + version, 'draft': True, 'prerelease': '-' in version,
                  'target_commitish': source, 'assets': [
                      {'name': 'distribution-assets.json', 'digest': 'sha256:' + hashlib.sha256(manifest).hexdigest()},
                      {'name': 'rootfs.tar', 'digest': 'sha256:' + checksum}]}

        def download(repo, release, name, folder, expected):
            self.assertEqual(release, record)
            data = manifest if name == 'distribution-assets.json' else payload
            self.assertEqual(hashlib.sha256(data).hexdigest(), expected)
            path = folder / name
            path.write_bytes(data)
            return path

        with tempfile.TemporaryDirectory() as directory, patch.object(prior, 'releases', return_value=[record]), \
                patch.object(prior, 'download', side_effect=download), patch.object(prior, 'release_commit') as tag:
            root = Path(directory)
            prior.materialize({version: checksum}, root)
            archive, commit = prior.staged_base(root, version, checksum)
            self.assertEqual(commit, source)
            self.assertEqual(archive.read_bytes(), payload)
            tag.assert_not_called()
            archive.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'differs from the approved'):
                prior.staged_base(root, version, checksum)

    def test_missing_draft_fails_without_discarding_previous_compatibility(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(prior, 'releases', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'requires its exact durable release'):
                prior.materialize({'0.1.0-alpha.1': 'a' * 64}, Path(directory))
