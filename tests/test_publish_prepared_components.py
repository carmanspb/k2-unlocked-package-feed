"""Exercise shared publication without contacting GitHub."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import publish_prepared_components as publisher


class PublicationTests(unittest.TestCase):
    def test_root_draft_retries_and_channel_publication(self):
        for repository, channel, expect_public in (
            (publisher.gate.DISTRIBUTION, 'stable', False),
            (publisher.gate.DISTRIBUTION, 'alpha', False),
            (publisher.gate.DISTRIBUTION, 'beta', False),
            (publisher.gate.FEED, 'stable', True),
            ('carmanspb/k2-unlocked-config', 'stable', True),
            (publisher.gate.FEED, 'beta', False),
            ('carmanspb/k2-unlocked-config', 'alpha', False),
        ):
            with self.subTest(repository=repository, channel=channel), tempfile.TemporaryDirectory() as directory:
                path = Path(directory)
                tag = 'v9.0.0' + ('' if channel == 'stable' else f'-{channel}.1')
                firmware = f'k2-unlocked-{tag}.zip'
                names = {firmware, firmware + '.sha256', 'updater.cpio.gz', 'assembly-inputs.json',
                         'release-identity.json', 'apk-feed-manifest.json'}
                for name in names | {'release-notes.md'}:
                    (path / name).write_text(name)
                checksum = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir()}
                source = 'a' * 40
                record = dict(repository=repository, tag=tag, tags={tag: source}, channel=channel,
                              release_required=True, assets=directory, checksums=checksum)
                releases = []
                calls = []

                def create(command, **kwargs):
                    payload = json.loads(kwargs['input'])
                    self.assertTrue(payload['draft'])
                    self.assertEqual(payload['body'], 'release-notes.md')
                    release = dict(payload, id=1, assets=[], published_at=None)
                    releases.append(release)
                    calls.append('create')
                    return json.dumps(release)

                def write(command, **kwargs):
                    release = releases[0]
                    if 'POST' in command:
                        asset = Path(command[-1]).name
                        release['assets'].append({'name': asset, 'digest': 'sha256:' + checksum[asset]})
                        calls.append('upload')
                    elif 'PATCH' in command:
                        release.update(json.loads(kwargs['input']))
                        release['published_at'] = 'published'
                        calls.append('publish')
                    else:
                        self.fail(f'Unexpected write: {command}')

                with (patch.object(publisher, 'existing_tag', return_value=source),
                      patch.object(publisher, 'existing_release', side_effect=lambda *_: releases[0] if releases else None),
                      patch.object(publisher.candidates, 'github_json', side_effect=lambda *_: releases[0]),
                      patch.object(publisher.subprocess, 'check_output', side_effect=create),
                      patch.object(publisher.subprocess, 'run', side_effect=write)):
                    receipt = {'schema_version': 1, 'releases': [record]}
                    publisher.publish(receipt)
                    self.assertEqual(releases[0]['draft'], not expect_public)
                    self.assertEqual({a['name'] for a in releases[0]['assets']}, names)
                    self.assertEqual(calls, ['create'] + ['upload'] * 6 + ['publish'] * expect_public)
                    releases[0]['body'] = 'Owner edited notes'
                    calls.clear()
                    publisher.publish(receipt)
                    self.assertEqual(calls, [])
                    self.assertEqual(releases[0]['body'], 'Owner edited notes')
                    if repository == publisher.gate.DISTRIBUTION and channel == 'stable':
                        releases[0].update(draft=False, published_at='owner published')
                        publisher.publish(receipt)
                        self.assertEqual(calls, [])
                        self.assertEqual(releases[0]['body'], 'Owner edited notes')
                        releases[0]['assets'][0]['digest'] = 'sha256:' + '0' * 64
                        with self.assertRaisesRegex(ValueError, 'assets differ'):
                            publisher.publish(receipt)
                        self.assertEqual(calls, [])


if __name__ == '__main__':
    unittest.main()
