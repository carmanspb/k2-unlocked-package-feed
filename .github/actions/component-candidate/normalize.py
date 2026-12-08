"""Normalize payload archive metadata without changing file bytes or modes."""

import gzip
import copy
import os
from pathlib import Path
import tarfile
import tempfile
import zipfile


def normalize_tar(path):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            with tarfile.open(path, 'r:gz') as source, \
                    gzip.GzipFile(filename='', mode='wb', fileobj=output, mtime=0) as compressed, \
                    tarfile.open(fileobj=compressed, mode='w', format=tarfile.PAX_FORMAT) as target:
                for original in sorted(source.getmembers(), key=lambda item: item.name):
                    member = copy.copy(original)
                    member.uid = member.gid = member.mtime = 0
                    member.uname = member.gname = ''
                    member.pax_headers = {k: v for k, v in member.pax_headers.items()
                                          if k not in {'mtime', 'atime', 'ctime', 'uid', 'gid', 'uname', 'gname'}}
                    stream = source.extractfile(original) if original.isfile() or original.islnk() else None
                    if member.islnk():
                        member.type, member.linkname = tarfile.REGTYPE, ''
                        member.size = stream.seek(0, 2)
                        stream.seek(0)
                    target.addfile(member, stream)
                    if stream is not None:
                        stream.close()
            output.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def normalize_zip(path):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            with zipfile.ZipFile(path) as source, zipfile.ZipFile(output, 'w',
                    compression=zipfile.ZIP_DEFLATED, compresslevel=9) as target:
                for original in sorted(source.infolist(), key=lambda item: item.filename):
                    member = zipfile.ZipInfo(original.filename, (1980, 1, 1, 0, 0, 0))
                    member.create_system = 3
                    member.external_attr = original.external_attr
                    member.compress_type = zipfile.ZIP_DEFLATED
                    target.writestr(member, source.read(original))
            output.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def normalize_payloads(directory):
    for path in directory.glob('*.tar.gz'):
        normalize_tar(path)
    for path in directory.glob('*.zip'):
        normalize_zip(path)
