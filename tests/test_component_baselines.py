"""Recover only exact payload identities attested by a previous signed Feed."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SPEC = importlib.util.spec_from_file_location('component_baselines', ROOT / 'scripts/materialize_component_baselines.py')
BASE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BASE)
import candidate_sources

TAG = 'v1.0.0-alpha.1'
SOURCE = {'repository': 'carmanspb/k2-unlocked-example', 'branch': 'develop',
          'workflow': '.github/workflows/prepare-release.yml', 'source_commit': 'a' * 40,
          'run_id': 12, 'artifact_id': 34, 'sha256': '1' * 64, 'fallback_release_tag': TAG}
PROJECT = {'repository': SOURCE['repository'], 'package': 'k2-unlocked-example',
           'architecture': 'noarch', 'license': 'MIT'}
PAYLOAD = b'approved original component archive bytes'


def fixtures(services=False):
    source, project = copy.deepcopy(SOURCE), copy.deepcopy(PROJECT)
    if services:
        source['repository'] = 'carmanspb/k2-unlocked-platform-services'
        project = {'repository': source['repository'], 'services': ['k2-one', 'k2-two'],
                   'service_architectures': {'k2-two': 'noarch'}}
    names = sorted(BASE.package_names(project))
    project_name = project['repository'].split('/')[-1]
    entries, actual = {}, {}
    for index, name in enumerate(names):
        version = ['1.0.0-alpha.3', '2.0.0-beta.1'][index] if services else '1.0.0-alpha.1'
        original = ('b' if index == 0 else 'c') * 40
        entry = {'asset': name + '.tar.gz', 'sha256': hashlib.sha256(PAYLOAD + bytes([index])).hexdigest(),
                 'version': version, 'release_tag': 'v' + version,
                 'source_commit': original if services else source['source_commit'],
                 'repository': project['repository'], 'architecture': project.get('service_architectures', {}).get(name, project.get('architecture', 'armv7')),
                 'license': project.get('license', 'GPL-3.0-only'), 'candidate_source': {k: v for k, v in source.items() if k != 'fallback_release_tag'}}
        if not services:
            entry['build_source_commit'] = original
        entries[name] = entry
        durable = copy.deepcopy(entry)
        durable.pop('candidate_source')
        if not services:
            durable['source_commit'] = original
        actual[name] = durable
    requires = [{'consumer': project_name + ('/' + names[0] if services else ''),
                 'provider': 'k2-unlocked-platform', 'pull_request': 99}]
    collection = source['source_commit'] if services else 'b' * 40
    manifest = {'schema_version': 1, 'release_tag': TAG, 'source_commit': collection,
                'services' if services else 'packages': actual}
    metadata = {'schema_version': 1, 'repository': project['repository'], 'release_tag': TAG,
                'commit': collection, 'requires': requires}
    previous = {'schema_version': 1, 'signed': True, 'test_only': False, 'architecture': 'armv7',
                'platform_version': '1.0.0', 'platform_rootfs_sha256': 'f' * 64,
                'component_releases': {project_name: TAG}, 'candidate_sources': {
                    'schema_version': 1, 'platform': {'version': '1.0.0', 'source_commit': 'e' * 40,
                        'sha256': 'f' * 64}, 'packages': entries, 'requires': requires}, 'packages': {}}
    for name, entry in entries.items():
        version = BASE.apk_version(entry['version'])
        previous['packages'][name] = {'version': version + '-r0', 'asset': name + '.apk', 'sha256': 'd' * 64,
            'inputs': {'source_sha256': entry['sha256'], 'source_repository': entry['repository'],
                       'version': version, 'architecture': entry['architecture'], 'license': entry['license']}}
    assets = [{'name': 'services-manifest.json' if services else 'component-manifest.json'},
              {'name': 'release-metadata.json'}, *({'name': e['asset']} for e in actual.values())]
    release = {'id': 45, 'tag_name': TAG, 'draft': True, 'target_commitish': collection,
               'body': 'Original approved release notes', 'assets': assets}
    return source, project, previous, manifest, metadata, release


class ComponentBaselineTests(unittest.TestCase):
    def test_signed_model_baseline_keeps_original_draft_source(self):
        source, project, previous, manifest, metadata, release = fixtures()
        project['payload_paths'] = ['models/bed']
        name = project['package']
        source.update(branch='main', fallback_release_tag='v1.0.0')
        previous['component_releases'][name] = 'v1.0.0'
        entry = previous['candidate_sources']['packages'][name]
        entry['candidate_source']['branch'] = 'main'
        entry['source_commit'] = manifest['source_commit']
        for row in (entry, manifest['packages'][name]):
            row.update(version='1.0.0', release_tag='v1.0.0')
        previous['packages'][name]['inputs']['version'] = '1.0.0'
        previous['packages'][name]['version'] = '1.0.0-r0'
        manifest.update(repository=source['repository'], input_sha256='d' * 64)
        manifest['release_tag'] = metadata['release_tag'] = release['tag_name'] = 'v1.0.0'
        destination = self.root / 'model'
        comparison = {'status': 'ahead', 'files': [{'filename': 'models/other/tool.py'}]}
        with patch.object(BASE, 'exact_release', return_value=(release, manifest['source_commit'])), \
                patch.object(BASE, 'manifest_file', side_effect=[metadata, manifest]), \
                patch.object(BASE, 'download'), patch.object(candidate_sources, 'github_json', return_value=comparison):
            expected, _ = BASE.restore_release(source, project, previous, destination, {name: project})
            restored = json.loads((destination / 'component-manifest.json').read_text())
            requirements = json.loads((destination / 'release-metadata.json').read_text())
            self.assertEqual(restored['source_commit'], 'b' * 40)
            self.assertEqual(candidate_sources.validate_manifest(source, project, restored, requirements), expected)

    def test_configured_prefix_recovers_exact_numeric_payload_identity(self):
        source, project, previous, manifest, metadata, release = fixtures()
        tag = 'k2-v1.0.0-alpha.1'
        project['tag_prefix'] = 'k2-v'
        source['fallback_release_tag'] = tag
        previous['component_releases'][project['repository'].split('/')[-1]] = tag
        previous['candidate_sources']['packages']['k2-unlocked-example']['release_tag'] = tag
        manifest['release_tag'] = metadata['release_tag'] = release['tag_name'] = tag
        manifest['packages']['k2-unlocked-example']['release_tag'] = tag
        (packages, _), output, _ = self.recover((source, project, previous, manifest, metadata, release))
        self.assertEqual(packages['k2-unlocked-example']['version'], '1.0.0-alpha.1')
        self.assertEqual((output / 'k2-unlocked-example.tar.gz').read_bytes(), PAYLOAD + b'\0')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def recover(self, values=None, *, unavailable=True, error=None, mutate_payload=False):
        source, project, previous, manifest, metadata, release = values or fixtures()
        output = self.root / 'materialized'
        run = {'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
               'head_repository': {'full_name': source['repository']}, 'head_sha': source['source_commit'],
               'head_branch': 'develop', 'path': source['workflow']}
        record = {'expired': unavailable, 'workflow_run': {'id': source['run_id'], 'head_sha': source['source_commit']},
                  'digest': 'sha256:' + source['sha256']}
        def download(repo, selected, name, folder, expected=None):
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / name
            if name.endswith('manifest.json'):
                data = json.dumps(manifest if name != 'release-metadata.json' else metadata).encode()
            elif name == 'release-metadata.json':
                data = json.dumps(metadata).encode()
            else:
                names = sorted(BASE.package_names(project))
                data = PAYLOAD + bytes([names.index(name.removesuffix('.tar.gz'))])
                if mutate_payload: data += b'changed'
            path.write_bytes(data)
            if expected and BASE.digest(path) != expected:
                raise ValueError('Manifest checksum mismatch')
            return path
        # Permit normal ancestor payload history, without treating different
        # ordinary ancestors as equivalent original build commits.
        ancestry = lambda repo, left, right: left == right or (right == 'a' * 40 and left in {'b' * 40, 'c' * 40})
        calls = [run, error if error else record]
        with patch.object(candidate_sources, 'github_json', side_effect=calls), \
                patch.object(BASE, 'releases', return_value=[release]) as lookup, \
                patch.object(BASE, 'download', side_effect=download), \
                patch.object(BASE, 'release_source_contains', side_effect=ancestry):
            result = BASE.materialize_component(source, project, previous, output,
                projects={project['repository'].split('/')[-1]: project})
        return result, output, lookup

    def available_archive(self):
        source, project, previous, manifest, metadata, release = fixtures()
        manifest['source_commit'] = source['source_commit']
        manifest['packages'] = copy.deepcopy(previous['candidate_sources']['packages'])
        metadata['commit'] = source['source_commit']
        archive = self.root / 'available.zip'
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.writestr('component-manifest.json', json.dumps(manifest))
            bundle.writestr('release-metadata.json', json.dumps(metadata))
            bundle.writestr('release-notes.md', 'Original CI release notes')
            bundle.writestr('k2-unlocked-example.tar.gz', PAYLOAD + b'\0')
        source['sha256'] = BASE.digest(archive)
        return source, project, archive

    def test_signed_descriptor_identity_includes_the_selected_optional_attempt(self):
        original = BASE.descriptor_identity(SOURCE)
        pinned = BASE.descriptor_identity(dict(SOURCE, run_attempt=1))
        self.assertNotEqual(original, pinned)
        self.assertNotEqual(pinned, BASE.descriptor_identity(dict(SOURCE, run_attempt=2)))
        self.assertEqual(pinned['run_attempt'], 1)

    def test_available_ci_keeps_normal_source_contract_and_does_not_read_releases(self):
        source, project, archive = self.available_archive()
        with patch.object(BASE, 'download_candidate', return_value=archive), \
                patch.object(BASE, 'releases') as lookup:
            packages, requires = BASE.materialize_component(source, project, None, self.root / 'out')
        lookup.assert_not_called()
        self.assertEqual(packages['k2-unlocked-example']['candidate_source'], source)
        self.assertEqual((self.root / 'out/release-notes.md').read_text(), 'Original CI release notes')

    def test_corrupt_ci_bytes_or_metadata_never_trigger_fallback(self):
        source, project, archive = self.available_archive()
        for selected in (dict(source, sha256='9' * 64), source):
            if selected is source:
                with zipfile.ZipFile(archive, 'a') as bundle:
                    bundle.writestr('../unsafe', b'bad')
                selected['sha256'] = BASE.digest(archive)
            with patch.object(BASE, 'download_candidate', return_value=archive), \
                    patch.object(BASE, 'releases') as lookup, self.assertRaises(ValueError):
                BASE.materialize_component(selected, project, None, self.root / 'out')
            lookup.assert_not_called()
            self.assertFalse((self.root / 'out').exists())

    def test_legacy_promotion_identity_needs_verified_equivalence_both_directions(self):
        with patch.object(BASE, 'release_source_contains', side_effect=[True, False]):
            self.assertFalse(BASE.equivalent_source('owner/repo', 'a' * 40, 'b' * 40))
        with patch.object(BASE, 'release_source_contains', side_effect=[True, True]):
            self.assertTrue(BASE.equivalent_source('owner/repo', 'a' * 40, 'b' * 40))

    def test_expired_trusted_ci_recovers_draft_and_rebinds_only_attested_collection_identity(self):
        values = fixtures()
        (packages, requires), output, lookup = self.recover(values)
        expected = copy.deepcopy(values[2]['candidate_sources']['packages'])
        for entry in expected.values(): entry['candidate_source'] = values[0]
        self.assertEqual(packages, expected)
        self.assertEqual(requires, values[2]['candidate_sources']['requires'])
        self.assertEqual((output / 'k2-unlocked-example.tar.gz').read_bytes(), PAYLOAD + b'\0')
        manifest = json.loads((output / 'component-manifest.json').read_text())
        metadata = json.loads((output / 'release-metadata.json').read_text())
        self.assertEqual(manifest['source_commit'], SOURCE['source_commit'])
        self.assertEqual(manifest['packages']['k2-unlocked-example']['build_source_commit'], 'b' * 40)
        self.assertFalse(manifest['release_required'])
        self.assertEqual(metadata['commit'], SOURCE['source_commit'])
        self.assertEqual(metadata['source_metadata_commit'], 'b' * 40)
        self.assertEqual((output / 'release-notes.md').read_text(), 'Original approved release notes')
        checked = candidate_sources.validate_manifest(values[0], values[1], copy.deepcopy(manifest), metadata)
        self.assertEqual(checked, packages)
        lookup.assert_called_once_with(SOURCE['repository'])

    def test_platform_scoped_feed_can_restore_unchanged_component_payloads(self):
        values = fixtures()
        values[2].update(schema_version=2, repository_scope='platform', candidate_channel='alpha')
        (packages, _), _, _ = self.recover(values)
        self.assertIn('k2-unlocked-example', packages)

    def test_services_preserve_independent_versions_and_original_per_payload_sources(self):
        values = fixtures(services=True)
        (packages, requires), output, lookup = self.recover(values)
        expected = copy.deepcopy(values[2]['candidate_sources']['packages'])
        for entry in expected.values(): entry['candidate_source'] = values[0]
        self.assertEqual(packages, expected)
        self.assertEqual(packages['k2-one']['source_commit'], 'b' * 40)
        self.assertEqual(packages['k2-two']['source_commit'], 'c' * 40)
        self.assertEqual(packages['k2-one']['version'], '1.0.0-alpha.3')
        self.assertEqual(packages['k2-two']['version'], '2.0.0-beta.1')
        self.assertTrue((output / 'services-manifest.json').is_file())
        manifest = json.loads((output / 'services-manifest.json').read_text())
        metadata = json.loads((output / 'release-metadata.json').read_text())
        ancestry = lambda repo, left, right: left == right or (right == 'a' * 40 and left in {'b' * 40, 'c' * 40})
        with patch.object(candidate_sources, 'release_source_contains', side_effect=ancestry):
            checked = candidate_sources.validate_manifest(values[0], values[1], copy.deepcopy(manifest), metadata)
        self.assertEqual(checked, packages)

    def test_only_missing_or_expired_trusted_artifacts_enable_fallback(self):
        for status in (404, 410):
            error = subprocess.CalledProcessError(1, ['gh'], stderr=f'gh: missing (HTTP {status})')
            with self.subTest(status=status):
                self.recover(error=error)
                __import__('shutil').rmtree(self.root / 'materialized')
        error = subprocess.CalledProcessError(1, ['gh'], stderr='gh: forbidden (HTTP 403)')
        with patch.object(BASE, 'releases') as lookup, self.assertRaises(subprocess.CalledProcessError):
            self.recover(error=error)
        lookup.assert_not_called()
        self.assertFalse((self.root / 'materialized').exists())

    def test_untrusted_original_run_or_record_digest_never_falls_back(self):
        source, project, previous, *_ = fixtures()
        bad_run = {'status': 'completed', 'conclusion': 'failure', 'event': 'workflow_dispatch'}
        with patch.object(candidate_sources, 'github_json', return_value=bad_run), \
                patch.object(BASE, 'releases') as lookup, self.assertRaises(ValueError):
            BASE.materialize_component(source, project, previous, self.root / 'out', projects={})
        lookup.assert_not_called()
        run = {'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
               'head_repository': {'full_name': source['repository']}, 'head_sha': source['source_commit'],
               'head_branch': 'develop', 'path': source['workflow']}
        record = {'expired': True, 'workflow_run': {'id': source['run_id'], 'head_sha': source['source_commit']},
                  'digest': 'sha256:' + '9' * 64}
        with patch.object(candidate_sources, 'github_json', side_effect=[run, record]), \
                patch.object(BASE, 'releases') as lookup, self.assertRaisesRegex(ValueError, 'selected build'):
            BASE.materialize_component(source, project, previous, self.root / 'out', projects={})
        lookup.assert_not_called()

    def test_prior_signed_inventory_and_apk_inputs_are_mandatory(self):
        for mutate in [lambda p:p.update(signed=False), lambda p:p.update(test_only=True),
                       lambda p:p['candidate_sources']['packages'].clear(),
                       lambda p:p['packages']['k2-unlocked-example']['inputs'].update(source_sha256='0' * 64)]:
            values = fixtures()
            mutate(values[2])
            with self.subTest(mutate=mutate), self.assertRaises(ValueError): self.recover(values)
            self.assertFalse((self.root / 'materialized').exists())

    def test_exact_tag_and_original_descriptor_must_match_signed_feed(self):
        for mutate in [lambda v:v[0].update(fallback_release_tag='v9.0.0'),
                       lambda v:v[2]['candidate_sources']['packages']['k2-unlocked-example']['candidate_source'].update(run_id=999)]:
            values = fixtures()
            mutate(values)
            with self.assertRaisesRegex(ValueError, 'attested|attestation'): self.recover(values)
            self.assertFalse((self.root / 'materialized').exists())

    def test_version_payload_original_build_source_and_requirements_changes_fail(self):
        cases = [('version', lambda v:v[3]['packages']['k2-unlocked-example'].update(version='9.0.0')),
                 ('build source', lambda v:v[3]['packages']['k2-unlocked-example'].update(build_source_commit='c' * 40)),
                 ('source', lambda v:v[3]['packages']['k2-unlocked-example'].update(source_commit='c' * 40)),
                 ('requires', lambda v:v[4].update(requires=['malformed'])),
                 ('inventory', lambda v:v[3]['packages'].clear())]
        for name, mutate in cases:
            values = fixtures()
            mutate(values)
            with self.subTest(name=name), self.assertRaises(ValueError): self.recover(values)
            self.assertFalse((self.root / 'materialized').exists())
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'): self.recover(mutate_payload=True)
        self.assertFalse((self.root / 'materialized').exists())

    def test_metadata_only_approved_dependency_update_keeps_payload_and_old_requires_provenance(self):
        values = fixtures()
        values[4]['requires'] = []
        (packages, requires), output, lookup = self.recover(values)
        metadata = json.loads((output / 'release-metadata.json').read_text())
        self.assertEqual(requires, values[2]['candidate_sources']['requires'])
        self.assertEqual(metadata['requires'], requires)
        self.assertEqual(metadata['source_metadata_requires'], [])
        self.assertEqual(packages['k2-unlocked-example']['sha256'],
                         values[2]['candidate_sources']['packages']['k2-unlocked-example']['sha256'])
        self.assertEqual((output / 'k2-unlocked-example.tar.gz').read_bytes(), PAYLOAD + b'\0')

    def test_services_cannot_change_an_original_payload_source(self):
        values = fixtures(services=True)
        values[3]['services']['k2-one']['source_commit'] = 'c' * 40
        with self.assertRaisesRegex(ValueError, 'original build source|payload source changed'):
            self.recover(values)

    def test_missing_fallback_tag_retains_original_unavailable_error(self):
        values = fixtures()
        values[0].pop('fallback_release_tag')
        with self.assertRaises(candidate_sources.CandidateUnavailable):self.recover(values)


if __name__ == '__main__':
    unittest.main()
