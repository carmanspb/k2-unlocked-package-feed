"""Execute workflow output writers and verify GitHub receives complete records."""

import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/review-dependencies.yml'


def step_script(name):
    lines = WORKFLOW.read_text().splitlines()
    start = next(index for index, line in enumerate(lines) if line.strip() == '- name: ' + name)
    start = next(index for index in range(start, len(lines)) if lines[index].strip() == 'run: |') + 1
    end = next(index for index in range(start, len(lines)) if lines[index].startswith('      - '))
    return textwrap.dedent('\n'.join(lines[start:end]))


class DependencyWorkflowOutputTests(unittest.TestCase):
    def environment(self, output):
        return dict(os.environ, GITHUB_OUTPUT=str(output), GITHUB_REPOSITORY='carmanspb/k2-unlocked-package-feed',
                    GITHUB_REPOSITORY_OWNER='carmanspb')

    def test_repository_selector_writes_one_complete_real_newline_record(self):
        projects = tomllib.loads((ROOT / 'config/projects.toml').read_text())['projects']
        expected = {'k2-unlocked-platform', 'k2-unlocked-package-feed'}
        expected.update(project['repository'].split('/')[1] for project in projects.values())
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'github-output'
            subprocess.run(['bash', '-e', '-c', step_script('Select dependency source repositories')],
                           cwd=ROOT, env=self.environment(output), check=True)
            self.assertEqual(output.read_bytes(), ('names=' + ','.join(sorted(expected)) + '\n').encode())

    def test_digest_writer_preserves_exactly_64_sha_characters(self):
        script = step_script('Resolve dependencies without generating APKs')
        writer = next(line.strip() for line in script.splitlines() if line.strip().startswith("printf 'digest="))
        checksum = 'ab' * 32
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'github-output'
            subprocess.run(['bash', '-e', '-c', writer], env={**self.environment(output), 'digest': checksum}, check=True)
            self.assertEqual(output.read_bytes(), f'digest={checksum}\n'.encode())
