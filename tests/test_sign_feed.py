"""Verify candidate inventory before the signing key is used."""

import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sign_feed


class SigningTests(unittest.TestCase):
    def test_candidate_rejects_key_or_unlisted_artifact(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            candidate = root / "candidate.tar.gz"
            with tarfile.open(candidate, "w:gz") as stream:
                key = tarfile.TarInfo("private.pem")
                stream.addfile(key)
            with self.assertRaisesRegex(ValueError, "Unexpected candidate member"):
                sign_feed.unpack_candidate(candidate, root / "unpacked")

    def test_candidate_checksum(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            folder = source / "armv7"
            folder.mkdir(parents=True)
            package = folder / "service-1.0.0-r0.apk"
            package.write_bytes(b"fixture")
            index = folder / "Packages.adb"
            index.write_bytes(b"fixture index")
            manifest = {"schema_version": 1, "architecture": "armv7",
                        "index_sha256": sign_feed.digest(index),
                        "packages": {"service": {"asset": package.name, "sha256": "0" * 64}}}
            (source / "manifest.json").write_text(json.dumps(manifest))
            candidate = root / "candidate.tar.gz"
            with tarfile.open(candidate, "w:gz") as stream:
                stream.add(folder, arcname="armv7")
                stream.add(source / "manifest.json", arcname="manifest.json")
            with self.assertRaisesRegex(ValueError, "Candidate checksum mismatch"):
                sign_feed.unpack_candidate(candidate, root / "unpacked")

            manifest.update(schema_version=2, repository_scope='platform', candidate_channel='beta')
            manifest['packages']['service']['sha256'] = sign_feed.digest(package)
            (source / 'manifest.json').write_text(json.dumps(manifest))
            with tarfile.open(candidate, 'w:gz') as stream:
                stream.add(folder, arcname='armv7')
                stream.add(source / 'manifest.json', arcname='manifest.json')
            checked = sign_feed.unpack_candidate(candidate, root / 'scoped')
            self.assertEqual(checked['schema_version'], 2)
            self.assertEqual(checked['repository_scope'], 'platform')
