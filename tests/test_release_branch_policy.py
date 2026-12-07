"""Execute the shared promotion policy against development and stable PR events."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/release-branch-checks.yml'


class ReleaseBranchPolicyTests(unittest.TestCase):
    def check(self, base='develop', head='feature/change', repository='owner/component'):
        event = {'pull_request': {'base': {'ref': base}, 'head': {
            'ref': head, 'repo': {'full_name': repository} if repository else None,
        }}}
        script = textwrap.dedent(WORKFLOW.read_text().split("          python3 - <<'PY'\n", 1)[1])
        script = script.rsplit('\nPY', 1)[0]
        with tempfile.NamedTemporaryFile(mode='w') as stream:
            json.dump(event, stream)
            stream.flush()
            return subprocess.run([sys.executable, '-c', script], env={
                **os.environ, 'GITHUB_EVENT_PATH': stream.name,
                'GITHUB_REPOSITORY': 'owner/component',
            }, capture_output=True, text=True)

    def test_development_accepts_feature_and_fork_prs(self):
        self.assertEqual(self.check().returncode, 0)
        self.assertEqual(self.check(repository='contributor/fork').returncode, 0)

    def test_stable_requires_same_repository_develop(self):
        self.assertEqual(self.check('main', 'develop').returncode, 0)
        for head, repository in [('feature/change', 'owner/component'),
                                  ('master', 'owner/component'),
                                  ('develop', 'contributor/fork'), ('develop', None)]:
            with self.subTest(head=head, repository=repository):
                result = self.check('main', head, repository)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Promote develop', result.stderr)

    def test_upstream_branches_are_outside_release_policy(self):
        self.assertNotEqual(self.check('master').returncode, 0)


if __name__ == '__main__':
    unittest.main()
