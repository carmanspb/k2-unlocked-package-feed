"""Check deployment-time edits against the unchanged signed APK index."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import package_notes as notes


class PackageNotesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.arch = self.root / 'v1/armv7'
        self.arch.mkdir(parents=True)
        self.index = self.arch / 'Packages.adb'
        self.index.write_bytes(b'signed index')
        self.digest = hashlib.sha256(self.index.read_bytes()).hexdigest()
        self.repo = 'carmanspb/k2-unlocked-print-watch'
        self.package = dict(source_repository=self.repo, source_release='bed-debris-v1.0.0',
                            source_commit='a' * 40, version='1.0.0_beta1-r2')
        self.manifest = dict(index_sha256=self.digest, packages={'model-a': self.package})
        self.path = self.arch.parent / 'manifest.json'
        self.path.write_text(json.dumps(self.manifest))

    def test_redeploy_reads_edits_without_rebuilding(self):
        with patch.object(notes, 'rows') as api:
            for text in ['Original', 'Edited after finalization', '']:
                api.return_value = [json.dumps(['bed-debris-v1.0.0', True, text]),
                                    json.dumps(['failed-print-v1.0.0', False, 'Wrong model'])]
                notes.stage([self.root], drafts=True)
                doc = json.loads((self.arch / notes.FILE).read_bytes())
                self.assertEqual(doc['index_sha256'], self.digest)
                self.assertEqual(doc['packages'], [
                    dict(name='model-a', version=self.package['version'], notes=text)] if text else [])
            self.assertEqual(api.call_count, 3)
        self.assertEqual(self.index.read_bytes(), b'signed index')
        self.assertEqual(json.loads(self.path.read_bytes()), self.manifest)

    def test_stable_ignores_drafts_and_uses_exact_tag(self):
        rows = [json.dumps([self.package['source_release'], True, 'Private'])]
        with patch.object(notes, 'rows', return_value=rows):
            self.assertEqual(notes.collect(self.manifest, {}, False)['packages'], [])
            rows.append(json.dumps([self.package['source_release'], False, '## Fixes\n- **Fixed** [display](url)']))
            self.assertEqual(notes.collect(self.manifest, {}, False)['packages'][0]['notes'], 'Fixed display')
            self.assertEqual(notes.collect(self.manifest, {}, True)['packages'], [])

    def test_one_description_per_repository_and_tag(self):
        repo = 'carmanspb/k2-unlocked-platform-services'
        self.package.update(source_repository=repo, source_release='v1')
        self.manifest['packages'] = {
            'k2-system': self.package, 'k2-network': dict(self.package, version='2-r0'),
            'k2-data-layout': dict(self.package, source_release='v2'),
            'k2-camera': dict(self.package, source_repository='carmanspb/k2-unlocked-camera')}
        text = 'Edited after finalization. ' + 'Details ' * 200
        with patch.object(notes, 'descriptions', return_value={'v1': text, 'v2': 'Other'}) as api:
            doc = notes.collect(self.manifest, {}, True)
        self.assertEqual(api.call_count, 2)
        self.assertEqual(doc['releases'], [dict(repository=repo, tag='v1', notes=text.strip(), packages=[
            dict(name='k2-network', version='2-r0'), dict(name='k2-system', version=self.package['version'])])])
        self.assertEqual([p['name'] for p in doc['packages']], ['k2-camera', 'k2-data-layout'])
        self.assertEqual(doc['packages'][1]['notes'], 'Other')

    def test_bounds_and_identity(self):
        self.assertLessEqual(len(notes.plain(['打印' * 300]).encode()), 1024)
        self.index.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'index differs'):
            notes.stage([self.root])
