"""Exercise legacy main promotion tags using real Git histories."""

from contextlib import chdir
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from git_fixture_env import isolate_git_fixture
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


COLLECTOR = load('history_collector', ROOT / 'scripts/collect_release_requirements.py')
NOTES = load('history_notes', ROOT / '.github/actions/release-notes/render.py')
HISTORY = load('release_history_tests', ROOT / 'scripts/release_history.py')
REPOSITORY = 'carmanspb/k2-unlocked-config'


class ReleaseHistoryTests(unittest.TestCase):
    def setUp(self):
        isolate_git_fixture(self)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.checkout = Path(self.temporary.name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'CI fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.commit('initial')
        self.git('checkout', '-q', '-b', 'develop')
        self.old = self.commit('previous release content')
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', 'develop', '-m', 'promote develop')
        self.promoted = self.git('rev-parse', 'HEAD')
        self.git('tag', 'v1.0.0')
        self.git('checkout', '-q', 'develop')
        self.source = self.commit('new release content')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.checkout), *args], text=True).strip()

    def commit(self, text):
        (self.checkout / 'payload').write_text(text)
        self.git('add', 'payload')
        self.git('commit', '-q', '-m', text)
        return self.git('rev-parse', 'HEAD')

    def test_direct_ancestor_is_unchanged(self):
        self.assertEqual(HISTORY.baseline_commit(self.checkout, self.old, self.source), self.old)

    def test_identical_promotion_uses_develop_parent(self):
        self.assertEqual(HISTORY.baseline_commit(self.checkout, self.promoted, self.source), self.old)

    def test_main_only_changes_are_not_treated_as_released_on_develop(self):
        self.git('checkout', '-q', 'main')
        different = self.commit('main-only payload')
        self.assertIsNone(HISTORY.baseline_commit(self.checkout, different, self.source))

    def test_unrelated_history_with_identical_tree_is_rejected(self):
        unrelated = self.git('commit-tree', f'{self.source}^{{tree}}', '-m', 'unrelated root')
        self.assertIsNone(HISTORY.baseline_commit(self.checkout, unrelated, self.source))

    def test_metadata_preserves_prior_requirements_and_adds_only_new_changes(self):
        previous = {'schema_version': 1, 'repository': REPOSITORY, 'release_tag': 'v1.0.0',
                    'commit': self.promoted, 'requires': [
                        {'consumer': 'k2-unlocked-config', 'provider': 'k2-unlocked-klipper', 'pull_request': 3}]}
        release = {'tag_name': 'v1.0.0', 'draft': False, 'prerelease': False,
                   'published_at': '2026-01-01', 'assets': [{'name': 'release-metadata.json'}]}
        pulls = [{'number': 4, 'merged_at': '2026-01-02', 'merge_commit_sha': self.source,
                  'body': 'Requires: k2-unlocked-config -> k2-unlocked-moonraker#5'},
                 {'number': 2, 'merged_at': '2026-01-01', 'merge_commit_sha': self.old,
                  'body': 'Requires: k2-unlocked-config -> k2-unlocked-camera#99'}]
        original = subprocess.check_output

        def command(args, **kwargs):
            if args[0] != 'gh':
                return original(args, **kwargs)
            if args[1] == 'release':
                return json.dumps(previous)
            if '/releases' in args[3]:
                return json.dumps(release)
            return '\n'.join(map(json.dumps, pulls))

        with patch.object(subprocess, 'check_output', side_effect=command):
            tag, base, metadata = COLLECTOR.release_baseline(
                self.checkout, REPOSITORY, self.source, '', 'v1.1.0')
            requirements = COLLECTOR.collect(self.checkout, REPOSITORY, self.source, metadata, base)
        self.assertEqual((tag, base), ('v1.0.0', self.old))
        self.assertEqual(requirements, [*previous['requires'], {
            'consumer': 'k2-unlocked-config', 'provider': 'k2-unlocked-moonraker', 'pull_request': 5}])

    def test_notes_exclude_already_released_develop_changes(self):
        releases = [{'tag_name': 'v1.0.0', 'draft': False, 'prerelease': False, 'published_at': '2026-01-01'}]
        pulls = [{'number': number, 'title': title, 'labels': [{'name': 'feature'}],
                  'merged_at': '2026-01-01', 'merge_commit_sha': commit}
                 for number, title, commit in [(1, 'feat: Already released', self.old), (2, 'feat: New change', self.source)]]
        with chdir(self.checkout), patch.object(NOTES, 'github_rows', side_effect=[releases, pulls]):
            result = NOTES.generate(REPOSITORY, self.source, 'v1.1.0', '', '')
        self.assertIn('- New change', result)
        self.assertNotIn('Already released', result)
        self.assertIn('/compare/v1.0.0...v1.1.0', result)
