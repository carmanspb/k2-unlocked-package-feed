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
