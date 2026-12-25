"""Verify dependency approval binds the complete package selection."""

import copy
import importlib.util
from pathlib import Path
import sys
from threading import Barrier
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
    def test_rebuilt_stable_rootfs_is_rejected_before_dependency_approval(self):
        data = sources()
        data["requires"] = []
        previous = {"platform_version": "1.0.0", "platform_rootfs_sha256": "2" * 64}
        with self.assertRaisesRegex(ValueError, "Platform 1.0.0.*expected " + "2" * 64 + ".*actual " + "1" * 64):
            PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=previous)
        data["platform"]["sha256"] = "2" * 64
        PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=previous)
        data["platform"].update(version="1.0.1", sha256="3" * 64)
        PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=previous)

    def test_platform_upgrade_is_reviewed_and_selected_platform_must_contain_pr(self):
        data = sources()
        data['repository_scope'] = 'platform'
        data['platform']['version'] = '2.0.1-beta.1'
        data['requires'] = [{'consumer': 'k2-unlocked-camera',
                             'provider': 'k2-unlocked-platform', 'pull_request': 159}]
        previous = {'platform_version': '2.0.0-beta.1'}
        with patch.object(PLAN.feed, 'merged_commit', return_value='c' * 40), \
                patch.object(PLAN, 'release_source_contains', return_value=True):
            result = PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=previous)
        self.assertEqual(result['platform_compatibility'], {
            'repository_scope': 'platform', 'supported_platforms': {'2.0.1-beta.1': '1' * 64},
            'previous_platform_version': '2.0.0-beta.1', 'firmware_upgrade_required': True})
        with patch.object(PLAN.feed, 'merged_commit', return_value='c' * 40), \
                patch.object(PLAN, 'release_source_contains', return_value=False):
            with self.assertRaisesRegex(ValueError, 'requires Platform PR #159'):
                PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=previous)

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

    def signed_baseline(self, data):
        prior = copy.deepcopy(data)
        prior["packages"]["k2-unlocked-config"]["source_commit"] = "d" * 40
        prior["packages"]["k2-unlocked-config"]["version"] = "1.1.0"
        return {"candidate_sources": prior, "packages": {"k2-unlocked-camera": {
            "inputs": {"dependencies": ["k2-unlocked-config>=1.0.0-r0"]}}}}

    @staticmethod
    def compare(left, right):
        return "<" if left < right else ">" if left > right else "="

    def test_carries_approved_floor_forward_without_rechecking_the_old_pr(self):
        data = sources()
        prior = self.signed_baseline(data)
        with patch.object(PLAN.feed, "merged_commit") as merged, \
                patch.object(PLAN, "release_source_contains", return_value=True) as ancestry:
            result = PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=prior)
        self.assertEqual(result["dependencies"]["k2-unlocked-camera"], ["k2-unlocked-config>=1.0.0-r0"])
        merged.assert_not_called()
        ancestry.assert_called_once_with("carmanspb/k2-unlocked-config", "d" * 40, "b" * 40)

    def test_new_requirement_resolves_from_the_baseline_without_scanning_older_history(self):
        data = sources()
        prior = self.signed_baseline(data)
        data["history"] = {"k2-unlocked-config": [{"source_commit": "older", "version": "1.0.0"}]}
        data["requires"].append({**data["requires"][0], "pull_request": 4})
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40) as merged, \
                patch.object(PLAN, "release_source_contains", return_value=True):
            result = PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=prior)
        merged.assert_called_once_with("carmanspb/k2-unlocked-config", 4)
        self.assertEqual(result["dependencies"]["k2-unlocked-camera"], ["k2-unlocked-config>=1.1.0-r0"])

    def test_diverged_provider_revalidates_the_original_requirement(self):
        data = sources()
        prior = self.signed_baseline(data)
        with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40), \
                patch.object(PLAN, "release_source_contains", return_value=False):
            with self.assertRaisesRegex(ValueError, "missing service change"):
                PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=prior)

    def test_does_not_carry_forward_a_removed_requirement_or_a_prior_override(self):
        for remove in (True, False):
            with self.subTest(remove=remove):
                data = sources()
                prior = self.signed_baseline(data)
                if remove:
                    prior["candidate_sources"]["requires"].append({**data["requires"][0], "pull_request": 2})
                else:
                    prior["candidate_sources"]["dependency_overrides"] = {"k2-unlocked-camera": []}
                with patch.object(PLAN.feed, "merged_commit", return_value="c" * 40) as merged, \
                        patch.object(PLAN, "release_source_contains", return_value=True):
                    PLAN.plan(data, PROJECTS, {}, self.compare, previous_manifest=prior)
                merged.assert_called_once_with("carmanspb/k2-unlocked-config", 3)

    def test_resolves_independent_provider_repositories_concurrently(self):
        data = sources()
        data["requires"].append({"consumer": "k2-unlocked-config",
                                 "provider": "k2-unlocked-camera", "pull_request": 7})
        workers = Barrier(2)

        def merged_commit(repository, number):
            workers.wait(timeout=3)
            return "c" * 40

        with patch.object(PLAN.feed, "merged_commit", side_effect=merged_commit), \
                patch.object(PLAN, "release_source_contains", return_value=True):
            result = PLAN.plan(data, PROJECTS, {}, self.compare)
        self.assertEqual(result["dependencies"], {
            "k2-unlocked-camera": ["k2-unlocked-config>=1.2.0-r0"],
            "k2-unlocked-config": ["k2-unlocked-camera>=1.2.0-r0"],
        })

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
