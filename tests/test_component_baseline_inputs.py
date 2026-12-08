"""Reverify staged component bytes and scope privileged fallback reads."""

import copy
import hashlib
import io
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import tarfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SPEC = importlib.util.spec_from_file_location('component_baseline_inputs_test', ROOT / 'scripts/component_baseline_inputs.py')
LOCAL = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(LOCAL)
SPEC = importlib.util.spec_from_file_location('materialize_selected_test', ROOT / 'scripts/materialize_selected_components.py')
STAGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(STAGE)
NAME = 'k2-unlocked-camera'
PROJECT = {'repository': 'carmanspb/' + NAME, 'package': NAME, 'architecture': 'armv7'}
SOURCE = {'repository': PROJECT['repository'], 'source_commit': 'a' * 40, 'branch': 'develop',
          'workflow': '.github/workflows/prepare-release.yml', 'run_id': 1, 'artifact_id': 2,
          'sha256': 'b' * 64, 'fallback_release_tag': 'v1.0.0-alpha.1'}


def fixture(root):
    root.mkdir()
    payload = b'verified payload'
    entry = {'version': '1.0.0-alpha.1', 'release_tag': 'v1.0.0-alpha.1', 'source_commit': 'a' * 40,
             'sha256': hashlib.sha256(payload).hexdigest(), 'asset': 'payload.tar.gz', 'architecture': 'armv7'}
    manifest = {'schema_version': 1, 'source_commit': 'a' * 40, 'release_tag': 'v1.0.0-alpha.1', 'packages': {NAME: entry}}
    metadata = {'schema_version': 1, 'commit': 'a' * 40, 'repository': PROJECT['repository'],
                'release_tag': 'v1.0.0-alpha.1', 'requires': []}
    packages = LOCAL.validate_manifest(SOURCE, PROJECT, copy.deepcopy(manifest), metadata)
    (root / 'payload.tar.gz').write_bytes(payload)
    (root / 'component-manifest.json').write_text(json.dumps(manifest))
    (root / 'release-metadata.json').write_text(json.dumps(metadata))
    (root / 'candidate-inputs.json').write_text(json.dumps({'schema_version': 1, 'source': SOURCE, 'packages': packages, 'requires': []}))
    return packages


def previous_bundle(previous, root):
    previous['platform_version'] = previous['candidate_sources']['platform']['version'] = '0.9.0'
    index, public = b'old signed index', b'old signing public key'
    previous['index_sha256'] = hashlib.sha256(index).hexdigest()
    previous['signing_key_sha256'] = hashlib.sha256(public).hexdigest()
    contents = {'armv7/Packages.adb': index, 'keys/k2-unlocked.rsa.pub': public}
    for package, entry in previous['packages'].items():
        contents['armv7/' + entry['asset']] = package.encode()
        entry['sha256'] = hashlib.sha256(package.encode()).hexdigest()
    contents['manifest.json'] = json.dumps(previous).encode()
    bundle = root / 'previous.tar.gz'
    with tarfile.open(bundle, 'w:gz') as stream:
        for member, value in contents.items():
            info = tarfile.TarInfo(member)
            info.size = len(value)
            stream.addfile(info, io.BytesIO(value))
    return bundle


