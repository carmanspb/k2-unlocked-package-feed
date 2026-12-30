"""Verify the shared assembly gate without publishing tags or releases."""

from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import assembly_gate as gate


class AssemblyPromotionTests(unittest.TestCase):
    def setUp(self):
        self.firmware = {'source_commit': 'a' * 40, 'branch': 'develop'}

    def approve(self, comparison):
        with (patch.object(gate.candidates, 'github_json', side_effect=[{'commit': {'sha': 'main'}}, comparison]),
              patch.object(gate.candidates, 'stable_source', return_value='promoted')):
            gate.verify_promotion(self.firmware, 'stable')

    def test_documentation_after_assembly_reuses_the_validated_firmware(self):
        self.approve({'status': 'ahead', 'files': [{'filename': 'README.md'},
                     {'filename': 'docs/release.md'}, {'filename': '.agents/checks.md'}]})

    def test_runtime_markdown_recipe_or_selection_changes_require_new_assembly(self):
        for path in ('runtime/prompt.md', 'packaging/assemble.py', 'config/release-candidate.json'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'inputs changed'):
                self.approve({'status': 'ahead', 'files': [{'filename': path}]})

    def test_renamed_runtime_input_cannot_hide_under_documentation(self):
        with self.assertRaisesRegex(ValueError, 'inputs changed'):
            self.approve({'status': 'ahead', 'files': [
                {'filename': 'docs/template.md', 'previous_filename': 'runtime/template.md'}]})

    def test_diverged_or_truncated_comparison_is_rejected(self):
        for comparison in ({'status': 'diverged', 'files': []},
                           {'status': 'ahead', 'files': [{'filename': 'docs/a.md'}] * 300}):
            with self.assertRaisesRegex(ValueError, 'promotion history'):
                self.approve(comparison)

    def test_retry_uses_the_verified_promotion_snapshot_after_main_advances(self):
        snapshot = 'e' * 40
        with (patch.object(gate.candidates, 'github_json', return_value={'status': 'ahead', 'files': []}) as request,
              patch.object(gate.candidates, 'stable_source', return_value='promoted') as source):
            gate.verify_promotion(self.firmware, 'stable', snapshot)
            source.assert_called_once_with(gate.DISTRIBUTION, snapshot)
            self.assertEqual(request.call_args.args[1], f"compare/{self.firmware['source_commit']}...promoted")
        with self.assertRaisesRegex(ValueError, 'snapshot SHA'):
            gate.verify_promotion(self.firmware, 'stable', 'main')

    def test_prereleases_require_develop_assembly(self):
        with self.assertRaisesRegex(ValueError, 'on develop'):
            gate.verify_promotion(dict(self.firmware, branch='main'), 'alpha')

    def test_source_descriptor_and_payload_identity_are_both_bound(self):
        source = {'artifact_id': 1, 'sha256': 'a' * 64}
        package = {'asset': 'payload.tar.gz', 'sha256': 'b' * 64, 'version': '1.2.3',
                   'release_tag': 'v1.2.3', 'source_commit': 'c' * 40}
        selection = {'components': {'camera': source}}
        feed = {'candidate_sources': {'packages': {'camera': dict(package, candidate_source=source)}}}
        gate.verify_package_sources(selection, feed, 'camera', {'camera': package})
        for field in ('candidate_source', 'sha256', 'version'):
            changed = deepcopy(feed)
            changed['candidate_sources']['packages']['camera'][field] = 'changed'
            with self.assertRaises(ValueError):
                gate.verify_package_sources(selection, changed, 'camera', {'camera': package})

    def test_signed_manifest_rejects_links_and_duplicates(self):
        for duplicate, link in ((True, False), (False, True)):
            with tempfile.TemporaryDirectory() as folder:
                bundle = Path(folder) / 'feed.tar.gz'
                with tarfile.open(bundle, 'w:gz') as archive:
                    for _ in range(2 if duplicate else 1):
                        info = tarfile.TarInfo('manifest.json')
                        if link:
                            info.type, info.linkname = tarfile.SYMTYPE, '../outside'
                            archive.addfile(info)
                        else:
                            info.size = 2
                            archive.addfile(info, io.BytesIO(b'{}'))
                with self.assertRaisesRegex(ValueError, 'unsafe signed feed manifest'):
                    gate.signed_manifest(bundle)

    def test_cross_channel_root_relay_is_bound_to_the_exact_root_request(self):
        source = {'repository': gate.DISTRIBUTION, 'run_id': 123, 'source_commit': 'a' * 40,
                  'workflow': gate.candidates.ROOT_RELAY_WORKFLOW}
        selection = {'release_feed': False, 'feed': {'source': source},
                     'orchestration': {'request_id': 123, 'workflow_commit': 'a' * 40}}
        repository, name, policy = gate.feed_transport(selection)
        self.assertEqual((repository, name), (gate.DISTRIBUTION, 'reused-signed-feed'))
        self.assertEqual(policy['control_policy'], gate.candidates.ROOT_SIGNED_FEED_RELAY)
        for changed in (dict(selection, release_feed=True), dict(selection, orchestration={'request_id': 124})):
            with self.assertRaisesRegex(ValueError, 'exact Root request relay'):
                gate.feed_transport(changed)

    def test_stable_relay_cannot_promote_prerelease_packages_or_platform(self):
        selected = {'channel': 'stable', 'platform': {'version': '1.2.3'}}
        manifest = {'packages': {'camera': {'version': '1.2.3-r0'}}}
        gate.verify_stable_inventory(selected, manifest)
        for version in ('1.2.3_alpha1-r0', '1.2.3-beta.1-r0', None):
            with self.assertRaisesRegex(ValueError, 'stable APK'):
                gate.verify_stable_inventory(selected, {'packages': {'camera': {'version': version}}})
        selected['platform']['version'] = '1.2.3-alpha.1'
        with self.assertRaisesRegex(ValueError, 'stable Platform'):
            gate.verify_stable_inventory(selected, manifest)


