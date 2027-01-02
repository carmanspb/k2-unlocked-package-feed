"""Collect new Requires declarations while keeping an existing payload/version."""

from contextlib import chdir
import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import runpy
import subprocess
import sys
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


COLLECTOR = load('current_requirement_collector', ROOT / 'scripts/collect_release_requirements.py')
CANDIDATE = load('current_requirement_candidate', ROOT / '.github/actions/component-candidate/candidate.py')
REPOSITORY = 'carmanspb/k2-unlocked-example'
OLD_REQUIREMENT = {'consumer': 'k2-unlocked-example', 'provider': 'k2-unlocked-klipper', 'pull_request': 7}
NEW_REQUIREMENT = {'consumer': 'k2-unlocked-example', 'provider': 'k2-unlocked-moonraker', 'pull_request': 11}


class CurrentRequirementsTests(unittest.TestCase):
    def test_model_dependencies_are_independent(self):
        repo = "carmanspb/k2-unlocked-print-watch"
        rows = [{"consumer": "k2-unlocked-print-watch" + suffix} for suffix in
                ("", "/k2-print-watch-model-bed-debris", "/k2-print-watch-model-failed-print")]
        self.assertEqual(COLLECTOR.scoped_requirements(repo, "bed-debris-v1.0.0", rows), rows[:2])
        self.assertEqual(COLLECTOR.scoped_requirements(repo, "failed-print-v1.0.0", rows), rows[2:])

    def test_previous_release_belongs_to_same_model(self):
        records = [{'tag_name': model + '-v1.0.0', 'draft': False, 'prerelease': False, 'published_at': date}
                   for model, date in [('bed-debris', '2026-02-02'), ('failed-print', '2026-01-01')]]
        selected, _ = COLLECTOR.baseline_releases(records, '', 'failed-print-v1.1.0', False)
        self.assertEqual(selected, records[1:])

    def setUp(self):
        isolate_git_fixture(self)
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.checkout = Path(self.temporary.name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'CI fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.commit('payload', 'initial runtime')
        self.git('checkout', '-qb', 'develop')
        self.old = self.commit('payload', 'approved runtime')
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', 'develop', '-m', 'promote approved runtime')
        self.promoted = self.git('rev-parse', 'HEAD')
        self.git('tag', 'v1.0.0')
        self.git('checkout', '-q', 'develop')
        self.source = self.commit('README.md', 'dependency requirements explained')
        self.previous = {'schema_version': 1, 'repository': REPOSITORY, 'release_tag': 'v1.0.0',
                         'commit': self.promoted, 'requires': [OLD_REQUIREMENT]}
        self.release = {'tag_name': 'v1.0.0', 'draft': False, 'prerelease': False,
                        'published_at': '2026-01-01', 'assets': [{'name': 'release-metadata.json'}]}
        self.calls = []

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.checkout), *args], text=True).strip()

    def commit(self, name, text):
        (self.checkout / name).write_text(text)
        self.git('add', name)
        self.git('commit', '-qm', text)
        return self.git('rev-parse', 'HEAD')

    def command(self, original):
        def execute(args, **kwargs):
            if args[0] != 'gh': return original(args, **kwargs)
            self.calls.append(args)
            if args[1] == 'release':
                self.assertEqual(args[2], 'download')
                return json.dumps(self.previous)
            self.assertEqual(args[1], 'api')
            self.assertNotIn('--method', args)
            if '/releases' in args[3]: return json.dumps(self.release)
            return json.dumps({'number': 9, 'merged_at': '2026-01-02', 'merge_commit_sha': self.source,
                               'body': 'Requires: k2-unlocked-example -> k2-unlocked-moonraker#11'})
        return execute

    def metadata(self, allow=True):
        output = self.checkout / 'current-metadata.json'
        argv = ['collector', '--repository', REPOSITORY, '--commit', self.source,
                '--checkout', str(self.checkout), '--output', str(output), '--release-tag', self.release['tag_name']]
        if allow: argv.append('--allow-existing-version')
        original = subprocess.check_output
        with patch.object(subprocess, 'check_output', side_effect=self.command(original)), patch.object(sys, 'argv', argv):
            runpy.run_path(str(ROOT / 'scripts/collect_release_requirements.py'), run_name='__main__')
        return json.loads(output.read_text())

    def test_corrected_service_requirement_replaces_only_stale_bare_declaration(self):
        stale = {'consumer': 'k2-unlocked-example',
                 'provider': 'k2-unlocked-platform-services', 'pull_request': 65}
        corrected = {**stale, 'provider': 'k2-unlocked-platform-services/k2-system'}
        old = {**stale, 'pull_request': 64}
        previous = {**self.previous, 'requires': [stale, old]}
        pr = {'number': 78, 'merged_at': '2026-01-02', 'merge_commit_sha': self.source,
              'body': 'Requires: k2-unlocked-example -> k2-unlocked-platform-services/k2-system#65'}
        original = subprocess.check_output
        def read(args, **kwargs):
            return json.dumps(pr) if args[0] == 'gh' else original(args, **kwargs)
        with patch.object(subprocess, 'check_output', side_effect=read):
            result = COLLECTOR.collect(self.checkout, REPOSITORY, self.source, previous, self.old, refresh=True)
        self.assertCountEqual(result, [old, corrected])

    def test_existing_published_tag_still_requires_explicit_read_only_flag(self):
        with self.assertRaisesRegex(ValueError, 'already published'): self.metadata(allow=False)

    def test_same_version_collects_current_requires_and_preserves_original_provenance(self):
        result = self.metadata()
        self.assertEqual(result['release_tag'], 'v1.0.0')
        self.assertEqual(result['commit'], self.source)
        self.assertEqual(result['requires'], [OLD_REQUIREMENT, NEW_REQUIREMENT])
        self.assertEqual(result['source_metadata_commit'], self.promoted)
        self.assertEqual(result['source_metadata_requires'], [OLD_REQUIREMENT])
        self.assertEqual(self.git('show', self.old + ':payload'), (self.checkout / 'payload').read_text())
        self.assertTrue(all(args[1:3] != ['release', 'create'] for args in self.calls))

    def test_pr_body_only_update_is_visible_without_any_new_source_commit(self):
        self.source = self.old
        before = self.git('rev-parse', 'HEAD')
        metadata = self.metadata()
        self.assertEqual(metadata['requires'], [OLD_REQUIREMENT, NEW_REQUIREMENT])
        self.assertEqual(metadata['commit'], self.old)
        self.assertEqual(metadata['release_tag'], 'v1.0.0')
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)

    def test_existing_draft_uses_exact_immutable_target_as_baseline(self):
        tag = 'v1.0.0-alpha.4'
        self.release.update(tag_name=tag, draft=True, prerelease=True, target_commitish=self.old, published_at=None)
        self.previous.update(release_tag=tag, commit=self.old)
        result = self.metadata()
        self.assertEqual(result['release_tag'], tag)
        self.assertEqual(result['requires'], [OLD_REQUIREMENT, NEW_REQUIREMENT])
        self.release['target_commitish'] = 'develop'
        with self.assertRaisesRegex(ValueError, 'immutable source'): self.metadata()

    def test_existing_version_rejects_foreign_metadata_or_unrelated_source(self):
        unrelated = self.git('commit-tree', self.source + '^{tree}', '-m', 'unrelated')
        for field, value in [('repository', 'other/component'), ('release_tag', 'v9.0.0'), ('commit', unrelated)]:
            original = copy.deepcopy(self.previous)
            self.previous[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError): self.metadata()
            self.previous = original

    def test_current_metadata_does_not_rebuild_or_bump_the_reused_payload(self):
        metadata = self.metadata()
        original = copy.deepcopy(self.previous)
        assets = self.checkout / 'release-assets'
        assets.mkdir()
        payload = assets / 'component.tar.gz'
        payload.write_bytes(b'previously verified payload')
        checksum = hashlib.sha256(payload.read_bytes()).hexdigest()
        current = self.checkout / 'current-metadata.json'
        with chdir(self.checkout):
            CANDIDATE.write_current_metadata(assets, current, original, 'Original source release notes',
                REPOSITORY, self.source, 'v1.0.0', False)
            CANDIDATE.finalize(assets, REPOSITORY, self.source, 'v1.0.0', 'k2-unlocked-example', 'noarch',
                'a' * 64, {'build_source_commit': self.old, 'expected_payload_sha256': checksum}, False)
        manifest = json.loads((assets / 'component-manifest.json').read_text())
        self.assertFalse(manifest['release_required'])
        self.assertEqual(manifest['packages']['k2-unlocked-example']['version'], '1.0.0')
        self.assertEqual(hashlib.sha256(payload.read_bytes()).hexdigest(), checksum)
        self.assertEqual(json.loads((assets / 'release-metadata.json').read_text())['requires'],
                         [OLD_REQUIREMENT, NEW_REQUIREMENT])
        self.assertEqual((assets / 'release-notes.md').read_text(), 'Original source release notes')


if __name__ == '__main__':
    unittest.main()
