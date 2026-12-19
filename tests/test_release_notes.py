"""Tests for the shared release notes template, categories, and revision selection."""

import importlib.util
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / ".github/actions/release-notes/render.py"
SPEC = importlib.util.spec_from_file_location("release_notes", SCRIPT)
NOTES = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(NOTES)


def pr(number, title, labels, commit="a" * 40, body=""):
    return {"number": number, "title": title, "labels": [{"name": name} for name in labels],
            "merged_at": "2026-01-01", "merge_commit_sha": commit, "body": body}


class ReleaseNotesTests(unittest.TestCase):
    def test_template_filters_internal_changes_and_retains_empty_sections(self):
        notes = NOTES.render(NOTES.TEMPLATE.read_text(), [
            pr(1, "feat: Added a feature", []),
            pr(2, "ci: Changed the pipeline", ["feature"]),
            pr(3, "fix: Fixed a problem", ["ci"]),
            pr(4, "Unknown category", ["feature"]),
            pr(5, "feat!: Breaking change", ["feature"]),
        ], "owner/project", "v1.2.0", "v1.1.0", "Better printer controls.")
        self.assertIn("## Highlights\n\nBetter printer controls.", notes)
        self.assertIn("## 🚨 Breaking Changes\n\n- Breaking change", notes)
        self.assertIn("## ✨ New Features\n\n- Added a feature", notes)
        self.assertIn("## 🐛 Bug Fixes\n\n- Fixed a problem", notes)
        self.assertIn("## ⚡ Improvements\n\n## 🐛 Bug Fixes", notes)
        self.assertNotIn("Changed the pipeline", notes)
        self.assertIn("- Unknown category", notes)
        self.assertTrue(notes.endswith("**Full Changelog**: https://github.com/owner/project/compare/v1.1.0...v1.2.0\n"))

    def test_revision_range_excludes_unmerged_or_other_branch_prs(self):
        sha = "a" * 40
        other = "b" * 40
        with (patch.object(NOTES, "ancestor", return_value=True),
              patch.object(NOTES, "run", return_value=sha),
              patch.object(NOTES, "github_rows", return_value=[
                  pr(1, "feat: Included", [], sha),
                  pr(2, "feat: Other branch", [], other),
                  {**pr(3, "feat: Not merged", [], sha), "merged_at": None},
              ])):
            notes = NOTES.generate("owner/project", sha, "v1.1.0", "v1.0.0", "")
        self.assertIn("- Included", notes)
        self.assertNotIn("Other branch", notes)
        self.assertNotIn("Not merged", notes)

    def test_beta_notes_use_previous_draft_in_same_family(self):
        rows = [{"created_at": date, "tag_name": tag, "draft": True, "prerelease": True,
                 "target_commitish": sha * 40} for date, tag, sha in [
                     ("04", "failed-print-v1.0.0-beta.2", "e"),
                     ("03", "bed-debris-v1.0.0-beta.3", "a"),
                     ("02", "failed-print-v1.0.0-alpha.3", "b"),
                     ("01", "failed-print-v1.0.0-beta.1", "c")]]
        with (patch.object(NOTES, "github_rows", return_value=rows),
              patch.object(NOTES.subprocess, "run", side_effect=[
                  subprocess.CompletedProcess([], 1),
                  subprocess.CompletedProcess([], 0),
              ]),
              patch.object(NOTES, "baseline_commit", return_value="c" * 40) as baseline):
            self.assertEqual(NOTES.previous_tag("owner/project", "d" * 40, "failed-print-v1.0.1-beta.1"), "c" * 40)
            self.assertEqual(NOTES.previous_tag("owner/project", "d" * 40, "failed-print-v1.0.1"), "")
            baseline.assert_called_once_with(Path.cwd(), "c" * 40, "d" * 40)

    def test_failed_print_notes_exclude_bed_model(self):
        failed, bed = "a" * 40, "b" * 40
        with (patch.object(NOTES, "ancestor", return_value=True),
              patch.object(NOTES, "run", side_effect=[failed + "\n" + bed, "docs/failed-print-release-notes.md", "models/failed_print/manifest.json", ""]),
              patch.object(NOTES, "github_rows", return_value=[
                  pr(1, "feat: Failure detection", [], failed),
                  pr(2, "feat: Bed inspection", [], bed)])):
            notes = NOTES.generate("owner/project", failed, "failed-print-v1.1.0", "failed-print-v1.0.0", "")
        self.assertIn("Failure detection", notes)
        self.assertIn("chamber images", notes)
        self.assertIn(f"/blob/{failed}/docs/failed-print-release-notes.md#known-limitation", notes)
        self.assertNotIn("Bed inspection", notes)

    def test_conventional_titles_keep_user_facing_description(self):
        notes = NOTES.render(NOTES.TEMPLATE.read_text(), [
            pr(1, "feat(camera): Added preview controls", ["feature"]),
            pr(2, "fix!: Restored network setup", ["breaking-change"]),
            pr(3, "perf(stream): Reduced memory use", ["enhancement"]),
            pr(4, "fix: Restored existing behavior", []),
        ], "owner/project", "v1.2.0", "v1.1.0")
        for title in ("Added preview controls", "Restored network setup",
                      "Reduced memory use", "Restored existing behavior"):
            self.assertIn("- " + title, notes)
        self.assertNotIn("feat(camera):", notes)
        self.assertNotIn("fix!:", notes)

    def test_scope_prefix_preserves_parentheses_in_the_description(self):
        notes = NOTES.render(NOTES.TEMPLATE.read_text(), [
            pr(1, 'fix(camera): Handle "Error (code): message" responses', ['bug']),
            pr(2, 'feat(ui)!: Support labels (example): details', ['breaking-change']),
        ], 'owner/project', 'v1.2.0', 'v1.1.0')
        self.assertIn('- Handle "Error (code): message" responses', notes)
        self.assertIn('- Support labels (example): details', notes)
        self.assertNotIn('fix(camera):', notes)

    def test_breaking_footer_takes_precedence_over_feature_and_labels(self):
        notes = NOTES.render(NOTES.TEMPLATE.read_text(), [
            pr(1, "feat: Changed interface", ["ci"], body="Details.\n\nBREAKING CHANGE: Requires migration"),
            pr(2, "fix: A normal fix", ["breaking-change"]),
            pr(3, "chore: Internal maintenance", ["bug"]),
        ], "owner/project", "v2.0.0", "v1.0.0")
        self.assertIn("## 🚨 Breaking Changes\n\n- Changed interface", notes)
        self.assertIn("## 🐛 Bug Fixes\n\n- A normal fix", notes)
        self.assertNotIn("Internal maintenance", notes)

    def test_first_release_has_changelog_link(self):
        notes = NOTES.render(NOTES.TEMPLATE.read_text(), [], "owner/project", "v0.1.0-alpha.1", "")
        self.assertTrue(notes.endswith("---\n\n**Full Changelog**: https://github.com/owner/project/commits/v0.1.0-alpha.1\n"))
        for heading in ("Highlights", *NOTES.CATEGORIES.values()):
            self.assertIn(f"## {heading}\n", notes)
