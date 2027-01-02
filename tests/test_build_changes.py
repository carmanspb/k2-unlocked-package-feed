"""Verify that build selection skips only complete documentation diffs."""

import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest

from git_fixture_env import isolate_git_fixture

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'build_changes', ROOT / '.github/actions/build-changes/detect.py'
)
build_changes = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build_changes)


class BuildChangesTests(unittest.TestCase):
    def setUp(self):
        isolate_git_fixture(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git('init', '-q')
        self.git('config', 'user.name', 'CI test')
        self.git('config', 'user.email', 'ci-test@example.com')
        self.commit('src/app.c')
        self.base = self.git('rev-parse', 'HEAD')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True).strip()

    def commit(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('changed\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'change')

    def test_documentation_only_and_mixed_changes(self):
        self.commit('docs/guide.txt')
        self.commit('.agents/ci.md')
        self.commit('README.md')
        event = {'before': self.base}
        self.assertFalse(build_changes.needs_build(self.root, 'push', event))
        self.commit('CMakeLists.txt')
        self.assertTrue(build_changes.needs_build(self.root, 'push', event))

    def test_source_rename_into_docs_still_builds(self):
        (self.root / 'docs').mkdir()
        self.git('mv', 'src/app.c', 'docs/app.c')
        self.git('commit', '-qm', 'move')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base}))

    def test_pr_uses_complete_range(self):
        self.commit('src/new.c')
        self.commit('README.md')
        self.assertTrue(build_changes.needs_build(
            self.root, 'pull_request', {'pull_request': {'base': {'sha': self.base}}}
        ))

    def test_missing_history_and_manual_runs_build(self):
        for event_name, event in [('push', {'before': '0' * 40}),
                                  ('push', {'before': 'a' * 40}),
                                  ('push', {}), ('workflow_dispatch', {}), ('unknown', {})]:
            with self.subTest(event=event_name, payload=event):
                self.assertTrue(build_changes.needs_build(self.root, event_name, event))

    def test_force_and_merge_group(self):
        self.commit('README.md')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base}, True))
        self.assertFalse(build_changes.needs_build(
            self.root, 'merge_group', {'merge_group': {'base_sha': self.base}}
        ))

    def test_leading_whitespace_in_source_filename(self):
        self.commit(' docs/runtime.py')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base}))

    def test_markdown_inside_runtime_is_a_build_input(self):
        self.commit('runtime/UPDATER.md')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base}))

    def test_explicit_orchestration_paths_skip_but_unknown_inputs_still_build(self):
        ignored = ('scripts/workflow_dispatch.py', '.github/actions/release-version/*')
        self.commit('scripts/workflow_dispatch.py')
        self.commit('.github/actions/release-version/action.yml')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base}))
        self.assertFalse(build_changes.needs_build(self.root, 'push', {'before': self.base}, ignored_paths=ignored))
        self.commit('scripts/build_feed.py')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base}, ignored_paths=ignored))

    def test_component_preparation_only_skips_service_apk_build(self):
        workflow = (ROOT / '.github/workflows/ci.yml').read_text()
        ignored = tuple(line.strip() for line in workflow.split('ignored-paths: |', 1)[1].split('\n\n', 1)[0].splitlines() if line.strip())
        for name in ('.github/actions/component-candidate/action.yml',
                     '.github/workflows/prepare-component-candidate.yml',
                     'tests/test_component_candidate_workflow.py'):
            self.commit(name)
        event = {'before': self.base}
        self.assertFalse(build_changes.needs_build(self.root, 'push', event, ignored_paths=ignored))
        self.commit('scripts/build_feed.py')
        self.assertTrue(build_changes.needs_build(self.root, 'push', event, ignored_paths=ignored))

    def test_publication_only_skips_service_apk_build(self):
        workflow = (ROOT / '.github/workflows/ci.yml').read_text()
        ignored = tuple(line.strip() for line in workflow.split('ignored-paths: |', 1)[1].split('\n\n', 1)[0].splitlines() if line.strip())
        for name in ('scripts/assembly_gate.py', 'scripts/handoff_candidate_feed.py',
                     'scripts/publish_prepared_components.py', '.github/workflows/publish-prepared-components.yml'):
            self.commit(name)
        event = {'before': self.base}
        self.assertFalse(build_changes.needs_build(self.root, 'push', event, ignored_paths=ignored))
        self.commit('scripts/sign_feed.py')
        self.assertTrue(build_changes.needs_build(self.root, 'push', event, ignored_paths=ignored))

    def test_ignored_path_rename_does_not_hide_original_runtime_input(self):
        (self.root / 'scripts').mkdir()
        self.git('mv', 'src/app.c', 'scripts/workflow_dispatch.py')
        self.git('commit', '-qm', 'move')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base},
            ignored_paths=('scripts/workflow_dispatch.py',)))

    def test_newline_in_source_filename(self):
        self.commit('src/new\nfile.c')
        self.assertTrue(build_changes.needs_build(self.root, 'push', {'before': self.base}))


if __name__ == '__main__':
    unittest.main()
