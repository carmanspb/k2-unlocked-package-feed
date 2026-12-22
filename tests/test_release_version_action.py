"""Execute the pinned version calculator against real Git release histories."""

import os
from contextlib import chdir
import runpy
from pathlib import Path
import subprocess
import tempfile
import unittest


UPSTREAM = os.environ.get("K2_SEMANTIC_VERSION_SOURCE")
ACTION = Path(__file__).resolve().parents[1] / ".github/actions/release-version/action.yml"


@unittest.skipUnless(UPSTREAM, "Set K2_SEMANTIC_VERSION_SOURCE to the pinned upstream checkout")
class ReleaseVersionActionTests(unittest.TestCase):
    def setUp(self):
        import yaml

        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.upstream = Path(UPSTREAM).resolve()
        action = yaml.safe_load(ACTION.read_text())
        self.default_path = action["inputs"]["change-path"]["default"]
        self.config = next(step for step in action["runs"]["steps"] if step.get("id") == "version")
        pin = self.config["uses"].split("@")[1]
        actual = subprocess.check_output(
            ["git", "-C", str(self.upstream), "rev-parse", "HEAD"], text=True
        ).strip()
        self.assertEqual(actual, pin)
        self.defaults = {
            key: value.get("default", "") for key, value in
            yaml.safe_load((self.upstream / "action.yml").read_text())["inputs"].items()
        }
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.git("config", "commit.gpgsign", "false")
        self.commit("chore: initial baseline", "src/service")
        self.git("tag", "v1.2.3")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self, message, path):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(target.read_text() + "change\n" if target.exists() else "change\n")
        self.git("add", path)
        self.git("commit", "-qm", message)

    def calculate(self, path=None, namespace="", prefix="v", source="HEAD"):
        inputs = {**self.defaults, **self.config["with"],
                  "change_path": self.default_path if path is None else path, "namespace": namespace, "branch": source, "tag_prefix": prefix}
        output = self.root / "action-output"
        output.write_text("")
        env = {key: value for key, value in os.environ.items() if not key.startswith("INPUT_")}
        env.update({f"INPUT_{key.upper()}": str(value).lower() if isinstance(value, bool) else str(value)
                    for key, value in inputs.items()})
        env["GITHUB_OUTPUT"] = str(output)
        result = subprocess.run(["node", str(self.upstream / "dist/index.js")],
                                cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        rows = output.read_text().splitlines()
        values = {}
        index = 0
        while index < len(rows):
            name, delimiter = rows[index].split("<<", 1)
            index += 1
            end = rows.index(delimiter, index)
            values[name] = "\n".join(rows[index:end])
            index = end + 1
        calculated = self.root / "merge-version-output"
        calculated.write_text("")
        env.update({
            "GITHUB_OUTPUT": str(calculated), "CHANGE_PATH": inputs["change_path"],
            "TAG_PREFIX": prefix, "NAMESPACE": namespace,
            "SOURCE": values["current_commit"], "PREVIOUS_SOURCE": values["previous_commit"],
            "PREVIOUS_VERSION": values["previous_version"], "CHANGE": values["version_type"],
            "CHANGED": values["changed"], "IS_TAGGED": values["is_tagged"],
        })
        result = subprocess.run(["python3", str(ACTION.with_name("merge_version.py"))],
                                cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        output_names = {"tag": "version_tag", "version": "version", "change": "version_type"}
        for row in calculated.read_text().splitlines():
            name, value = row.split("=", 1)
            values[output_names[name]] = value
        return values

    def test_feature_and_fix_choose_one_minor_bump(self):
        self.commit("fix: repair service", "src/service")
        self.commit("feat: add controls", "src/service")
        result = self.calculate()
        self.assertEqual(result["version_tag"], "v1.3.0")
        self.assertEqual(result["changed"], "true")

    def merge_pull_request(self, message, path):
        base = self.git("branch", "--show-current")
        self.git("switch", "-qc", "topic")
        self.commit("Implement changes", path)
        self.git("switch", "-q", base)
        self.git("merge", "--no-ff", "-qm", f"Merge pull request #8\n\n{message}", "topic")

    def test_feature_in_pull_request_merge_selects_minor(self):
        self.merge_pull_request("feat(failed-print): add INT8 classifier", "src/service")
        result = self.calculate("src")
        self.assertEqual(result["version_tag"], "v1.3.0")
        self.assertEqual(result["version_type"], "minor")

    def test_breaking_footer_in_pull_request_merge_selects_major(self):
        self.merge_pull_request("fix: change settings\n\nBREAKING CHANGE: migrate settings", "src/service")
        self.assertEqual(self.calculate("src")["version_tag"], "v2.0.0")

    def test_other_model_feature_merge_does_not_upgrade_a_patch(self):
        self.merge_pull_request("feat: add obstruction detection", "other/model")
        self.commit("fix: repair classifier", "src/service")
        self.assertEqual(self.calculate("src")["version_tag"], "v1.2.4")

    def test_breaking_footer_selects_major(self):
        self.commit("fix: configuration\n\nBREAKING CHANGE: migrate configuration", "src/service")
        self.assertEqual(self.calculate()["version_tag"], "v2.0.0")

    def test_breaking_footer_overrides_documentation_prefix(self):
        self.commit("docs: remove obsolete configuration\n\nBREAKING CHANGE: migrate configuration", "src/service")
        self.assertEqual(self.calculate()["version_tag"], "v2.0.0")

    def test_build_recipe_change_is_releasable(self):
        self.commit("ci: update build toolchain", ".github/actions/prepare-candidate-payload/action.yml")
        self.assertEqual(self.calculate()["version_tag"], "v1.2.4")

    def test_ci_only_changes_do_not_release_even_with_breaking_title(self):
        self.commit("feat!: revise CI", ".github/workflows/build.yml")
        self.commit("fix: adjust tests", "tests/test_runtime.py")
        self.assertEqual(self.calculate()["changed"], "false")

    def test_fix_selects_patch(self):
        self.commit("fix: repair service", "src/service")
        self.assertEqual(self.calculate()["version_tag"], "v1.2.4")

    def test_docs_do_not_release(self):
        self.commit("docs: explain setup", "README.md")
        self.assertEqual(self.calculate()["changed"], "false")

    def test_other_service_changes_preserve_service_version(self):
        self.git("tag", "v0.4.0-network")
        self.commit("feat: other service", "other/service")
        result = self.calculate("src", "network")
        self.assertEqual(result["version_tag"], "v0.4.0-network")
        self.assertEqual(result["changed"], "false")

    def test_service_feature_uses_independent_baseline(self):
        self.git("tag", "v0.4.0-network")
        self.commit("feat: network settings", "src/service")
        self.assertEqual(self.calculate("src", "network")["version_tag"], "v0.5.0-network")

    def test_prerelease_tags_preserve_stable_baseline(self):
        self.commit("feat: network settings", "src/service")
        self.git("tag", "v1.3.0-alpha.1")
        self.git("tag", "v1.3.0-beta.1")
        self.assertEqual(self.calculate()["version_tag"], "v1.3.0")

    def test_fixes_after_beta_increment_patch(self):
        self.git("tag", "-d", "v1.2.3")
        self.git("tag", "v0.1.0-alpha.1")
        bootstrap = runpy.run_path(str(ACTION.with_name("bootstrap.py")))["baseline"]
        self.commit("fix: repair service", "src/service")
        with chdir(self.root):
            alias = bootstrap("HEAD", "v")
        self.assertEqual(self.calculate()["version_tag"], "v0.1.1")
        self.git("tag", "-d", alias["tag"])
        self.git("tag", "v0.1.1-alpha.1")
        self.commit("feat: add controls", "src/service")
        with chdir(self.root):
            alias = bootstrap("HEAD", "v")
        self.assertEqual(self.calculate()["version_tag"], "v0.2.0")
        self.git("tag", "-d", alias["tag"])
        self.git("tag", "v0.2.0-beta.1")
        self.commit("fix: improve controls", "src/service")
        with chdir(self.root):
            alias = bootstrap("HEAD", "v")
        self.assertEqual(self.calculate()["version_tag"], "v0.2.1")
        self.git("tag", "-d", alias["tag"])
        self.assertNotIn("v0.1.0", self.git("tag", "--list").splitlines())

    def test_promote_unchanged_then_count_only_new_changes(self):
        bootstrap = runpy.run_path(str(ACTION.with_name("bootstrap.py")))["baseline"]
        self.commit("feat!: new interface", "src/service")
        self.git("tag", "v2.0.0-alpha.1")
        self.git("tag", "v2.0.0-beta.1")
        with chdir(self.root):
            alias = bootstrap("HEAD", "v")
        self.assertEqual(self.calculate()["version_tag"], "v2.0.0")
        self.commit("build(platform): change payload", "src/service")
        self.assertEqual(self.calculate()["version_tag"], "v2.0.1")
        self.commit("feat: timelapse", "src/service")
        self.assertEqual(self.calculate()["version_tag"], "v2.1.0")
        self.git("tag", "-d", alias["tag"])

    def test_current_stable_tag_is_recognized(self):
        self.assertEqual(self.calculate()["is_tagged"], "true")

    def test_shipped_nested_markdown_remains_a_release_input(self):
        self.commit("fix: correct runtime prompt", "src/prompts/default.md")
        result = self.calculate()
        self.assertEqual(result["version_tag"], "v1.2.4")
        self.assertEqual(result["changed"], "true")

    def test_fork_prefix_ignores_reachable_upstream_stable_tags(self):
        self.git("tag", "v99.0.0")
        result = self.calculate(prefix="k2-v")
        self.assertEqual(result["previous_commit"], "")
        self.assertEqual(result["previous_version"], "0.0.0")
        self.assertNotEqual(result["version_tag"], "k2-v99.0.0")

    def test_fork_prefix_uses_only_its_own_stable_baseline(self):
        self.git("tag", "k2-v0.4.0")
        self.git("tag", "v99.0.0")
        self.commit("fix: repair K2 runtime", "src/service")
        result = self.calculate(prefix="k2-v")
        self.assertEqual(result["previous_version"], "0.4.0")
        self.assertEqual(result["version_tag"], "k2-v0.4.1")

    def test_stable_promotion_tag_remains_the_develop_baseline(self):
        baseline = self.git("rev-parse", "HEAD")
        self.git("branch", "main", baseline)
        self.git("switch", "-qc", "develop")
        self.commit("feat: add controls", "src/service")
        promoted = self.git("rev-parse", "HEAD")
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "chore: promote develop", "develop")
        workflow = self.git("rev-parse", "HEAD")
        result = self.calculate(source=promoted)
        self.assertEqual(result["version_tag"], "v1.3.0")
        self.assertEqual(result["current_commit"], promoted)
        self.assertNotEqual(result["current_commit"], workflow)
        self.git("tag", "v1.3.0", promoted)
        self.git("switch", "-q", "develop")
        self.commit("fix: repair controls", "src/service")
        result = self.calculate()
        self.assertEqual(result["version_tag"], "v1.3.1")
        self.assertEqual(result["previous_commit"], promoted)
        self.assertEqual(self.git("tag", "--list", "v1.3.0*"), "v1.3.0")

    def test_model_version_workflow_keeps_the_existing_path_for_other_packages(self):
        import yaml

        workflow = ACTION.parents[2] / "workflows/prepare-component-candidate.yml"
        resolve = yaml.safe_load(workflow.read_text())["jobs"]["resolve"]
        self.assertEqual(resolve["env"]["PRINT_WATCH_MODEL"],
                         "${{ inputs.package == 'k2-print-watch-model-bed-debris' || "
                         "inputs.package == 'k2-print-watch-model-failed-print' }}")
        steps = {step["id"]: step for step in resolve["steps"] if "id" in step}
        self.assertEqual(steps["version"]["if"], "env.PRINT_WATCH_MODEL != 'true'")
        self.assertTrue(steps["version"]["uses"].endswith("@99094647254d491fa64efd138f9701a7a06958cb"))
        self.assertEqual(steps["model-version"]["if"],
                         "env.PRINT_WATCH_MODEL == 'true' && steps.baseline.outputs.unchanged-tag == ''")
        self.assertEqual(steps["model-version"]["with"], steps["version"]["with"])
        keys = list(steps)
        self.assertLess(keys.index("version"), keys.index("baseline"))
        self.assertLess(keys.index("baseline"), keys.index("model-version"))

    def test_source_input_rejects_refs_and_shell_syntax(self):
        import yaml

        action = yaml.safe_load(ACTION.read_text())
        validation = action["runs"]["steps"][0]["run"]
        self.assertEqual(self.config["with"]["branch"], "${{ inputs.source-sha }}")
        for source in ("HEAD", "a" * 40, "main", "a" * 39, "A" * 40, "$(false)"):
            with self.subTest(source=source):
                result = subprocess.run(["bash", "-c", validation],
                                        env={**os.environ, "VERSION_SOURCE": source})
                self.assertEqual(result.returncode == 0, source in ("HEAD", "a" * 40))

    def test_literal_breaking_syntax_in_description_remains_a_patch(self):
        self.commit('fix(ui): show literal (item)!: in errors', 'src/service')
        self.assertEqual(self.calculate()['version_tag'], 'v1.2.4')

    def test_scoped_breaking_prefix_still_selects_major(self):
        self.commit('fix(ui)!: migrate controls', 'src/service')
        self.assertEqual(self.calculate()['version_tag'], 'v2.0.0')

    def test_scoped_feature_prefix_still_selects_minor(self):
        self.commit('feat(ui): add controls (example): details', 'src/service')
        self.assertEqual(self.calculate()['version_tag'], 'v1.3.0')
