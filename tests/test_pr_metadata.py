from pathlib import Path
import sys
import tomllib
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_pr_metadata import PROJECTS, validate


class PRMetadataTests(unittest.TestCase):
    def setUp(self):
        self.projects = tomllib.loads(PROJECTS.read_text())["projects"]
        self.provider = Mock()
        self.repo = "carmanspb/k2-unlocked-touchscreen"

    def validate(self, title="fix(wizard)!: Update calibration", body=None):
        validate(self.repo, {"number": 79, "title": title, "body": body}, self.projects, self.provider)

    def test_dependency_is_optional(self):
        self.validate()
        self.provider.assert_not_called()

    def test_invalid_title(self):
        with self.assertRaisesRegex(ValueError, "conventional PR title"):
            self.validate(title="Update calibration")

    def test_fluidd_accepts_translation_and_typing_titles(self):
        for title in ("i18n(sl): Update Slovenian translations", "types: Add metadata typing"):
            with self.subTest(title=title):
                with self.assertRaisesRegex(ValueError, "conventional PR title"):
                    self.validate(title=title)
                validate(
                    "carmanspb/k2-unlocked-fluidd",
                    {"number": 30, "title": title, "body": None},
                    self.projects,
                    self.provider,
                )

    def test_requires_rejects_trailing_punctuation(self):
        with self.assertRaisesRegex(ValueError, "invalid requirement"):
            self.validate(body="Requires: k2-unlocked-touchscreen -> k2-unlocked-platform-services/k2-system#69.")

    def test_requires_names_service_package(self):
        with self.assertRaisesRegex(ValueError, "Name a package"):
            self.validate(body="Requires: k2-unlocked-touchscreen -> k2-unlocked-platform-services#69")

    def test_requires_verifies_provider_pr(self):
        self.validate(body="Requires: k2-unlocked-touchscreen -> k2-unlocked-platform-services/k2-system#69")
        self.provider.assert_called_once_with("carmanspb/k2-unlocked-platform-services", 69)
