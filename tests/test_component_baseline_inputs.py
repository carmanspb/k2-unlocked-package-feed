"""Reverify staged component bytes and scope privileged fallback reads."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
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
