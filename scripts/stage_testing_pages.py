"""Stage approved testing feeds even when a release draft has been removed."""
import os
from pathlib import Path
import subprocess
import tempfile
import zipfile


def recover_bundle(entry, directory, feed):
    source = entry['source']
    artifact = source['artifact_id']
    if source['repository'] != feed.FEED_REPOSITORY or type(artifact) is not int or artifact <= 0:
        raise ValueError('Expected a Package Feed artifact')
    archive = directory / 'candidate.zip'
    with archive.open('wb') as output:
        subprocess.run(['gh', 'api', f'repos/{feed.FEED_REPOSITORY}/actions/artifacts/{artifact}/zip'],
                       stdout=output, check=True, env=dict(os.environ, GH_TOKEN=os.environ['ARTIFACT_TOKEN']))
    if feed.digest(archive) != source['sha256']:
        raise ValueError('Unexpected testing feed artifact checksum')
    with zipfile.ZipFile(archive) as candidate:
        bundle = Path(candidate.extract('apk-feed.tar.gz', directory))
    if feed.digest(bundle) != entry['sha256']:
        raise ValueError('Unexpected testing feed bundle checksum')
    return bundle


def stage(feed, registry, site):
    publication = feed.load_registry(registry)
    tags = set(feed.run('gh', 'api', '--paginate', f'repos/{feed.FEED_REPOSITORY}/releases?per_page=100',
                        '--jq', '.[].tag_name').splitlines())
    site.mkdir()
    (site / 'CNAME').write_text('dev.k2unlocked.org\n')
    (site / '.nojekyll').touch()
    for channel in ('alpha', 'beta'):
        entries = feed.publication_entries(publication, channel)
        missing = [entry for entry in entries.values() if entry['release_tag'] not in tags]
        with tempfile.TemporaryDirectory() as directory:
            bundles = {}
            for index, entry in enumerate(missing):
                print(f"Recovering {entry['release_tag']} from its approved build", flush=True)
                destination = Path(directory) / str(index)
                destination.mkdir()
                bundles[entry['sha256']] = recover_bundle(entry, destination, feed)
            feed.stage(registry, site, channel=channel, candidate_bundles=bundles)


if __name__ == '__main__':
    import apk_feed
    stage(apk_feed, Path('development/config/apk-feeds.json'), Path('site').resolve())