class ReleaseIdentityTests(unittest.TestCase):
    def setUp(self):
        self.firmware = {'source_commit': 'a' * 40, 'workflow_commit': 'b' * 40}
        self.selection = {'channel': 'stable', 'full_firmware': True,
                          'orchestration': {'request_id': 123, 'workflow_commit': 'e' * 40}}
        self.identity = {'schema_version': 1, 'repository': gate.DISTRIBUTION, 'channel': 'stable',
                         'source_commit': 'b' * 40, 'workflow_commit': 'b' * 40,
                         'candidate_sha256': 'c' * 64, 'request_id': 123,
                         'version': '1.2.3', 'tag': 'v1.2.3'}

    def verify(self, identity=None):
        gate.verify_identity(self.firmware, self.selection, self.identity if identity is None else identity, 'c' * 64)

    def test_exact_current_identity_allows_omitted_candidate_version(self):
        self.verify()

    def test_verification_only_receipt_cannot_enter_publication(self):
        for value in (True, False, None, 'true'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Verification-only assembly'):
                self.verify(dict(self.identity, verification_only=value))
        self.verify()

    def test_raw_candidate_hash_source_workflow_request_and_channel_are_bound(self):
        for field in ('schema_version', 'repository', 'channel', 'source_commit', 'workflow_commit',
                      'candidate_sha256', 'request_id'):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'exact assembled candidate'):
                self.verify(dict(self.identity, **{field: 'changed'}))

    def test_new_orchestration_requires_receipt_while_legacy_is_supported(self):
        with self.assertRaisesRegex(ValueError, 'requires an exact release identity'):
            gate.verify_identity(self.firmware, self.selection, None, 'c' * 64)
        gate.verify_identity(self.firmware, {'channel': 'stable', 'version': '1.2.3'}, None, 'c' * 64)

    def test_component_only_releases_do_not_allocate_firmware_versions(self):
        self.selection['full_firmware'] = False
        with self.assertRaisesRegex(ValueError, 'cannot allocate'):
            self.verify()
        self.verify(dict(self.identity, version=None, tag=None))

    def test_full_firmware_requires_matching_channel_tag_and_optional_assertion(self):
        for version, tag in [(None, None), ('1.2.3-alpha.1', 'v1.2.3-alpha.1'), ('1.2.3', 'v1.2.4')]:
            with self.assertRaises(ValueError):
                self.verify(dict(self.identity, version=version, tag=tag))
        self.selection['version'] = '1.2.4'
        with self.assertRaisesRegex(ValueError, 'assertion differs'):
            self.verify()

    def test_empty_or_malformed_coordinator_request_cannot_use_legacy_path(self):
        for request in ({}, {'request_id': ''}, {'request_id': True}, {'request_id': -1}, {'request_id': 123}):
            self.selection['orchestration'] = request
            with self.assertRaisesRegex(ValueError, 'Coordinated assembly requires'):
                gate.verify_identity(self.firmware, self.selection, None, 'c' * 64)


