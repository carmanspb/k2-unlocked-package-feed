"""Exercise real fixture Git commands under hostile inherited checkout selectors."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from git_fixture_env import fixture_git_env, isolate_git_fixture


class GitFixtureIsolationTests(unittest.TestCase):
    def test_environment_restored_after_fixture(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"GIT_DIR": "caller.git", "GIT_CONFIG_COUNT": "1"}):
            fixture = unittest.TestCase()
            isolate_git_fixture(fixture)
            self.assertNotIn("GIT_DIR", os.environ)
            self.assertNotIn("GIT_CONFIG_COUNT", os.environ)
            self.assertEqual(os.environ["GIT_CONFIG_GLOBAL"], os.devnull)
            fixture.doCleanups()
            self.assertEqual(os.environ["GIT_DIR"], "caller.git")
            self.assertEqual(os.environ["GIT_CONFIG_COUNT"], "1")

    def test_real_fixtures_do_not_modify_inherited_caller_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            caller = Path(folder) / "caller"
            caller.mkdir()
            clean = fixture_git_env()

            def git(*args):
                return subprocess.check_output(["git", "-C", str(caller), *args], env=clean)

            git("init", "-qb", "caller")
            git("config", "user.name", "Caller fixture")
            git("config", "user.email", "caller@example.invalid")
            sentinel = caller / "sentinel"
            sentinel.write_text("original\n")
            git("add", "sentinel")
            git("commit", "-qm", "caller baseline")
            git("tag", "v1.2.3")
            sentinel.write_text("uncommitted caller data\n")
            control = caller / ".git"
            global_config = Path(folder) / "global-config"
            global_config.write_text("[core]\n\thooksPath = /dev/null\n")

            def snapshot():
                return (git("show-ref"), (control / "HEAD").read_bytes(),
                        (control / "config").read_bytes(), (control / "index").read_bytes(),
                        sentinel.read_bytes(), sorted(p.name for p in caller.iterdir()),
                        global_config.read_bytes())

            before = snapshot()
            hostile = {**clean, "GIT_DIR": str(control), "GIT_WORK_TREE": str(caller),
                       "GIT_INDEX_FILE": str(control / "index"),
                       "GIT_COMMON_DIR": str(control),
                       "GIT_OBJECT_DIRECTORY": str(control / "objects"),
                       "GIT_CONFIG_GLOBAL": str(global_config), "GIT_CONFIG_COUNT": "1",
                       "GIT_CONFIG_KEY_0": "core.bare", "GIT_CONFIG_VALUE_0": "false"}
            # The hosted calculator checkout is relative to the parent repo;
            # preserve its identity when the child uses the tests directory.
            if hostile.get("K2_SEMANTIC_VERSION_SOURCE"):
                hostile["K2_SEMANTIC_VERSION_SOURCE"] = str(
                    Path(hostile["K2_SEMANTIC_VERSION_SOURCE"]).resolve())
            # Only this disposable caller is exposed to deliberately hostile
            # selectors. Each child runs the real fixture/action entry point.
            cases = [
                "test_build_changes.BuildChangesTests.test_source_rename_into_docs_still_builds",
                "test_component_candidate.CandidateTests.test_docs_do_not_change_inputs_but_nested_runtime_markdown_does",
                "test_current_requirements.CurrentRequirementsTests.test_existing_version_rejects_foreign_metadata_or_unrelated_source",
                "test_prerelease_bootstrap.BootstrapTests.test_latest_beta_replaces_alpha",
                "test_release_branch_policy.ActualGitHistoryTests.test_real_ci_only_merge_preserves_reviewed_tree_and_rejects_runtime_change",
                "test_release_history.ReleaseHistoryTests.test_notes_exclude_already_released_develop_changes",
                "test_release_version_action.ReleaseVersionActionTests.test_feature_and_fix_choose_one_minor_bump",
            ]
            result = subprocess.run([sys.executable, "-B", "-m", "unittest", *cases],
                                    cwd=Path(__file__).resolve().parent, env=hostile,
                                    capture_output=True, text=True, timeout=180)
            self.assertEqual(snapshot(), before, "Fixture mutated the caller repository")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
