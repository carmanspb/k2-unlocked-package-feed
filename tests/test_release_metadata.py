"""Verify dependency declarations and published release selection."""

import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/collect_release_requirements.py"
SPEC = importlib.util.spec_from_file_location("collector", SCRIPT)
COLLECTOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COLLECTOR)
REPO = "carmanspb/k2-unlocked-platform-services"
SHA = "a" * 40


class ReleaseMetadataTests(unittest.TestCase):
    def test_parser(self):
        declaration = "Requires: k2-unlocked-platform-services/k2-network -> k2-unlocked-platform#55"
        self.assertEqual(
            list(COLLECTOR.requirements(REPO, 12, declaration)),
            [("k2-unlocked-platform-services/k2-network", "k2-unlocked-platform", 55)],
        )
        with self.assertRaises(ValueError):
            list(COLLECTOR.requirements(REPO, 12, "Requires: incorrect"))

    def test_drafts_and_prereleases_do_not_become_default(self):
        releases = "\n".join(json.dumps({
            "tag_name": tag, "draft": draft, "prerelease": prerelease, "published_at": date, "assets": [],
        }) for tag, draft, prerelease, date in [
            ("v0.3.0", True, False, None),
            ("v0.2.0-alpha.1", False, True, "2026-12-06"),
            ("v0.1.0", False, False, "2026-12-05"),
        ])
        with patch.object(subprocess, "check_output", side_effect=[releases, SHA]), patch.object(
            subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ):
            self.assertEqual(
                COLLECTOR.release_baseline(Path("."), REPO, SHA, "", "v0.3.0"),
                ("v0.1.0", SHA, None),
            )
        with patch.object(subprocess, "check_output", return_value=releases):
            with self.assertRaisesRegex(ValueError, "not a published release"):
                COLLECTOR.release_baseline(Path("."), REPO, SHA, "v0.3.0", "v0.4.0")

    def test_integration_branch_merge_is_included(self):
        outer = "b" * 40
        inner = "c" * 40
        response = json.dumps({
            "number": 12, "merged_at": "2026-12-05",
            "merge_commit_sha": inner,
            "body": "Requires: k2-unlocked-platform-services/k2-network -> k2-unlocked-platform#55",
        })
        with patch.object(subprocess, "check_output", side_effect=[
            f"{outer}\n{inner}\n", "", response,
        ]) as command:
            self.assertEqual(
                COLLECTOR.collect(Path("."), REPO, outer),
                [{"consumer": "k2-unlocked-platform-services/k2-network",
                  "provider": "k2-unlocked-platform", "pull_request": 55}],
            )
        self.assertEqual(command.call_args_list[0].args[0],
                         ["git", "-C", ".", "rev-list", outer])

    def test_initial_release_ignores_prereleases_unless_explicit(self):
        releases = json.dumps({
            "tag_name": "v0.1.0-alpha.2", "draft": False, "prerelease": True,
            "published_at": "2026-12-05", "assets": [],
        })
        with patch.object(subprocess, "check_output", return_value=releases) as command:
            self.assertEqual(
                COLLECTOR.release_baseline(Path("."), REPO, SHA, "", "v0.1.0-alpha.3"),
                ("", None, None),
            )
            self.assertEqual(command.call_count, 1)
        with patch.object(subprocess, "check_output", side_effect=[releases, SHA]), patch.object(
            subprocess, "run", return_value=subprocess.CompletedProcess([], 0)
        ):
            self.assertEqual(
                COLLECTOR.release_baseline(Path("."), REPO, SHA, "v0.1.0-alpha.2", "v0.1.0-alpha.3"),
                ("v0.1.0-alpha.2", SHA, None),
            )