class ArtifactCheckpointTests(unittest.TestCase):
    def setUp(self):
        self.run = {'head_sha': 'a' * 40, 'head_branch': 'develop'}
        self.artifact = {'id': 8, 'name': 'firmware-candidate', 'digest': 'sha256:' + 'b' * 64,
                         'workflow_run': {'id': 7, 'head_sha': 'a' * 40}}

    def test_frozen_artifact_is_loaded_directly_after_another_attempt_uploads_same_name(self):
        with (patch.object(gate.candidates, 'github_json', return_value=self.run) as github,
              patch.object(gate.candidates, 'artifact_record', return_value=self.artifact) as artifact):
            source = gate.artifact_source(gate.DISTRIBUTION, 7, gate.ASSEMBLE, 'firmware-candidate', 8)
            self.assertEqual(source['artifact_id'], 8)
            github.assert_called_once_with(gate.DISTRIBUTION, 'actions/runs/7')
            artifact.assert_called_once_with(gate.DISTRIBUTION, 8)

    def test_frozen_artifact_cannot_cross_run_or_expected_name(self):
        for changed in (dict(self.artifact, name='other'), dict(self.artifact, workflow_run={'id': 99})):
            with (patch.object(gate.candidates, 'github_json', return_value=self.run),
                  patch.object(gate.candidates, 'artifact_record', return_value=changed),
                  self.assertRaisesRegex(ValueError, 'exactly one')):
                gate.artifact_source(gate.DISTRIBUTION, 7, gate.ASSEMBLE, 'firmware-candidate', 8)

    def test_unselected_duplicate_names_still_fail_closed(self):
        with (patch.object(gate.candidates, 'github_json', side_effect=[self.run, {'artifacts': [self.artifact, dict(self.artifact, id=9)]}]),
              self.assertRaisesRegex(ValueError, 'exactly one')):
            gate.artifact_source(gate.DISTRIBUTION, 7, gate.ASSEMBLE, 'firmware-candidate')


class AssemblyAttemptTests(unittest.TestCase):
    def test_new_selection_uses_successful_job_and_retains_attempt(self):
        run = {'id': 7, 'run_attempt': 2, 'head_branch': 'develop', 'head_sha': 'a' * 40}
        artifact = {'id': 8, 'digest': 'sha256:' + 'b' * 64}
        with (patch.object(gate.candidates, 'github_json', return_value=run),
              patch.object(gate, 'select_artifact', return_value=artifact) as select):
            source = gate.artifact_source(gate.DISTRIBUTION, 7, gate.ASSEMBLE, 'firmware-candidate')
            self.assertEqual(source['run_attempt'], 2)
            select.assert_called_once_with(gate.DISTRIBUTION, run, 'firmware-candidate',
                'Validate the selected feed and assemble requested firmware', request=gate.candidates.github_json)

    def test_saved_attempt_and_artifact_are_read_directly_after_a_later_failed_rerun(self):
        run = {'id': 7, 'run_attempt': 1, 'head_branch': 'develop', 'head_sha': 'a' * 40}
        artifact = {'id': 8, 'name': 'firmware-candidate', 'digest': 'sha256:' + 'b' * 64,
                    'workflow_run': {'id': 7}}
        with (patch.object(gate.candidates, 'github_json', return_value=run) as request,
              patch.object(gate.candidates, 'artifact_record', return_value=artifact),
              patch.object(gate, 'select_artifact') as select):
            source = gate.artifact_source(gate.DISTRIBUTION, 7, gate.ASSEMBLE, 'firmware-candidate', 8, 1)
            self.assertEqual((source['artifact_id'], source['run_attempt']), (8, 1))
            request.assert_called_once_with(gate.DISTRIBUTION, 'actions/runs/7/attempts/1')
            select.assert_not_called()

    def test_saved_id_cannot_silently_inherit_the_latest_attempt(self):
        run = {'id': 7, 'run_attempt': 2, 'head_branch': 'develop', 'head_sha': 'a' * 40}
        with (patch.object(gate.candidates, 'github_json', return_value=run),
              patch.object(gate.candidates, 'artifact_record') as lookup,
              self.assertRaisesRegex(ValueError, 'matching successful run attempt')):
            gate.artifact_source(gate.DISTRIBUTION, 7, gate.ASSEMBLE, 'firmware-candidate', 8)
        lookup.assert_not_called()


