"""Exercise candidate identity, trusted transport, and payload byte reuse."""

import importlib.util
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from git_fixture_env import isolate_git_fixture
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('candidate', ROOT / '.github/actions/component-candidate/candidate.py')
candidate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate)


class CandidateTests(unittest.TestCase):
    def setUp(self):
        isolate_git_fixture(self)
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.previous = Path.cwd()
        import os
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.previous)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')
        self.write('.gitignore', 'artifact.zip\nrestored/\n')
        self.write('src/app.py', 'runtime')
        self.write('.github/workflows/prepare-release.yml', 'recipe')
        self.write('README.md', 'guide')
        self.commit()
        self.source = self.git('rev-parse', 'HEAD').strip()
        self.identity = candidate.fingerprint(self.source, 'v1.0.0', 'example', 'noarch')

    def git(self, *args):
        return subprocess.check_output(['git', *args], text=True, stderr=subprocess.DEVNULL)

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)

    def commit(self):
        self.git('add', '.')
        self.git('commit', '-qm', 'change')
        return self.git('rev-parse', 'HEAD').strip()

    def artifact(self, identity=None, payload=b'original payload', recorded_digest=None):
        entry = {'asset': 'component.tar.gz', 'sha256': recorded_digest or hashlib.sha256(payload).hexdigest(),
                 'architecture': 'noarch', 'build_source_commit': self.source,
                 'source_commit': self.source, 'release_tag': 'v1.0.0', 'version': '1.0.0'}
        manifest = {'schema_version': 1, 'input_sha256': identity or self.identity,
                    'source_commit': self.source, 'release_tag': 'v1.0.0', 'packages': {'example': entry}}
        archive = self.root / 'artifact.zip'
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.writestr('component-manifest.json', json.dumps(manifest))
            bundle.writestr('component.tar.gz', payload)
            bundle.writestr('release-metadata.json', json.dumps({'schema_version': 1,
                'repository': 'owner/repo', 'release_tag': 'v1.0.0', 'commit': self.source, 'requires': []}))
            bundle.writestr('release-notes.md', 'Previously approved notes')
        checksum = candidate.digest(archive)
        run = {'id': 123, 'head_sha': self.source}
        artifact = {'id': 456, 'digest': 'sha256:' + checksum,
                    'workflow_run': {'id': 123, 'head_sha': self.source}}
        return archive, run, artifact

    def restore(self, archive, run, artifact, source=None, identity=None):
        real_run = subprocess.run
        def transport(args, **kwargs):
            if args[0] == 'gh':
                kwargs['stdout'].write(archive.read_bytes())
                return subprocess.CompletedProcess(args, 0)
            return real_run(args, **kwargs)
        with patch.object(candidate.subprocess, 'run', side_effect=transport):
            return candidate.restore_artifact('owner/repo', source or self.source, run, artifact,
                'example', identity or self.identity, self.root / 'restored',
                lambda *args: {'status': 'identical'})

    def test_docs_do_not_change_inputs_but_nested_runtime_markdown_does(self):
        self.write('README.md', 'updated guide')
        self.write('docs/help.md', 'help')
        docs = self.commit()
        self.assertEqual(candidate.fingerprint(docs, 'v1.0.0', 'example', 'noarch'), self.identity)
        self.write('src/runtime.md', 'runtime instructions')
        runtime = self.commit()
        self.assertNotEqual(candidate.fingerprint(runtime, 'v1.0.0', 'example', 'noarch'), self.identity)

    def test_ci_and_test_only_changes_do_not_change_payload(self):
        for path in ('.github/workflows/prepare-release.yml', '.github/rulesets/main.json',
                     'tests/test_runtime.py', 'release-metadata.json'):
            self.write(path, 'non-payload change')
        self.assertEqual(candidate.fingerprint(self.commit(), 'v1.0.0', 'example', 'noarch'), self.identity)

    def test_print_watch_weights_and_notices_invalidate_reuse(self):
        def identity(source, model='failed-print'):
            return candidate.fingerprint(source, model + '-v1.0.0', 'k2-print-watch-model-' + model, 'noarch')

        original = identity(self.source)
        self.write('models/failed_print/README.md', 'documentation')
        self.assertEqual(identity(self.commit()), original)
        self.write('models/failed_print/model.onnx', 'model')
        model = identity(self.commit())
        self.assertNotEqual(model, original)
        self.write('models/failed_print/licenses/LICENSE.md', 'weights notice')
        notice = self.commit()
        self.assertNotEqual(identity(notice), model)
        self.assertEqual(identity(notice, 'bed-debris'), identity(self.source, 'bed-debris'))
        self.write('models/bed_debris/model.pt', 'other weights')
        self.assertEqual(identity(self.commit()), identity(notice))

    def test_packaged_root_markdown_changes_inputs(self):
        self.write('THIRD_PARTY_NOTICES.md', 'required payload notices')
        source = self.commit()
        self.assertNotEqual(candidate.fingerprint(source, 'v1.0.0', 'example', 'noarch'), self.identity)

    def test_recipe_version_architecture_and_modes_change_inputs(self):
        self.assertNotEqual(candidate.fingerprint(self.source, 'v1.0.1', 'example', 'noarch'), self.identity)
        self.assertNotEqual(candidate.fingerprint(self.source, 'v1.0.0', 'example', 'armv7'), self.identity)
        self.write('.github/actions/prepare-candidate-payload/action.yml', 'changed recipe')
        recipe = self.commit()
        self.assertNotEqual(candidate.fingerprint(recipe, 'v1.0.0', 'example', 'noarch'), self.identity)
        (self.root / 'src/app.py').chmod(0o755)
        executable = self.commit()
        self.assertNotEqual(candidate.fingerprint(executable, 'v1.0.0', 'example', 'noarch'),
                            candidate.fingerprint(recipe, 'v1.0.0', 'example', 'noarch'))

    def test_verified_doc_only_payload_is_reused_with_original_provenance(self):
        archive, run, artifact = self.artifact()
        self.write('README.md', 'new guide')
        source = self.commit()
        self.assertEqual(candidate.fingerprint(source, 'v1.0.0', 'example', 'noarch'), self.identity)
        provenance = self.restore(archive, run, artifact, source)
        self.assertEqual((self.root / 'restored/component.tar.gz').read_bytes(), b'original payload')
        self.assertEqual(provenance['build_source_commit'], self.source)
        self.assertEqual(provenance['reused_from']['artifact_id'], 456)
        candidate.finalize(self.root / 'restored', 'owner/repo', source, 'v1.0.0', 'example', 'noarch', self.identity, provenance)
        manifest = json.loads((self.root / 'restored/component-manifest.json').read_text())
        self.assertEqual(manifest['source_commit'], source)
        self.assertEqual(manifest['packages']['example']['source_commit'], source)
        self.assertEqual(manifest['packages']['example']['build_source_commit'], self.source)

    def test_transport_corruption_is_rejected(self):
        archive, run, artifact = self.artifact()
        artifact['digest'] = 'sha256:' + '0' * 64
        with self.assertRaisesRegex(ValueError, 'transport checksum'):
            self.restore(archive, run, artifact)

    def test_payload_corruption_is_rejected(self):
        archive, run, artifact = self.artifact(recorded_digest='0' * 64)
        with self.assertRaisesRegex(ValueError, 'payload checksum'):
            self.restore(archive, run, artifact)

    def test_artifact_from_another_run_is_rejected(self):
        archive, run, artifact = self.artifact()
        artifact['workflow_run']['head_sha'] = 'b' * 40
        with self.assertRaisesRegex(ValueError, 'association'):
            self.restore(archive, run, artifact)

    def test_mismatched_input_artifact_is_not_reused(self):
        archive, run, artifact = self.artifact(identity='0' * 64)
        self.assertIsNone(self.restore(archive, run, artifact))
        self.assertFalse((self.root / 'restored').exists())

    def test_claimed_fingerprint_must_match_actual_old_source_tree(self):
        self.write('src/app.py', 'different runtime')
        source = self.commit()
        identity = candidate.fingerprint(source, 'v1.0.0', 'example', 'noarch')
        archive, run, artifact = self.artifact(identity=identity)
        with self.assertRaisesRegex(ValueError, 'actual source tree'):
            self.restore(archive, run, artifact, source, identity)

    def test_unsafe_archive_members_are_rejected(self):
        archive, run, artifact = self.artifact()
        with zipfile.ZipFile(archive, 'a') as bundle:
            bundle.writestr('../escape', 'bad')
        with self.assertRaisesRegex(ValueError, 'Unsafe'):
            candidate.read_payload(archive, 'example', self.identity)

    def test_documentation_keeps_existing_alpha_without_a_stable_baseline(self):
        self.write('README.md', 'updated guide')
        source = self.commit()
        releases = [{'tag_name': 'v1.0.0-alpha.4', 'draft': True}]
        with patch.object(candidate, 'release_source', return_value=self.source):
            selected = candidate.unchanged_release('owner/repo', source, 'alpha', 'example', 'noarch',
                                                   lambda *args: releases)
        self.assertEqual(selected, 'v1.0.0-alpha.4')
        self.write('src/app.py', 'new runtime')
        source = self.commit()
        with patch.object(candidate, 'release_source', return_value=self.source):
            self.assertEqual(candidate.unchanged_release('owner/repo', source, 'alpha', 'example',
                'noarch', lambda *args: releases), '')

    def test_alpha_reuses_identical_beta_release_for_the_same_model(self):
        self.write('models/bed_debris/model', 'new debris model')
        source = self.commit()
        releases = [{'tag_name': 'failed-print-v1.0.1-beta.1', 'draft': False}]
        with patch.object(candidate, 'release_source', return_value=self.source):
            selected = candidate.unchanged_release(
                'owner/repo', source, 'alpha', 'k2-print-watch-model-failed-print',
                'noarch', lambda *args: releases, prefix='failed-print-v')
        self.assertEqual(selected, 'failed-print-v1.0.1-beta.1')

        self.write('models/failed_print/model', 'new failed-print model')
        changed = self.commit()
        with patch.object(candidate, 'release_source', return_value=self.source):
            selected = candidate.unchanged_release(
                'owner/repo', changed, 'alpha', 'k2-print-watch-model-failed-print',
                'noarch', lambda *args: releases, prefix='failed-print-v')
        self.assertEqual(selected, '')

    def test_alpha_prefers_existing_verified_alpha_to_beta_for_any_component(self):
        releases = [
            {'tag_name': 'v1.0.0-beta.1', 'draft': False},
            {'tag_name': 'v1.0.0-alpha.4', 'draft': False},
        ]
        with patch.object(candidate, 'release_source', return_value=self.source):
            selected = candidate.unchanged_release('owner/repo', self.source, 'alpha',
                'example', 'noarch', lambda *args: releases)
        self.assertEqual(selected, 'v1.0.0-alpha.4')

    def test_channels_do_not_share_prerelease_sequence_baselines(self):
        releases = [{'tag_name': 'v1.0.0-alpha.4', 'draft': True}]
        with patch.object(candidate, 'release_source', side_effect=AssertionError('wrong channel')):
            self.assertEqual(candidate.unchanged_release('owner/repo', self.source, 'beta', 'example',
                'noarch', lambda *args: releases), '')

    def test_published_exact_version_is_preferred_for_unchanged_source(self):
        archive, run, artifact = self.artifact()
        with zipfile.ZipFile(archive) as bundle:
            manifest = bundle.read('component-manifest.json')
            payload = bundle.read('component.tar.gz')
        self.git('tag', 'v1.0.0', self.source)
        self.write('README.md', 'updated guide')
        source = self.commit()
        release = {'draft': False, 'tag_name': 'v1.0.0', 'id': 77, 'assets': []}
        def download(repo, assets, name, destination):
            destination.write_bytes(manifest if name == 'component-manifest.json' else
                json.dumps({'schema_version': 1, 'repository': 'owner/repo', 'release_tag': 'v1.0.0',
                    'commit': self.source, 'requires': []}).encode() if name == 'release-metadata.json' else payload)
            return {'id': 88}
        with patch.object(candidate, 'release_asset', side_effect=download):
            result = candidate.restore_release('owner/repo', source, 'v1.0.0', 'example', 'noarch',
                self.identity, self.root / 'restored', lambda *args: release)
        self.assertEqual(result['reused_from']['release_id'], 77)
        self.assertEqual(result['expected_payload_sha256'], hashlib.sha256(payload).hexdigest())

    def test_untagged_alpha_draft_is_restored_from_release_listing(self):
        version = 'v1.0.0-alpha.1'
        identity = candidate.fingerprint(self.source, version, 'example', 'noarch')
        archive, _, _ = self.artifact()
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read('component-manifest.json'))
            payload = bundle.read('component.tar.gz')
        manifest['release_tag'] = version
        manifest['input_sha256'] = identity
        manifest['packages']['example']['release_tag'] = version
        release = {'draft': True, 'tag_name': version, 'id': 77, 'target_commitish': self.source,
                   'assets': [{'name': 'release-notes.md'}]}
        metadata = {'schema_version': 1, 'repository': 'owner/repo', 'release_tag': version,
                    'commit': self.source, 'requires': []}

        def request(repository, endpoint):
            if endpoint.startswith('releases/tags/'):
                raise subprocess.CalledProcessError(1, 'gh')
            return [release]

        def download(repo, assets, name, destination):
            content = {'component-manifest.json': json.dumps(manifest).encode(),
                       'release-metadata.json': json.dumps(metadata).encode(),
                       'release-notes.md': b'Original notes', 'component.tar.gz': payload}
            destination.write_bytes(content[name])
            return {'id': 88}

        with patch.object(candidate, 'release_asset', side_effect=download):
            provenance = candidate.restore_release('owner/repo', self.source, version, 'example',
                'noarch', identity, self.root / 'restored', request)
        self.assertEqual(provenance['release_notes'], 'Original notes')
        self.assertEqual((self.root / 'restored/component.tar.gz').read_bytes(), payload)

    def test_pending_draft_can_be_beyond_first_page(self):
        draft = {'tag_name': 'v1.0.0'}
        pages = iter([[{'tag_name': 'v2.0.0'}] * 100, [draft]])
        self.assertEqual(candidate.matching_releases('owner/repo', 'v1.0.0', lambda *_: next(pages)), [draft])

    def test_force_recovers_only_a_verified_pending_draft(self):
        args = ('owner/repo', self.source, 'v1.0.0', 'example', 'noarch',
                self.identity, self.root / 'restored')
        with patch.object(candidate, 'restore_release', return_value={'release_id': 77}) as restore:
            record = candidate.restore_selected(*args, changed=True, force=True, pending=True)
            restore.assert_called_once_with(*args, pending=True)
            self.assertTrue(candidate.reuse_payload(record, force=True, pending=True))
            self.assertFalse(candidate.reuse_payload(record, force=True, pending=False))
            self.assertIsNone(candidate.restore_selected(*args, changed=True, force=True))
            restore.side_effect = ValueError('source mismatch')
            with self.assertRaisesRegex(ValueError, 'source mismatch'):
                candidate.restore_selected(*args, changed=True, force=True, pending=True)
        with self.assertRaisesRegex(ValueError, 'verified provenance'):
            candidate.reuse_payload(None, force=True, pending=True)

    def test_pending_stable_draft_restores_exact_candidate_files(self):
        self.restore_pending(self.source, self.identity)

    def test_scoped_draft_survives_sibling_model_only(self):
        project = {'repository': 'owner/repo', 'package': 'example', 'architecture': 'noarch',
                   'payload_paths': ['src', '.github/actions/shared']}
        with patch.object(candidate, 'configured_projects', return_value={'example': project}):
            self.write('sibling/model.bin', 'changed')
            head = self.commit()
            identity = candidate.fingerprint(head, 'v1.0.0', 'example', 'noarch')
            self.restore_pending(head, identity)
            with self.assertRaisesRegex(ValueError, 'canonical tag history'):
                self.restore_pending(head, identity, target=head)
            self.write('.github/actions/shared/action.yml', 'changed')
            head = self.commit()
            with self.assertRaisesRegex(ValueError, 'inputs differ'):
                self.restore_pending(head, candidate.fingerprint(head, 'v1.0.0', 'example', 'noarch'))

    def restore_pending(self, head, identity, target=None):
        archive, _, _ = self.artifact(identity=candidate.fingerprint(self.source, 'v1.0.0', 'example', 'noarch'))
        with zipfile.ZipFile(archive) as bundle:
            contents = {name: bundle.read(name) for name in bundle.namelist()}
        manifest = json.loads(contents['component-manifest.json'])
        manifest['release_required'] = True
        contents['component-manifest.json'] = json.dumps(manifest).encode()
        release = {'draft': True, 'prerelease': False, 'tag_name': 'v1.0.0', 'id': 77,
                   'target_commitish': target or self.source, 'body': 'Owner edited notes',
                   'assets': [{'name': name, 'digest': 'sha256:' + hashlib.sha256(data).hexdigest()}
                              for name, data in contents.items() if name != 'release-notes.md']}
        def download(repo, assets, name, destination):
            destination.write_bytes(contents[name])
            return {'id': 88}
        with patch.object(candidate, 'release_asset', side_effect=download):
            candidate.restore_release('owner/repo', head, 'v1.0.0', 'example', 'noarch',
                                      identity, self.root / 'restored', lambda *args: release, pending=True)
        contents['release-notes.md'] = b'Owner edited notes'
        self.assertEqual({path.name: path.read_bytes() for path in (self.root / 'restored').iterdir()}, contents)

    def test_legacy_web_draft_reuses_payload_after_duplicate_zip_is_removed(self):
        repository = 'carmanspb/k2-unlocked-mainsail'
        archive, _, _ = self.artifact()
        with zipfile.ZipFile(archive) as bundle:
            contents = {name: bundle.read(name) for name in bundle.namelist()}
        manifest = json.loads(contents['component-manifest.json'])
        manifest.update(release_required=True, additional_assets={'mainsail.zip': hashlib.sha256(b'web').hexdigest()})
        contents['component-manifest.json'] = json.dumps(manifest).encode()
        metadata = json.loads(contents['release-metadata.json'])
        metadata['repository'] = repository
        contents['release-metadata.json'] = json.dumps(metadata).encode()
        release = {'draft': True, 'prerelease': False, 'tag_name': 'v1.0.0', 'id': 77,
                   'target_commitish': self.source, 'body': 'Edited notes',
                   'assets': [{'name': name, 'digest': 'sha256:' + hashlib.sha256(data).hexdigest()}
                              for name, data in contents.items() if name != 'release-notes.md']}
        def download(repo, assets, name, destination):
            destination.write_bytes(contents[name])
            return {'id': 88}
        with patch.object(candidate, 'release_asset', side_effect=download):
            provenance = candidate.restore_release(repository, self.source, 'v1.0.0', 'example', 'noarch',
                self.identity, self.root / 'restored', lambda *args: release, pending=True)
        self.assertEqual(provenance['expected_additional_assets'], {})
        self.assertFalse((self.root / 'restored/mainsail.zip').exists())
        self.assertEqual((self.root / 'restored/component-manifest.json').read_bytes(),
                         contents['component-manifest.json'])
        self.assertEqual((self.root / 'restored/component.tar.gz').read_bytes(), contents['component.tar.gz'])

    def test_finalize_removes_only_known_redundant_web_zip(self):
        for repo, duplicate in [('fluidd', 'fluidd.zip'), ('mainsail', 'mainsail.zip')]:
            with self.subTest(repo=repo):
                destination = self.root / repo
                destination.mkdir()
                (destination / 'component.tar.gz').write_bytes(b'payload')
                (destination / duplicate).write_bytes(b'duplicate')
                (destination / 'other.zip').write_bytes(b'other asset')
                provenance = {'expected_additional_assets': {
                    duplicate: hashlib.sha256(b'duplicate').hexdigest(),
                    'other.zip': hashlib.sha256(b'other asset').hexdigest()}}
                candidate.finalize(destination, 'carmanspb/k2-unlocked-' + repo, self.source,
                    'v1.0.0', 'example', 'noarch', self.identity, provenance)
                self.assertFalse((destination / duplicate).exists())
                self.assertTrue((destination / 'other.zip').exists())
                manifest = json.loads((destination / 'component-manifest.json').read_text())
                self.assertEqual(set(manifest['additional_assets']), {'other.zip'})

    def test_unchanged_source_fails_if_no_verified_payload_survives(self):
        with patch.object(candidate, 'restore_release', return_value=None), \
                patch.object(candidate, 'restore', return_value=None):
            with self.assertRaisesRegex(ValueError, 'prior verified payload'):
                candidate.restore_selected('owner/repo', self.source, 'v1.0.0', 'example', 'noarch',
                    self.identity, self.root / 'restored', False, False)
            self.assertIsNone(candidate.restore_selected('owner/repo', self.source, 'v1.0.0', 'example',
                'noarch', self.identity, self.root / 'restored', True, False))

    def test_forced_rebuild_keeps_and_checks_original_payload_checksum(self):
        destination = self.root / 'restored'
        destination.mkdir()
        (destination / 'component.tar.gz').write_bytes(b'original payload')
        with patch.object(candidate, 'restore_release', return_value={'build_source_commit': self.source}):
            provenance = candidate.restore_selected('owner/repo', self.source, 'v1.0.0', 'example',
                'noarch', self.identity, destination, False, True)
        self.assertFalse((destination / 'component.tar.gz').exists())
        (destination / 'component.tar.gz').write_bytes(b'different rebuild')
        with self.assertRaisesRegex(ValueError, 'Rebuilt bytes differ'):
            candidate.finalize(destination, 'owner/repo', self.source, 'v1.0.0', 'example', 'noarch',
                               self.identity, provenance, False)
        (destination / 'component.tar.gz').write_bytes(b'original payload')
        candidate.finalize(destination, 'owner/repo', self.source, 'v1.0.0', 'example', 'noarch',
                           self.identity, provenance, False)
        manifest = json.loads((destination / 'component-manifest.json').read_text())
        self.assertFalse(manifest['release_required'])

    def test_web_download_zip_survives_verified_payload_reuse(self):
        archive, run, artifact = self.artifact()
        web = b'web download zip bytes'
        with zipfile.ZipFile(archive) as bundle:
            manifest = json.loads(bundle.read('component-manifest.json'))
            payload = bundle.read('component.tar.gz')
        manifest['additional_assets'] = {'web.zip': hashlib.sha256(web).hexdigest()}
        with zipfile.ZipFile(archive, 'w') as bundle:
            bundle.writestr('component-manifest.json', json.dumps(manifest))
            bundle.writestr('component.tar.gz', payload)
            bundle.writestr('release-metadata.json', json.dumps({'schema_version': 1,
                'repository': 'owner/repo', 'release_tag': 'v1.0.0', 'commit': self.source, 'requires': []}))
            bundle.writestr('release-notes.md', 'Previously approved notes')
            bundle.writestr('web.zip', web)
        artifact['digest'] = 'sha256:' + candidate.digest(archive)
        self.restore(archive, run, artifact)
        self.assertEqual((self.root / 'restored/web.zip').read_bytes(), web)

    def test_same_run_reused_payload_transfer_keeps_checksum_expectation(self):
        archive, run, artifact = self.artifact()
        provenance = self.restore(archive, run, artifact)
        destination = self.root / 'restored'
        (destination / 'component.tar.gz').write_bytes(b'transfer corruption')
        with self.assertRaisesRegex(ValueError, 'Rebuilt bytes differ'):
            candidate.finalize(destination, 'owner/repo', self.source, 'v1.0.0', 'example', 'noarch',
                               self.identity, provenance)

    def test_existing_version_reuses_dependency_metadata_without_new_release_collection(self):
        archive, run, artifact = self.artifact()
        self.write('README.md', 'updated guide')
        source = self.commit()
        provenance = self.restore(archive, run, artifact, source)
        destination = self.root / 'restored'
        candidate.write_reused_metadata(destination, provenance['dependency_metadata'],
            provenance['release_notes'], 'owner/repo', source, 'v1.0.0')
        metadata = json.loads((destination / 'release-metadata.json').read_text())
        self.assertEqual(metadata['commit'], source)
        self.assertEqual(metadata['source_metadata_commit'], self.source)
        self.assertEqual(metadata['requires'], [])
        self.assertEqual((destination / 'release-notes.md').read_text(), 'Previously approved notes')

    def test_untrusted_runs_are_never_downloaded(self):
        runs = [{'status': 'completed', 'conclusion': 'success', 'event': 'pull_request',
                 'head_branch': 'develop', 'head_repository': {'full_name': 'owner/repo'},
                 'path': '.github/workflows/prepare-release.yml'}]
        calls = []
        def request(repo, endpoint):
            calls.append(endpoint)
            return {'workflow_runs': runs}
        self.assertIsNone(candidate.restore('owner/repo', self.source, 'example', self.identity,
                                            self.root / 'restored', request))
        self.assertEqual(len(calls), 1)


    def test_fork_manifest_separates_numeric_version_from_exact_release_tag(self):
        assets = self.root / 'release-assets'
        assets.mkdir()
        (assets / 'component.tar.gz').write_bytes(b'payload')
        candidate.finalize(assets, 'owner/repo', self.source, 'k2-v1.0.0-alpha.4',
            'example', 'noarch', self.identity, {}, prefix='k2-v')
        manifest = json.loads((assets / 'component-manifest.json').read_text())
        self.assertEqual(manifest['release_tag'], 'k2-v1.0.0-alpha.4')
        self.assertEqual(manifest['packages']['example']['version'], '1.0.0-alpha.4')

    def test_project_map_is_prefix_authority_and_rejects_identity_mismatch(self):
        self.assertEqual(candidate.configured_prefix('carmanspb/k2-unlocked-fluidd',
            'k2-unlocked-fluidd', 'noarch'), 'k2-v')
        self.assertEqual(candidate.configured_prefix('carmanspb/k2-unlocked-config',
            'k2-unlocked-config', 'noarch'), 'v')
        with self.assertRaises(ValueError):
            candidate.configured_prefix('carmanspb/k2-unlocked-fluidd', 'k2-unlocked-config', 'noarch')

    def test_fork_unchanged_selection_accepts_owned_legacy_release_history(self):
        releases = [{'tag_name': 'v1.0.0-alpha.4', 'draft': True}]
        with patch.object(candidate, 'release_source', return_value=self.source):
            selected = candidate.unchanged_release('owner/repo', self.source, 'alpha', 'example',
                'noarch', lambda *args: releases, prefix='k2-v')
        self.assertEqual(selected, 'v1.0.0-alpha.4')


if __name__ == '__main__':
    unittest.main()
