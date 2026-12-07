"""Keep candidate archives stable across build times and archive ordering."""

import gzip
import hashlib
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('normalize_candidate', ROOT / '.github/actions/component-candidate/normalize.py')
normalize = importlib.util.module_from_spec(spec)
spec.loader.exec_module(normalize)


class NormalizationTests(unittest.TestCase):
    def test_tar_metadata_and_gzip_headers_are_stable(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / 'one.tar.gz', Path(directory) / 'two.tar.gz']
            for index, path in enumerate(paths):
                with tarfile.open(path, 'w:gz') as archive:
                    for name in (['b', 'a'] if index else ['a', 'b']):
                        member = tarfile.TarInfo(name)
                        member.size, member.mode = 7, 0o755
                        member.uid, member.gid = 500 + index, 700 + index
                        member.uname, member.gname, member.mtime = 'builder', 'builder', 1000 + index
                        archive.addfile(member, io.BytesIO(b'payload'))
            self.assertNotEqual(paths[0].read_bytes(), paths[1].read_bytes())
            for path in paths:
                normalize.normalize_tar(path)
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())
            original = paths[0].read_bytes()
            normalize.normalize_tar(paths[0])
            self.assertEqual(paths[0].read_bytes(), original)
            with tarfile.open(paths[0]) as archive:
                self.assertEqual(archive.getnames(), ['a', 'b'])
                self.assertEqual(archive.getmember('a').mode, 0o755)
                self.assertEqual(archive.extractfile('a').read(), b'payload')

    def test_hardlink_chains_keep_file_bytes_and_symlinks_keep_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'links.tar.gz'
            with tarfile.open(path, 'w:gz') as archive:
                target = tarfile.TarInfo('z')
                target.size = 7
                archive.addfile(target, io.BytesIO(b'payload'))
                for name, link in [('a', 'z'), ('b', 'a')]:
                    member = tarfile.TarInfo(name)
                    member.type, member.linkname = tarfile.LNKTYPE, link
                    archive.addfile(member)
                member = tarfile.TarInfo('symbolic')
                member.type, member.linkname = tarfile.SYMTYPE, 'z'
                archive.addfile(member)
            normalize.normalize_tar(path)
            with tarfile.open(path) as archive:
                self.assertEqual(archive.extractfile('a').read(), b'payload')
                self.assertEqual(archive.extractfile('b').read(), b'payload')
                self.assertTrue(archive.getmember('symbolic').issym())
                self.assertEqual(archive.getmember('symbolic').linkname, 'z')

    def test_zip_metadata_is_stable_and_modes_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / 'one.zip', Path(directory) / 'two.zip']
            for index, path in enumerate(paths):
                with zipfile.ZipFile(path, 'w') as archive:
                    for name in (['b', 'a'] if index else ['a', 'b']):
                        member = zipfile.ZipInfo(name, (2025 + index, 1, 1, 0, 0, 0))
                        member.external_attr = 0o100755 << 16
                        archive.writestr(member, b'payload')
            for path in paths:
                normalize.normalize_zip(path)
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())
            original = paths[0].read_bytes()
            normalize.normalize_zip(paths[0])
            self.assertEqual(paths[0].read_bytes(), original)
            with zipfile.ZipFile(paths[0]) as archive:
                self.assertEqual(archive.read('a'), b'payload')
                self.assertEqual(archive.getinfo('a').external_attr >> 16, 0o100755)