class MainAssemblyReceiptTests(unittest.TestCase):
    def test_new_main_receipt_binds_reviewed_develop_candidate_bytes(self):
        import base64
        import hashlib
        selection = {'schema_version': 1, 'channel': 'alpha', 'full_firmware': True,
                     'platform': {'source': {'source_commit': 'd' * 40}}}
        candidate_bytes = json.dumps(selection).encode()
        identity = {'schema_version': 1, 'repository': gate.DISTRIBUTION, 'channel': 'alpha',
                    'source_commit': 'a' * 40, 'source_branch': 'develop',
                    'workflow_commit': 'b' * 40, 'workflow_ref': 'main',
                    'request_id': None, 'version': '1.2.3-alpha.1', 'tag': 'v1.2.3-alpha.1',
                    'candidate_sha256': hashlib.sha256(candidate_bytes).hexdigest(),
                    'updater_source': 'd' * 40}
        transport = {'repository': gate.DISTRIBUTION, 'branch': 'main',
                     'source_commit': 'b' * 40, 'workflow_commit': 'b' * 40}
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'candidate.zip'
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('candidate-selection.json', candidate_bytes)
                archive.writestr('assembly-inputs.json', json.dumps({'schema': 2}))
                archive.writestr('release-identity.json', json.dumps(identity))
            def request(repository, endpoint):
                if endpoint.startswith('contents/'):
                    return {'encoding': 'base64', 'content': base64.b64encode(candidate_bytes).decode()}
                return {'commit': {'sha': 'c' * 40}}
            with (patch.object(gate, 'artifact_source', side_effect=lambda *args: dict(transport)),
                  patch.object(gate.candidates, 'validate_source'),
                  patch.object(gate.candidates, 'download_verified_bytes', return_value=path),
                  patch.object(gate.candidates, 'github_json', side_effect=request),
                  patch.object(gate.candidates, 'source_contains', return_value=True)):
                self.assertEqual(gate.read_receipt(1, Path(root))[0], selection)
            # The same authenticated archive cannot become publishable through
            # ordinary automatic selection or frozen manual retry coordinates.
            with zipfile.ZipFile(path, 'w') as archive:
                archive.writestr('candidate-selection.json', candidate_bytes)
                archive.writestr('assembly-inputs.json', json.dumps({'schema': 2}))
                archive.writestr('release-identity.json', json.dumps(dict(identity, verification_only=True)))
            with (patch.object(gate, 'artifact_source', side_effect=lambda *args: dict(transport)) as source,
                  patch.object(gate.candidates, 'validate_source'),
                  patch.object(gate.candidates, 'download_verified_bytes', return_value=path),
                  patch.object(gate.candidates, 'github_json', side_effect=request),
                  patch.object(gate.candidates, 'source_contains', return_value=True)):
                for artifact_id, attempt in ((None, None), (8, 1), (9, 2)):
                    with self.subTest(artifact_id=artifact_id, attempt=attempt), self.assertRaisesRegex(
                            ValueError, 'Verification-only assembly'):
                        gate.read_receipt(1, Path(root), artifact_id=artifact_id, run_attempt=attempt)
                    source.assert_called_with(gate.DISTRIBUTION, 1, gate.ASSEMBLE,
                                              'firmware-candidate', artifact_id, attempt)
            def wrong(repository, endpoint):
                if endpoint.startswith('contents/'):
                    return {'encoding': 'base64', 'content': base64.b64encode(b'other').decode()}
                return {'commit': {'sha': 'c' * 40}}
            with (patch.object(gate, 'artifact_source', side_effect=lambda *args: dict(transport)),
                  patch.object(gate.candidates, 'validate_source'),
                  patch.object(gate.candidates, 'download_verified_bytes', return_value=path),
                  patch.object(gate.candidates, 'github_json', side_effect=wrong),
                  patch.object(gate.candidates, 'source_contains', return_value=True),
                  self.assertRaisesRegex(ValueError, 'exact reviewed develop integration')):
                gate.read_receipt(1, Path(root))
