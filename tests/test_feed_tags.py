"""Verify automatic feed snapshot allocation."""

import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/next_feed_tag.py"
SPEC = importlib.util.spec_from_file_location("feed_tags", SCRIPT)
TAGS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TAGS)


class FeedTagTests(unittest.TestCase):
    def test_first_snapshot(self):
        self.assertEqual(TAGS.next_feed_tag("1.1.1", []), "platform-1.1.1-feed-1")

    def test_snapshot_counter_spans_compatible_platform_versions(self):
        tags = [
            "platform-1.1.1-feed-1",
            "platform-1.2.0-feed-4",
            "platform-1.2.0-alpha.1-feed-3",
            "platform-2.0.0-feed-99",
            "unrelated-tag",
        ]
        self.assertEqual(TAGS.next_feed_tag("1.3.0", tags), "platform-1.3.0-feed-5")
        self.assertEqual(TAGS.next_feed_tag("3.0.0", tags), "platform-3.0.0-feed-1")

    def test_invalid_platform_version(self):
        with self.assertRaises(ValueError):
            TAGS.next_feed_tag("v1.1.1", [])