class ComponentBaselineInputTests(unittest.TestCase):
    def test_verified_staged_component_preserves_source_and_bytes_without_release_reads(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            expected = fixture(root / 'staged')
            actual, requires = LOCAL.load_staged_component(SOURCE, PROJECT, root / 'staged', root / 'ready')
            self.assertEqual(actual, expected)
            self.assertEqual(requires, [])
            self.assertEqual((root / 'ready/payload.tar.gz').read_bytes(), b'verified payload')

    def test_staged_payload_or_descriptor_changes_leave_no_ready_directory(self):
        for change in ('payload', 'descriptor'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                fixture(root / 'staged')
                source = dict(SOURCE)
                if change == 'payload':
                    (root / 'staged/payload.tar.gz').write_bytes(b'changed')
                else:
                    source['fallback_release_tag'] = 'v1.0.0-alpha.2'
                with self.assertRaises(ValueError):
                    LOCAL.load_staged_component(source, PROJECT, root / 'staged', root / 'ready')
                self.assertFalse((root / 'ready').exists())

    def test_probe_requests_privileged_access_only_for_expired_selected_sources(self):
        selection = {'schema_version': 1, 'components': {NAME: SOURCE}}
        with patch.object(STAGE, 'validate_source', side_effect=STAGE.CandidateUnavailable('Expired')):
            self.assertEqual(STAGE.probe(selection, {NAME: PROJECT}), [NAME])
        with patch.object(STAGE, 'validate_source'):
            self.assertEqual(STAGE.probe(selection, {NAME: PROJECT}), [])
        with patch.object(STAGE, 'validate_source', side_effect=ValueError('Untrusted workflow')), self.assertRaises(ValueError):
            STAGE.probe(selection, {NAME: PROJECT})

    def test_unconfigured_repository_cannot_expand_privileged_token_scope(self):
        selection = {'schema_version': 1, 'components': {NAME: {**SOURCE, 'repository': 'other/repository'}}}
        with self.assertRaisesRegex(ValueError, 'fallback selection'):
            STAGE.fallback_projects(selection, {NAME: PROJECT})

    def test_expired_component_and_services_stage_against_an_older_major_signed_snapshot(self):
        spec = importlib.util.spec_from_file_location('baseline_fixtures', ROOT / 'tests/test_component_baselines.py')
        data = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(data)
        import candidate_sources
        import materialize_component_baselines as materializer
        for services in (False, True):
            with self.subTest(services=services), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                source, project, previous, manifest, metadata, release = data.fixtures(services)
                name = project['repository'].split('/')[-1]
                previous['candidate_sources']['requires'].append({**previous['candidate_sources']['requires'][0], 'pull_request': 100})
                bundle = previous_bundle(previous, root)
                selection = {'schema_version': 1, 'components': {name: source},
                             'previous_feed': {'release_tag': 'platform-0.9.0-feed-1', 'sha256': STAGE.digest(bundle)}}
                run = {'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
                       'head_repository': {'full_name': source['repository']}, 'head_sha': source['source_commit'],
                       'head_branch': 'develop', 'path': source['workflow']}
                artifact = {'expired': True, 'workflow_run': {'id': source['run_id'], 'head_sha': source['source_commit']},
                            'digest': 'sha256:' + source['sha256']}
                def download(repo, selected, asset, folder, expected=None):
                    folder.mkdir(parents=True, exist_ok=True)
                    path = folder / asset
                    if asset.endswith('manifest.json'):
                        path.write_text(json.dumps(manifest))
                    elif asset == 'release-metadata.json':
                        path.write_text(json.dumps(metadata))
                    else:
                        package = asset.removesuffix('.tar.gz')
                        position = sorted(materializer.package_names(project)).index(package)
                        path.write_bytes(data.PAYLOAD + bytes([position]))
                    if expected:
                        self.assertEqual(STAGE.digest(path), expected)
                    return path
                ancestry = lambda repo, left, right: left == right or (right == 'a' * 40 and left in {'b' * 40, 'c' * 40})
                with patch.object(candidate_sources, 'github_json', side_effect=[run, artifact]), \
                        patch.object(materializer, 'releases', return_value=[release]), \
                        patch.object(materializer, 'download', side_effect=download), \
                        patch.object(materializer, 'release_source_contains', side_effect=ancestry), \
                        patch.object(candidate_sources, 'release_source_contains', side_effect=ancestry):
                    STAGE.materialize(selection, {name: project}, [name], bundle, root / 'staged')
                    packages, requires = LOCAL.load_staged_component(source, project, root / 'staged' / name, root / 'ready')
                    self.assertEqual(set(packages), materializer.package_names(project))
                    self.assertEqual(requires, previous['candidate_sources']['requires'])
                    self.assertEqual(LOCAL.staged_projects(root / 'staged'), {name})
                    self.assertTrue(all(entry['candidate_source'] == source for entry in packages.values()))
