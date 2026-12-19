"""Exercise release provenance, package matching and signed index binding."""

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import package_notes as notes


class PackageNotesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.root / 'component' / 'models'
        self.folder.mkdir(parents=True)
        self.projects = {'models': {'repository': 'owner/models', 'package': 'model-a'}}
        self.package = {'source_repository': 'owner/models', 'source_release': 'a-v1.0.0',
                        'source_commit': 'a' * 40, 'version': '1.0.0_beta1-r2', 'sha256': 'b' * 64}
        self.manifest = {'packages': {'model-a': self.package}, 'index_sha256': 'c' * 64,
                         'component_releases': {'models': 'a-v1.0.0'}}

    def test_from_selected_component_to_apk(self):
        (self.folder / 'release-notes.md').write_text(
            '## Highlights\nSee [details](https://example.com)\n## Fixes\n- **Fixed** display\n---\nFull Changelog')
        data = notes.encode(self.manifest, notes.collect(self.root, self.manifest, self.projects, None))
        self.assertEqual(json.loads(data), {'index_sha256': 'c' * 64, 'packages': [
            {'name': 'model-a', 'version': '1.0.0_beta1-r2', 'notes': 'See details\nFixed display'}]})
        self.package['source_release'] = 'another-tag'
        self.assertEqual(notes.collect(self.root, self.manifest, self.projects, None), {})

    def test_service_scope_and_ambiguity(self):
        titles = [['fix: Connect', 'net'], ['feat(system): Restart', 'sys'],
                  ['fix: Duplicate', 'sys'], ['fix: Duplicate', 'net']]
        selected = {'k2-network': 'a' * 40, 'k2-system': 'b' * 40}
        with patch.object(notes, 'rows', side_effect=[list(map(json.dumps, titles)), ['net'], ['sys']]) as api:
            result = notes.service_notes('owner/services', selected, ['Connect', 'Restart', 'Duplicate', 'Other'])
        self.assertEqual(result, {'k2-system': 'Restart', 'k2-network': 'Connect'})
        self.assertIn('sha=' + 'a' * 40 + '&path=services/k2-network/', api.call_args_list[1].args[1])
        with patch.object(notes, 'rows', side_effect=subprocess.CalledProcessError(1, 'gh')):
            self.assertEqual(notes.service_notes('owner/services', selected, ['Connect']), {})

    def test_legacy_feed_and_exact_reuse(self):
        prior = copy.deepcopy(self.manifest)
        self.assertEqual(notes.collect(self.root, self.manifest, self.projects, prior), {})
        data = notes.encode(prior, {'model-a': 'Previous notes'})
        prior['release_notes_sha256'] = hashlib.sha256(data).hexdigest()
        (self.root / 'prior').mkdir()
        (self.root / 'prior' / notes.FILE).write_bytes(data)
        self.assertEqual(notes.collect(self.root, self.manifest, self.projects, prior), {'model-a': 'Previous notes'})
        self.package['sha256'] = 'f' * 64
        self.assertEqual(notes.collect(self.root, self.manifest, self.projects, prior), {})

    def test_bounds_and_identity(self):
        text = notes.plain(['打印' * 300])
        self.assertLessEqual(len(text.encode()), 1024)
        self.assertTrue(text.endswith('…'))
        data = notes.encode(self.manifest, {'model-a': text})
        self.manifest['release_notes_sha256'] = hashlib.sha256(data).hexdigest()
        with self.assertRaises(ValueError):
            notes.verify(data + b' ', self.manifest)
        self.package['version'] = '1.0.0-r1'
        with self.assertRaises(ValueError):
            notes.verify(data, self.manifest)
        for bad in ('a' * 1025, '', 'control\x00'):
            with self.assertRaises(ValueError):
                notes.encode(self.manifest, {'model-a': bad})
        with patch.object(notes, 'MAX_SIZE', 30), self.assertRaises(ValueError):
            notes.encode(self.manifest, {'model-a': 'Valid note'})
