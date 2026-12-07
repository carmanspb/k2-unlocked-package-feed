"""Check central metadata inputs and artifact/source correspondence."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/component_sources.py"
SPEC = importlib.util.spec_from_file_location("component_sources", SCRIPT)
SOURCES = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SOURCES)
PROJECTS = {"k2-unlocked-config": {"repository": "carmanspb/k2-unlocked-config"}}
SOURCE = {"commit": "a" * 40, "tag": "v1.2.0-alpha.1"}


class ComponentSourcesTests(unittest.TestCase):
    def test_sources_use_configured_repository_and_exact_build(self):
        row = SOURCES.matrix({"k2-unlocked-config": SOURCE}, PROJECTS)["include"][0]
        self.assertEqual(row["repository"], "carmanspb/k2-unlocked-config")
        self.assertEqual(row["source"], "a" * 40)
        self.assertEqual(row["tag"], "v1.2.0-alpha.1")

    def test_rejects_unknown_projects_invalid_fields_and_refs(self):
        invalid = [{}, [], {"unknown": SOURCE},
                   {"k2-unlocked-config": {**SOURCE, "commit": "main"}},
                   {"k2-unlocked-config": {**SOURCE, "repository": "external/repo"}},
                   {"k2-unlocked-config": {**SOURCE, "tag": "--force"}},
                   {"k2-unlocked-config": {**SOURCE, "starting_tag": 1}}]
        for sources in invalid:
            with self.subTest(sources=sources), self.assertRaises(ValueError):
                SOURCES.matrix(sources, PROJECTS)

    def test_combination_rejects_mismatched_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "component-metadata-k2-unlocked-config/release-metadata.json"
            path.parent.mkdir()
            metadata = {"schema_version": 1, "repository": "carmanspb/k2-unlocked-config",
                        "commit": "a" * 40, "release_tag": SOURCE["tag"], "requires": []}
            path.write_text(json.dumps(metadata))
            combined = SOURCES.combine(root, {"k2-unlocked-config": SOURCE}, PROJECTS)
            self.assertEqual(combined["components"]["k2-unlocked-config"], metadata)
            metadata["commit"] = "b" * 40
            path.write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, "differs"):
                SOURCES.combine(root, {"k2-unlocked-config": SOURCE}, PROJECTS)
