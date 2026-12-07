"""Check version conversion, requirement resolution, and service payloads."""

import importlib.util
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/build_feed.py"
SPEC = importlib.util.spec_from_file_location("feed", SCRIPT)
FEED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FEED)


class FeedTests(unittest.TestCase):
    def test_apk_versions(self):
        self.assertEqual(FEED.apk_version("0.1.0-alpha.1"), "0.1.0_alpha1")
        self.assertEqual(FEED.apk_version("v1.2.3"), "1.2.3")

    def test_requirements_use_strongest_minimum(self):
        services = {
            "k2-system": {"source_commit": "a" * 40},
            "k2-network": {"source_commit": "b" * 40},
        }
        requirements = [{
            "consumer": f"{FEED.SERVICES}/k2-network",
            "provider": f"{FEED.SERVICES}/k2-system",
            "pull_request": number,
        } for number in (1, 2)]
        with patch.object(FEED, "merged_commit", side_effect=["c" * 40, "d" * 40]), patch.object(
            FEED, "contains", return_value=True
        ):
            result = FEED.resolve_dependencies(
                {"k2-network": ["k2-system"]}, services, requirements, "e" * 40,
                lambda _, commit: "1.0.0-r0" if commit.startswith("c") else "1.1.0-r0",
                lambda left, right: ">" if left > right else "<",
            )
        self.assertEqual(result["k2-network"], ["k2-system>=1.1.0-r0"])

    def test_rejects_unmet_platform_requirement(self):
        requirement = {"consumer": f"{FEED.SERVICES}/k2-system",
                       "provider": FEED.PLATFORM, "pull_request": 1}
        with patch.object(FEED, "merged_commit", return_value="a" * 40), patch.object(
            FEED, "contains", return_value=False
        ):
            with self.assertRaisesRegex(ValueError, "requires Platform"):
                FEED.resolve_dependencies({}, {"k2-system": {}}, [requirement], "b" * 40,
                                          None, None)

    def test_rejects_unsafe_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "payload.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                member = tarfile.TarInfo("../escape")
                stream.addfile(member)
            with self.assertRaises(ValueError):
                FEED.install_payload(archive, root / "output", {})

    def test_maps_flat_files_and_directory_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            (source / "dist/assets").mkdir(parents=True)
            (source / "dist/index.html").write_text("index")
            (source / "dist/assets/app.js").write_text("javascript")
            (source / "service").write_text("binary")
            (source / "service").chmod(0o755)
            archive = root / "payload.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                stream.add(source, arcname=".")
            output = root / "output"
            FEED.install_payload(archive, output, {
                "files": {"service": "/usr/sbin/service"},
                "directories": {"dist": "/var/www/application"},
            })
            self.assertEqual((output / "usr/sbin/service").stat().st_mode & 0o777, 0o755)
            self.assertEqual((output / "var/www/application/assets/app.js").read_text(), "javascript")
            self.assertEqual((output / "var/www/application/index.html").read_text(), "index")

    def test_installed_rootfs_paths_are_not_implicit_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            (source / "usr/sbin").mkdir(parents=True)
            (source / "usr/sbin/service").write_text("binary")
            archive = root / "payload.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                stream.add(source, arcname=".")
            with self.assertRaisesRegex(ValueError, "Missing mapped payload"):
                FEED.install_payload(archive, root / "output", {
                    "files": {"service": "/usr/sbin/service"},
                })

    def test_test_only_records_unvalidated_platform_requirement(self):
        requirement = {"consumer": f"{FEED.SERVICES}/k2-system",
                       "provider": FEED.PLATFORM, "pull_request": 1}
        pending = []
        with patch.object(FEED, "merged_commit", return_value="a" * 40):
            result = FEED.resolve_dependencies({}, {"k2-system": {}}, [requirement], None,
                                               None, None, unresolved_platform=pending)
        self.assertEqual(result, {"k2-system": []})
        self.assertEqual(pending, [requirement])
