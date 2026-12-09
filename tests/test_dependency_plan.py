"""Verify dependency approval binds the complete package selection."""

import copy
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location("plan_dependencies", ROOT / "scripts/plan_dependencies.py")
PLAN = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PLAN)
PROJECTS = {name: {"repository": "carmanspb/" + name, "package": name}
            for name in ("k2-unlocked-config", "k2-unlocked-camera")}


def sources():
    return {"schema_version": 1,
            "platform": {"version": "1.0.0", "source_commit": "a" * 40, "sha256": "1" * 64},
            "packages": {name: {"repository": row["repository"], "source_commit": "b" * 40,
                                "sha256": "2" * 64, "version": "1.2.0"}
                         for name, row in PROJECTS.items()},
            "requires": [{"consumer": "k2-unlocked-camera", "provider": "k2-unlocked-config", "pull_request": 3}]}


class DependencyPlanTests(unittest.TestCase):
    def test_resolves_provider_minimum_before_apk_build(self):
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=True), \
                patch.object(PLAN.feed, "build_package") as build:
            result = PLAN.plan(sources(), PROJECTS, {}, lambda a, b: "=")
        self.assertEqual(result["dependencies"]["k2-unlocked-camera"], ["k2-unlocked-config>=1.2.0-r0"])
        build.assert_not_called()
        PLAN.verify(result, sources(), PLAN.plan_digest(result))

    def test_circular_requirements_keep_version_floors_and_form_a_group(self):
        data = sources()
        defaults = {"k2-unlocked-config": ["k2-unlocked-camera"]}
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=True):
            result = PLAN.plan(data, PROJECTS, defaults, lambda a, b: "=")
        self.assertEqual(result["coordinated_dependency_groups"], [["k2-unlocked-camera", "k2-unlocked-config"]])
        self.assertEqual(result["dependencies"]["k2-unlocked-camera"], ["k2-unlocked-config>=1.2.0-r0"])
        self.assertEqual(result["dependencies"]["k2-unlocked-config"], ["k2-unlocked-camera"])
        self.assertEqual(PLAN.feed.dependency_groups({"a": ["b"], "b": ["c"], "c": ["a"], "d": ["a"]}),
                         [["a", "b", "c"]])
        self.assertEqual(PLAN.feed.dependency_groups({"a": ["b"], "b": []}), [])

    def test_override_replaces_only_selected_row_and_requires_fresh_approval(self):
        data = sources()
        defaults = {"k2-unlocked-camera": ["k2-unlocked-config"],
                    "k2-unlocked-config": ["k2-unlocked-camera"]}
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=True):
            original = PLAN.plan(data, PROJECTS, defaults, lambda a, b: "=")
            data["dependency_overrides"] = {"k2-unlocked-camera": []}
            revised = PLAN.plan(data, PROJECTS, defaults, lambda a, b: "=")
        self.assertEqual(revised["dependencies"], {"k2-unlocked-camera": [], "k2-unlocked-config": ["k2-unlocked-camera"]})
        self.assertEqual(revised["original_dependencies"], {"k2-unlocked-camera": ["k2-unlocked-config>=1.2.0-r0"]})
        with self.assertRaisesRegex(ValueError, "does not match"):
            PLAN.verify(original, data, PLAN.plan_digest(original))
        PLAN.verify(revised, data, PLAN.plan_digest(revised))

    def test_override_rejects_invalid_or_unavailable_packages_and_versions(self):
        consumer = "k2-unlocked-camera"
        provider = "k2-unlocked-config"
        invalid = [{consumer: ["unknown"]}, {consumer: [consumer]}, {consumer: [provider, provider]},
                   {consumer: [provider + ">=bad"]}, {consumer: [provider + ">=2.0.0-r0"]},
                   {"unknown": []}, {consumer: "not a list"}]
        for overrides in invalid:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                PLAN.apply_overrides({consumer: [], provider: []}, overrides, sources()["packages"],
                                     lambda left, right: ">" if left > right else "=")

    def test_missing_required_change_fails_before_build(self):
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=False):
            with self.assertRaisesRegex(ValueError, "missing service change"):
                PLAN.plan(sources(), PROJECTS, {}, lambda a, b: "=")

    def test_rejects_incomplete_inventory_and_unknown_repository(self):
        for mutation in ("remove", "repository", "checksum"):
            data = sources()
            if mutation == "remove":
                del data["packages"]["k2-unlocked-camera"]
            elif mutation == "repository":
                data["packages"]["k2-unlocked-camera"]["repository"] = "untrusted/project"
            else:
                data["packages"]["k2-unlocked-camera"]["sha256"] = "bad"
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                PLAN.validate(data, PROJECTS)

    def test_previous_provider_version_avoids_unnecessary_dependency_bump(self):
        data = sources()
        data["history"] = {"k2-unlocked-config": [{"version": "1.0.0", "source_commit": "c" * 40}]}
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=True):
            result = PLAN.plan(data, PROJECTS, {}, lambda a, b: "<" if a < b else "=" if a == b else ">")
        self.assertEqual(result["dependencies"]["k2-unlocked-camera"], ["k2-unlocked-config>=1.0.0-r0"])

    def test_source_or_artifact_changes_invalidate_approval(self):
        data = sources()
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=True):
            result = PLAN.plan(data, PROJECTS, {}, lambda a, b: "=")
        changed = copy.deepcopy(data)
        changed["packages"]["k2-unlocked-camera"]["sha256"] = "3" * 64
        with self.assertRaisesRegex(ValueError, "does not match"):
            PLAN.verify(result, changed, PLAN.plan_digest(result))

    def test_dependency_edits_invalidate_approved_digest(self):
        data = sources()
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=True):
            result = PLAN.plan(data, PROJECTS, {}, lambda a, b: "=")
        approved = PLAN.plan_digest(result)
        result["dependencies"]["k2-unlocked-camera"] = []
        with self.assertRaisesRegex(ValueError, "does not match"):
            PLAN.verify(result, data, approved)

    def test_prior_promotion_provider_history_preserves_the_minimum_version(self):
        data = sources()
        data['history'] = {'k2-unlocked-config': [{'version': '1.0.0', 'source_commit': 'e' * 40}]}
        def ancestry(repo, older, newer):
            return older == newer or (older == 'd' * 40 and newer == 'b' * 40)
        with patch.object(PLAN.feed, 'merged_commit', return_value='e' * 40), \
                patch.dict(PLAN.release_source_contains.__globals__, source_contains=ancestry,
                           stable_source=lambda repo, commit: 'd' * 40), \
                patch.object(PLAN.feed, 'build_package') as build:
            result = PLAN.plan(data, PROJECTS, {}, lambda a, b: '<' if a < b else '=' if a == b else '>')
        self.assertEqual(result['dependencies']['k2-unlocked-camera'], ['k2-unlocked-config>=1.0.0-r0'])
        build.assert_not_called()

    def test_unverified_provider_promotion_is_rejected_before_apk_work(self):
        def unverified(repo, commit):
            raise ValueError('Promotion tree changed')
        with patch.object(PLAN.feed, 'merged_commit', return_value='e' * 40), \
                patch.dict(PLAN.release_source_contains.__globals__, source_contains=lambda *args: False,
                           stable_source=unverified), patch.object(PLAN.feed, 'build_package') as build:
            with self.assertRaisesRegex(ValueError, 'missing service change'):
                PLAN.plan(sources(), PROJECTS, {}, lambda a, b: '=')
            build.assert_not_called()
