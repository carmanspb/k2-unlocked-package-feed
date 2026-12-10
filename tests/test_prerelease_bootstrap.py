"""Verify that only the first reachable prerelease can seed an untagged stable lineage."""

from contextlib import chdir
import runpy
from pathlib import Path
import subprocess
import tempfile
import unittest

BOOTSTRAP = runpy.run_path(str(Path(__file__).resolve().parents[1] / '.github/actions/release-version/bootstrap.py'))
baseline = BOOTSTRAP['baseline']


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.first = self.commit('initial')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, text=True).strip()

    def commit(self, title):
        self.git('commit', '--allow-empty', '-qm', title)
        return self.git('rev-parse', 'HEAD')

    def select(self, prefix='v', namespace='', **options):
        with chdir(self.root):
            return baseline('HEAD', prefix, namespace, **options)

    def test_first_reachable_alpha_is_the_anchor_not_latest_numeric_version(self):
        self.git('tag', 'v0.1.0-alpha.1', self.first)
        self.git('tag', 'v0.1.1-alpha.1', self.commit('fix: repair'))
        self.git('tag', 'v0.2.0-beta.1', self.commit('feat: new feature'))
        result = self.select()
        self.assertEqual(result, {'kind': 'prerelease', 'tag': 'v0.1.0', 'anchor-tag': 'v0.1.0-alpha.1'})
        self.assertEqual(self.git('rev-parse', 'v0.1.0'), self.first)
        self.git('tag', '-d', result['tag'])
        self.assertNotIn('v0.1.0', self.git('tag', '--list').splitlines())

    def test_stable_tag_takes_precedence(self):
        self.git('tag', 'v0.1.0-alpha.1')
        self.git('tag', 'v0.2.0', self.commit('stable'))
        self.assertEqual(self.select()['kind'], 'stable')

    def test_unreachable_and_upstream_tags_do_not_seed_a_fork(self):
        self.git('tag', 'v99.0.0-alpha.1')
        self.git('switch', '-qc', 'other')
        self.git('tag', 'k2-v1.0.0-alpha.1', self.commit('other'))
        self.git('switch', '--detach', self.first)
        self.assertEqual(self.select('k2-v')['kind'], 'none')

    def test_independent_service_can_seed_from_verified_history(self):
        self.commit('feat: next')
        result = self.select(namespace='service', bootstrap_version='0.2.0', bootstrap_source=self.first)
        self.assertEqual(result['tag'], 'v0.2.0-service')
        self.assertEqual(self.git('rev-parse', result['tag']), self.first)

    def test_internal_component_can_seed_from_containing_prerelease(self):
        self.git('tag', 'v0.1.0-alpha.1')
        self.commit('feat: checker')
        result = self.select('compatibility-v', fallback_prefix='v', fallback_version='0.3.0')
        self.assertEqual(result['tag'], 'compatibility-v0.3.0')
        self.assertEqual(self.git('rev-parse', result['tag']), self.first)

    def test_untagged_draft_seeds_the_first_release(self):
        later = self.commit('fix: repair')
        drafts = [
            {'tag_name': 'v0.1.1-alpha.1', 'draft': True, 'prerelease': True, 'target_commitish': later},
            {'tag_name': 'v0.1.0-alpha.1', 'draft': True, 'prerelease': True, 'target_commitish': self.first},
        ]
        result = self.select(drafts=drafts)
        self.assertEqual(result['anchor-tag'], 'v0.1.0-alpha.1')
        self.assertEqual(self.git('rev-parse', result['tag']), self.first)
