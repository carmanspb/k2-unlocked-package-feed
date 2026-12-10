"""Retrieve an exact approved prior feed from CI or durable release storage."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from build_feed import digest, download, prior_feed_release_source, release_commit, releases
from candidate_sources import CandidateUnavailable, download_candidate, members

REPOSITORY = 'carmanspb/k2-unlocked-package-feed'
HASH = re.compile(r'[0-9a-f]{64}')
TAG = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,199}')


def from_candidate(previous, folder):
    artifact = download_candidate(previous['source'], {'repository': REPOSITORY}, folder / 'candidate.zip')
    with zipfile.ZipFile(artifact) as stream:
        files = members(stream)
        if 'apk-feed.tar.gz' not in files:
            raise ValueError('Prior candidate artifact lacks the signed feed bundle')
        target = folder / 'apk-feed.tar.gz'
        with stream.open(files['apk-feed.tar.gz']) as incoming, target.open('xb') as output:
            shutil.copyfileobj(incoming, output)
    if digest(target) != previous['sha256']:
        raise ValueError('Prior candidate feed bundle checksum differs')
    return target


def from_release(previous, folder):
    tag = previous.get('release_tag', '')
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ValueError('Select an exact prior feed release tag for durable fallback')
    selected = [item for item in releases(REPOSITORY) if item['tag_name'] == tag]
    if len(selected) != 1:
        raise ValueError('Expected one exact prior feed release, including drafts')
    release = selected[0]
    source = previous.get('source')
    if source:
        commit = release['target_commitish'] if release['draft'] else release_commit(REPOSITORY, tag)
        if commit != source['source_commit']:
            raise ValueError('Durable feed release differs from its selected control source')
    return download(REPOSITORY, release, 'apk-feed.tar.gz', folder / 'release', previous['sha256'])


def read_previous(previous, destination):
    if not isinstance(previous, dict) or not HASH.fullmatch(previous.get('sha256', '')):
        raise ValueError('Select the exact prior signed feed SHA-256')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        work = Path(directory)
        if 'source' in previous:
            try:
                source = from_candidate(previous, work)
            except CandidateUnavailable:
                source = from_release(previous, work)
        else:
            source = from_release(previous, work)
        if digest(source) != previous['sha256']:
            raise ValueError('Prior feed checksum differs from the approved baseline')
        with source.open('rb') as incoming, destination.open('xb') as output:
            shutil.copyfileobj(incoming, output)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--selection', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    previous = json.loads(args.selection.read_text()).get('previous_feed')
    if previous:
        read_previous(previous, args.output)
    if os.environ.get('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            output.write(f'present={str(bool(previous)).lower()}\n')
            if previous and not previous.get('source'):
                output.write(f'source-commit={prior_feed_release_source(previous)}\n')
