"""Verify that the latest reachable release seeds each version calculation."""

from contextlib import chdir
import os
from unittest.mock import patch
import runpy
from pathlib import Path
import subprocess
import tempfile
import unittest

from git_fixture_env import isolate_git_fixture

BOOTSTRAP = runpy.run_path(str(Path(__file__).resolve().parents[1] / '.github/actions/release-version/bootstrap.py'))
baseline = BOOTSTRAP['baseline']


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        isolate_git_fixture(self)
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

    def test_first_release_of_a_package_does_not_inherit_a_sibling_baseline(self):
        self.git('tag', 'bed-debris-v1.1.0-beta.1', self.first)
        self.assertEqual(self.select('failed-print-v')['kind'], 'none')
        self.assertEqual(self.select('bed-debris-v')['anchor-tag'], 'bed-debris-v1.1.0-beta.1')

    def test_latest_beta_replaces_alpha(self):
        self.git('tag', 'v0.1.0-alpha.1', self.first)
        self.git('tag', 'v0.1.1-alpha.1', self.commit('fix: repair'))
        self.git('tag', 'v0.2.0-beta.1', self.commit('feat: new feature'))
        result = self.select()
        self.assertEqual(result, {'kind': 'prerelease', 'tag': 'v0.2.0', 'anchor-tag': 'v0.2.0-beta.1'})
        self.assertEqual(self.git('rev-parse', 'v0.2.0'), self.git('rev-parse', 'HEAD'))
        self.git('tag', '-d', result['tag'])
        self.assertNotIn('v0.2.0', self.git('tag', '--list').splitlines())

    def test_descendant_alpha_wins_over_ancestor_beta_with_same_base(self):
        self.git('tag', 'failed-print-v1.0.1-beta.1', self.first)
        alpha = self.commit('fix(bed-debris): adjust model')
        self.git('tag', 'failed-print-v1.0.1-alpha.1', alpha)
        result = self.select('failed-print-v')
        self.assertEqual(result['anchor-tag'], 'failed-print-v1.0.1-alpha.1')
        self.assertEqual(self.git('rev-parse', result['tag']), alpha)

    def test_divergent_prereleases_still_fail(self):
        self.git('switch', '-qc', 'alpha')
        self.git('tag', 'v1.1.0-alpha.1', self.commit('fix: alpha'))
        self.git('switch', '-qc', 'beta', self.first)
        self.git('tag', 'v1.1.0-beta.1', self.commit('fix: beta'))
        self.git('merge', '--no-ff', '-qm', 'merge alpha', 'alpha')
        with self.assertRaisesRegex(ValueError, 'earlier prerelease history'):
            self.select()

    def test_unchanged_promotion_exports_actual_beta_source(self):
        self.git('tag', 'v1.0.0')
        current = self.commit('feat: new release')
        self.git('tag', 'v1.1.0-beta.1')
        output = self.root / 'output'
        with chdir(self.root), patch.dict(os.environ, SOURCE_SHA='HEAD', TAG_PREFIX='v',
                                          NAMESPACE='', INCLUDE_DRAFTS='false', GITHUB_OUTPUT=str(output)):
            BOOTSTRAP['main']()
        values = dict(line.split('=', 1) for line in output.read_text().splitlines())
        self.assertEqual(values['anchor-version'], '1.1.0')
        self.assertEqual(values['anchor-source'], current)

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

    def test_verified_service_beta_can_supersede_older_stable(self):
        self.git('tag', 'v1.0.0-watch')
        source = self.commit('feat: monitoring')
        result = self.select(namespace='watch', bootstrap_version='1.1.0', bootstrap_source=source)
        self.assertEqual(result['tag'], 'v1.1.0-watch')

    def test_internal_component_can_seed_from_containing_prerelease(self):
        self.git('tag', 'v0.1.0-alpha.1')
        self.commit('feat: checker')
        result = self.select('compatibility-v', fallback_prefix='v', fallback_version='0.3.0')
        self.assertEqual(result['tag'], 'compatibility-v0.3.0')
        self.assertEqual(self.git('rev-parse', result['tag']), self.first)

    def test_latest_untagged_draft_supersedes_first_release(self):
        later = self.commit('fix: repair')
        drafts = [
            {'tag_name': 'v0.1.1-alpha.1', 'draft': True, 'prerelease': True, 'target_commitish': later},
            {'tag_name': 'v0.1.0-alpha.1', 'draft': True, 'prerelease': True, 'target_commitish': self.first},
        ]
        result = self.select(drafts=drafts)
        self.assertEqual(result['anchor-tag'], 'v0.1.1-alpha.1')
        self.assertEqual(self.git('rev-parse', result['tag']), later)

    def test_beta_after_stable_and_double_digit_sequence(self):
        self.git('tag', 'v1.0.0')
        self.git('tag', 'v1.1.0-alpha.1', self.commit('feat: camera'))
        self.git('tag', 'v1.1.0-beta.9')
        self.git('tag', 'v1.1.0-beta.10')
        self.assertEqual(self.select()['anchor-tag'], 'v1.1.0-beta.10')

    def test_stable_supersedes_beta_at_same_version(self):
        self.git('tag', 'v1.0.0-beta.1')
        self.git('tag', 'v1.0.0')
        self.assertEqual(self.select()['kind'], 'stable')
