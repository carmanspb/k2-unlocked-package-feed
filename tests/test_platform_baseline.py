"""Recover complete Platform bytes only from exact approved durable identities."""

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import materialize_platform_baseline as PLATFORM
import materialize_selected_components as STAGE
import candidate_sources
import build_feed

SOURCE = {'repository': PLATFORM.REPOSITORY, 'branch': 'develop', 'workflow': '.github/workflows/prepare-release.yml',
          'source_commit': 'a' * 40, 'run_id': 12, 'artifact_id': 34, 'sha256': '1' * 64}
SELECTED = {'version': '1.0.0-alpha.1', 'source': SOURCE}


def fixtures():
    payloads = {'rootfs.tar': b'approved rootfs', 'kernel-bundle.tar': b'approved kernel',
                'platform-tools.tar': b'approved tools', 'kernel-test.py': b'checker',
                'kernel-test.zip': b'checker archive', 'kernel-test.zip.sha256': b'checker archive checksum'}
    payloads['kernel-test.zip.sha256'] = (hashlib.sha256(payloads['kernel-test.zip']).hexdigest() + '  kernel-test.zip\n').encode()
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in payloads.items()}
    manifest = {'schema': 1, 'platform_version': SELECTED['version'], 'source_revision': 'b' * 40,
                'files': {name: hashes[name] for name in PLATFORM.PAYLOADS},
                'compatibility_check': {'files': {'compatibility-check/artifacts/bundle/' + name: hashes[name]
                                                for name in hashes if name not in PLATFORM.PAYLOADS}}}
    payloads['distribution-assets.json'] = json.dumps(manifest).encode()
    release = {'id': 5, 'tag_name': 'v' + SELECTED['version'], 'draft': True, 'target_commitish': 'b' * 40,
               'assets': [{'name': name, 'digest': 'sha256:' + hashlib.sha256(data).hexdigest()} for name, data in payloads.items()]}
    authority = {'schema_version': 1, 'signed': True, 'test_only': False, 'architecture': 'armv7',
                 'platform_version': SELECTED['version'], 'platform_rootfs_sha256': hashes['rootfs.tar'],
                 'candidate_sources': {'platform': {'version': SELECTED['version'], 'source_commit': SOURCE['source_commit'],
                                                   'sha256': hashes['rootfs.tar']}}}
    return payloads, manifest, release, authority


class PlatformBaselineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def restore(self, values=None):
        payloads, manifest, release, authority = values or fixtures()
        def download(repo, selected, name, destination, expected):
            self.assertEqual(repo, PLATFORM.REPOSITORY)
            self.assertEqual(selected['tag_name'], release['tag_name'])
            target = destination / name
            target.write_bytes(payloads[name])
            if PLATFORM.digest(target) != expected:
                raise ValueError('API checksum mismatch')
            return target
        output = self.root / 'restored'
        with patch.object(PLATFORM, 'download_candidate', side_effect=candidate_sources.CandidateUnavailable('expired')), \
                patch.object(PLATFORM, 'releases', return_value=[release]) as lookup, \
                patch.object(PLATFORM, 'download', side_effect=download), \
                patch.object(PLATFORM, 'release_source_contains', return_value=True):
            result = PLATFORM.materialize_platform(SELECTED, authority, output)
        return result, output, lookup

    def test_expired_ci_restores_full_exact_draft_and_retains_original_manifest(self):
        manifest, folder, lookup = self.restore()
        expected, original, _, authority = fixtures()
        for name, data in expected.items():
            if name != 'distribution-assets.json': self.assertEqual((folder / name).read_bytes(), data)
        self.assertEqual(manifest['source_revision'], SOURCE['source_commit'])
        self.assertFalse(manifest['release_required'])
        self.assertEqual(manifest['durable_source']['source_revision'], 'b' * 40)
        sidecar = json.loads((folder / PLATFORM.SIDECAR).read_text())
        self.assertEqual(sidecar['source_manifest'], original)
        copied = self.root / 'readonly'
        self.assertEqual(PLATFORM.load_staged_platform(SELECTED, folder, copied, approved_signed_manifest=authority), manifest)
        self.assertEqual((copied / 'kernel-bundle.tar').read_bytes(), b'approved kernel')
        lookup.assert_called_once_with(PLATFORM.REPOSITORY)

    def test_platform_scoped_feed_can_restore_exact_previous_platform_assets(self):
        values = fixtures()
        values[3].update(schema_version=2, repository_scope='platform', candidate_channel='alpha')
        _, folder, _ = self.restore(values)
        self.assertTrue((folder / 'rootfs.tar').is_file())

    def test_ci_is_preferred_and_preserves_full_assets_without_release_lookup(self):
        payloads, manifest, _, authority = fixtures()
        manifest['source_revision'] = SOURCE['source_commit']
        payloads['distribution-assets.json'] = json.dumps(manifest).encode()
        archive = self.root / 'candidate.zip'
        with zipfile.ZipFile(archive, 'w') as stream:
            for name, data in payloads.items(): stream.writestr(name, data)
        with patch.object(PLATFORM, 'download_candidate', return_value=archive), patch.object(PLATFORM, 'releases') as releases:
            PLATFORM.materialize_platform(SELECTED, authority, self.root / 'available')
        releases.assert_not_called()
        self.assertEqual((self.root / 'available/platform-tools.tar').read_bytes(), b'approved tools')

    def test_corrupt_or_forbidden_ci_never_enables_durable_fallback(self):
        for error in [ValueError('corrupt'), subprocess.CalledProcessError(1, ['gh'], stderr='HTTP 403')]:
            with self.subTest(error=error), patch.object(PLATFORM, 'download_candidate', side_effect=error), \
                    patch.object(PLATFORM, 'releases') as releases, self.assertRaises(type(error)):
                PLATFORM.materialize_platform(SELECTED, fixtures()[3], self.root / 'out')
            releases.assert_not_called()
            self.assertFalse((self.root / 'out').exists())

    def test_missing_or_changed_signed_authority_rejects_before_release_lookup(self):
        for mutate in [lambda x:x.update(signed=False), lambda x:x.update(platform_version='9.0.0'),
                       lambda x:x['candidate_sources']['platform'].update(source_commit='c' * 40),
                       lambda x:x.update(platform_rootfs_sha256='0' * 64)]:
            authority = fixtures()[3]
            mutate(authority)
            with self.subTest(mutate=mutate), patch.object(PLATFORM, 'download_candidate', side_effect=candidate_sources.CandidateUnavailable()), \
                    patch.object(PLATFORM, 'releases') as releases, self.assertRaises(ValueError):
                PLATFORM.materialize_platform(SELECTED, authority, self.root / 'out')
            releases.assert_not_called()
            self.assertFalse((self.root / 'out').exists())

    def test_every_durable_asset_requires_api_digest_and_manifest_payload_checksum(self):
        values = list(fixtures())
        values[2]['assets'][0]['digest'] = 'sha256:' + '0' * 64
        with self.assertRaisesRegex(ValueError, 'API checksum'): self.restore(values)
        values = list(fixtures())
        values[1]['files']['kernel-bundle.tar'] = '0' * 64
        values[0]['distribution-assets.json'] = json.dumps(values[1]).encode()
        for asset in values[2]['assets']:
            if asset['name'] == 'distribution-assets.json': asset['digest'] = 'sha256:' + hashlib.sha256(values[0][asset['name']]).hexdigest()
        with self.assertRaisesRegex(ValueError, 'full distribution manifest'): self.restore(values)
        self.assertFalse((self.root / 'restored').exists())

    def test_compatibility_zip_checksum_must_match_even_when_api_and_manifest_agree(self):
        payloads, manifest, release, authority = fixtures()
        payloads['kernel-test.zip.sha256'] = ('0' * 64 + '  kernel-test.zip\n').encode()
        key = next(name for name in manifest['compatibility_check']['files'] if name.endswith('/kernel-test.zip.sha256'))
        manifest['compatibility_check']['files'][key] = hashlib.sha256(payloads['kernel-test.zip.sha256']).hexdigest()
        payloads['distribution-assets.json'] = json.dumps(manifest).encode()
        for asset in release['assets']:
            asset['digest'] = 'sha256:' + hashlib.sha256(payloads[asset['name']]).hexdigest()
        with self.assertRaisesRegex(ValueError, 'compatibility archive checksum'):
            self.restore((payloads, manifest, release, authority))
        self.assertFalse((self.root / 'restored').exists())

    def test_durable_tag_source_and_inventory_cannot_drift(self):
        for mutate in [lambda r:r.update(target_commitish='develop'),
                       lambda r:r.update(tag_name='v9.0.0'),
                       lambda r:r['assets'].append(dict(r['assets'][0]))]:
            values = list(fixtures())
            mutate(values[2])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError): self.restore(values)
        payloads, manifest, release, authority = fixtures()
        with patch.object(PLATFORM, 'download_candidate', side_effect=candidate_sources.CandidateUnavailable()), \
                patch.object(PLATFORM, 'releases', return_value=[release]), \
                patch.object(PLATFORM, 'release_source_contains', return_value=False), self.assertRaisesRegex(ValueError, 'source history'):
            PLATFORM.materialize_platform(SELECTED, authority, self.root / 'out')

    def test_staged_bytes_descriptor_and_authority_are_reverified_before_copy(self):
        _, folder, _ = self.restore()
        authority = fixtures()[3]
        with self.assertRaisesRegex(ValueError, 'exact selected descriptor'):
            PLATFORM.load_staged_platform(dict(SELECTED, source=dict(SOURCE, run_id=99)), folder, self.root / 'out')
        changed = copy.deepcopy(authority)
        changed['platform_rootfs_sha256'] = changed['candidate_sources']['platform']['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'Feed authority'):
            PLATFORM.load_staged_platform(SELECTED, folder, self.root / 'out', approved_signed_manifest=changed)
        (folder / 'kernel-bundle.tar').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'checksum'):
            PLATFORM.load_staged_platform(SELECTED, folder, self.root / 'out')
        self.assertFalse((self.root / 'out').exists())

    def test_feed_source_collection_uses_staged_platform_without_ci_reads(self):
        _, folder, _ = self.restore()
        staged = self.root / 'materialized'
        staged.mkdir()
        folder.rename(staged / 'platform')
        (staged / 'index.json').write_text(json.dumps({'schema_version': 1, 'projects': [], 'platform': True}))
        with patch.object(candidate_sources, 'download_candidate') as download:
            _, source, rootfs = build_feed.candidate_platform({'channel': 'alpha', 'platform': SELECTED}, self.root / 'work', staged)
        download.assert_not_called()
        self.assertEqual(source, SOURCE['source_commit'])
        self.assertEqual(rootfs.read_bytes(), b'approved rootfs')

    def test_shared_staging_keeps_component_index_schema_and_rechecks_signed_bundle_hash(self):
        bundle = self.root / 'previous-feed.tar.gz'
        bundle.write_bytes(b'exact reviewed signed Feed bytes')
        selection = {'schema_version': 1, 'components': {}, 'platform': SELECTED,
                     'previous_feed': {'sha256': PLATFORM.digest(bundle)}}
        authority = fixtures()[3]
        def materialize(selected, approved, folder):
            self.assertEqual(selected, SELECTED)
            self.assertEqual(approved, authority)
            folder.mkdir()
        with patch.object(STAGE, 'signed_manifest', return_value=authority), \
                patch.object(PLATFORM, 'materialize_platform', side_effect=materialize):
            STAGE.materialize(selection, {}, [STAGE.PLATFORM], bundle, self.root / 'materialized')
        self.assertEqual(json.loads((self.root / 'materialized/index.json').read_text()),
                         {'schema_version': 1, 'projects': [], 'platform': True})
        selection['previous_feed']['sha256'] = '0' * 64
        with patch.object(PLATFORM, 'materialize_platform') as recover, self.assertRaisesRegex(ValueError, 'exact prior signed Feed'):
            STAGE.materialize(selection, {}, [STAGE.PLATFORM], bundle, self.root / 'rejected')
        recover.assert_not_called()

    def test_probe_limits_privileged_scope_to_an_expired_configured_platform(self):
        selection = {'schema_version': 1, 'components': {}, 'platform': SELECTED, 'previous_feed': {'sha256': 'f' * 64}}
        with patch.object(STAGE, 'validate_source', side_effect=candidate_sources.CandidateUnavailable()):
            self.assertEqual(STAGE.probe(selection, {}), [STAGE.PLATFORM])
        self.assertEqual(STAGE.repository_names(selection, {}, [STAGE.PLATFORM]), ['k2-unlocked-platform'])
        selection['platform'] = dict(SELECTED, source=dict(SOURCE, repository='owner/unconfigured'))
        with self.assertRaisesRegex(ValueError, 'configured repository'): STAGE.platform_source(selection)
