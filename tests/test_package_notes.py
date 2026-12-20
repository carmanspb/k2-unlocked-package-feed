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
            self.assertEqual(notes.collect(self.manifest, {}, False), [])
            rows.append(json.dumps([self.package['source_release'], False, '## Fixes\n- **Fixed** [display](url)']))
            self.assertEqual(notes.collect(self.manifest, {}, False)[0]['notes'], 'Fixed display')
            self.assertEqual(notes.collect(self.manifest, {}, True), [])

    def test_service_versions_and_explicit_editorial_sections(self):
        self.package.update(source_repository=notes.SERVICES, source_release='v1')
        self.manifest['packages'] = {'k2-system': self.package, 'k2-network': dict(self.package, source_release='v2')}
        releases = {'v1': '## k2-system\nEdited\n## k2-network\nWrong version',
                    'v2': '## k2-network\nUpdated\n---\nFooter'}
        with patch.object(notes, 'descriptions', return_value=releases) as api:
            entries = notes.collect(self.manifest, {}, True)
            self.assertEqual([entry['notes'] for entry in entries], ['Updated', 'Edited'])
            api.assert_called_once_with(notes.SERVICES, True)

    def test_generated_service_scope_for_merge_and_squash(self):
        selected = {'k2-network': 'a' * 40, 'k2-system': 'b' * 40}
        with patch.object(notes, 'rows', side_effect=[['fix: Connect'], ['feat(system): Reboot (#4)'], [json.dumps([4, 'fix: Restart'])]]) as api:
            result = notes.reviewed_services(selected, '- Connect\n- Restart\n- Other')
        self.assertEqual(result, {'k2-system': 'Restart', 'k2-network': 'Connect'})
        self.assertIn('sha=' + 'a' * 40 + '&path=services/k2-network/', api.call_args_list[0].args[1])

    def test_bounds_and_identity(self):
        self.assertLessEqual(len(notes.plain(['打印' * 300]).encode()), 1024)
        self.index.write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'index differs'):
            notes.stage([self.root])
