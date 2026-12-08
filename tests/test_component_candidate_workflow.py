"""Run the workflow's selected-version script against changed and unchanged inputs."""

import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SelectedVersionTests(unittest.TestCase):
    def select(self, selected='', unchanged='', previous='', exists='false', prefix='v', pending='false'):
        workflow = (ROOT / '.github/workflows/prepare-component-candidate.yml').read_text()
        step = workflow.split('      - name: Retain unchanged version identity\n', 1)[1]
        script = textwrap.dedent(step.split('        run: |\n', 1)[1].split('      - name:', 1)[0])
        with tempfile.NamedTemporaryFile() as output:
            result = subprocess.run(['bash', '-e', '-c', script], capture_output=True, text=True,
                env={**os.environ, 'GITHUB_OUTPUT': output.name, 'SELECTED_TAG': selected,
                     'UNCHANGED_TAG': unchanged, 'PREVIOUS_VERSION': previous, 'SELECTED_EXISTS': exists, 'TAG_PREFIX': prefix, 'SELECTED_PENDING': pending})
            values = dict(line.split('=', 1) for line in Path(output.name).read_text().splitlines())
        return result.returncode, values

    def test_unchanged_alpha_keeps_existing_draft_tag(self):
        code, values = self.select(unchanged='v1.0.0-alpha.4')
        self.assertEqual(code, 0)
        self.assertEqual(values, {'tag': 'v1.0.0-alpha.4', 'version': '1.0.0-alpha.4', 'release-required': 'false'})

    def test_changed_payload_records_allocated_version(self):
        code, values = self.select(selected='v1.1.0-beta.3', previous='1.0.0')
        self.assertEqual(code, 0)
        self.assertEqual(values, {'tag': 'v1.1.0-beta.3', 'version': '1.1.0-beta.3', 'release-required': 'true'})

    def test_stable_baseline_is_retained_when_nothing_changed(self):
        code, values = self.select(previous='1.0.0')
        self.assertEqual(code, 0)
        self.assertEqual(values, {'tag': 'v1.0.0', 'version': '1.0.0', 'release-required': 'false'})

    def test_existing_allocated_version_is_not_a_new_release(self):
        code, values = self.select(selected='v1.0.0', exists='true')
        self.assertEqual(code, 0)
        self.assertEqual(values['release-required'], 'false')

    def test_pending_stable_draft_still_requires_finalization(self):
        code, values = self.select(selected='v1.0.0', exists='true', pending='true')
        self.assertEqual(code, 0)
        self.assertEqual(values['release-required'], 'true')

    def test_missing_initial_version_cannot_form_an_empty_tag(self):
        code, values = self.select()
        self.assertNotEqual(code, 0)
        self.assertEqual(values, {})

    def test_fork_tag_and_package_version_are_separate(self):
        code, values = self.select(selected='k2-v1.0.0-alpha.4', prefix='k2-v')
        self.assertEqual(code, 0)
        self.assertEqual(values['version'], '1.0.0-alpha.4')
        self.assertEqual(values['tag'], 'k2-v1.0.0-alpha.4')

    def test_fork_docs_baseline_keeps_configured_prefix(self):
        code, values = self.select(previous='1.0.0', prefix='k2-v')
        self.assertEqual(code, 0)
        self.assertEqual(values['tag'], 'k2-v1.0.0')
        self.assertEqual(values['version'], '1.0.0')

    def test_fork_legacy_reuse_keeps_exact_tag_and_numeric_version(self):
        code, values = self.select(unchanged='v1.0.0-alpha.4', prefix='k2-v')
        self.assertEqual(code, 0)
        self.assertEqual(values['version'], '1.0.0-alpha.4')
        self.assertEqual(values['tag'], 'v1.0.0-alpha.4')
