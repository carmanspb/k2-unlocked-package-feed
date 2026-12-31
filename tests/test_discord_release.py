"""Exercise signed staged/live snapshots and simulated Discord receipts."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import discord_release as notice


def sha(data):
    return hashlib.sha256(data).hexdigest()


class DiscordRelease(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.site = self.root / 'site'
        self.site.mkdir()
        self.private = self.root / 'private.pem'
        self.public = self.root / 'public.pem'
        subprocess.run(['openssl', 'genrsa', '-out', self.private, '2048'], check=True, capture_output=True)
        subprocess.run(['openssl', 'pkey', '-in', self.private, '-pubout', '-out', self.public], check=True)
        self.live = {'alpha': {}, 'beta': {}, 'stable': {}}

    def put(self, relative, content, live=None):
        if live is not None:
            self.live[live][relative] = content
        else:
            file = self.site / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(content)

    def firmware(self, channel, version, *, live=False, notes='Edited public release body'):
        raw = json.dumps({'version': version, 'firmware_sha256': sha(version.encode()),
                          'installer_sha256': sha((version + 'ram').encode()), 'notes': notes}).encode()
        sig = subprocess.check_output(['openssl', 'dgst', '-sha256', '-sign', self.private], input=raw)
        path = notice.firmware_path(channel)
        self.put(path, raw, channel if live else None)
        self.put(path + '.sig', sig, channel if live else None)

    def feed(self, channel, path, version, *, live=False, note='Reviewed component changes'):
        index = ('index-' + version).encode()
        route = notice.feed_path(channel, path)
        manifest = {'signed': True, 'candidate_channel': channel, 'index_sha256': sha(index),
                    'packages': {'k2-system': {'version': version, 'sha256': sha(version.encode()),
                                              'source_repository': 'carmanspb/services', 'source_release': 'v1'}}}
        self.put(route + '/manifest.json', json.dumps(manifest).encode(), channel if live else None)
        self.put(route + '/armv7/Packages.adb', index, channel if live else None)
        if not live:
            notes = {'index_sha256': sha(index), 'packages': [{'name': 'k2-system', 'version': version, 'notes': note}]}
            self.put(route + '/armv7/release-notes.json', json.dumps(notes).encode())

    def capture(self, channels):
        registry = {'alpha': {'2': 'v2.0.1-alpha.1'}, 'beta': {'2': 'v2.0.1-beta.1'}, 'stable': {'2': 'v2'}}
        def entries(_, channel):
            return {major: {'path': path, 'release_tag': f'platform-{path.removeprefix("v")}-feed-2'}
                    for major, path in registry[channel].items()}
        def paths(_, channel):
            current = entries(None, channel)
            result = {v['path']: v for v in current.values()}
            if channel != 'stable':
                path = f'v2.0.0-{channel}.1'
                result[path] = {'path': path, 'release_tag': f'platform-{path[1:]}-feed-1'}
            return result
        def parse(tag):
            version, seq = tag.removeprefix('platform-').split('-feed-')
            if version == '2':
                version = '2.0.0'
            return version.split('.')[0], version, int(seq)
        module = SimpleNamespace(load_registry=lambda *_: registry, channel_entries=entries,
                                 publication_entries=paths, repository_path=lambda _, entry: entry['path'],
                                 parse_tag=parse)
        with patch.dict(sys.modules, {'apk_feed': module}):
            return notice.capture(self.site, self.root / 'registry.json', self.public, channels)

    def plan(self, snapshot):
        with patch.object(notice, 'live_reader', side_effect=lambda channel:
                          lambda path, _: self.live[channel].get(path)):
            return notice.plan(snapshot)

    def test_combined_firmware_and_packages_only_changed_channel(self):
        for channel in ('alpha', 'beta'):
            self.firmware(channel, f'5.8.0-{channel}.1')
            self.feed(channel, f'v2.0.1-{channel}.1', '2.0.0-r0')
        self.firmware('alpha', '5.7.0-alpha.1', live=True)
        self.feed('alpha', 'v2.0.0-alpha.1', '1.0.0-r0', live=True)
        self.firmware('beta', '5.8.0-beta.1', live=True, notes='Only edited notes changed')
        self.feed('beta', 'v2.0.1-beta.1', '2.0.0-r0', live=True)
        plans = self.plan(self.capture(('alpha', 'beta')))
        self.assertEqual([p['channel'] for p in plans], ['alpha'])
        content = plans[0]['content']
        self.assertIn('5.8.0-alpha.1', content)
        self.assertIn('Edited public release body', content)
        self.assertNotIn('k2-system: 1.0.0-r0 → 2.0.0-r0', content)
        self.assertIn('github.com/carmanspb/k2-unlocked/releases/tag/v5.8.0-alpha.1', content)
        self.assertNotIn('release-notes.json', content)

    def test_summary_section_before_component_breakdown(self):
        body = ('# Better printing\n\n> [!WARNING]\n> **Development pre-release.**\n\nAn edited introduction.\n\n## Summary\n\n'
                '- Improved first-layer preparation.\n'
                '- More reliable filament handling.\n\n'
                '## Platform and hardware compatibility\n\n- Detailed panel information.')
        self.firmware('beta', '5.9.0-beta.1', notes=body)
        self.feed('beta', 'v2.0.1-beta.1', '3.1.0-r0')
        content = self.plan(self.capture(('beta',)))[0]['content']
        self.assertIn('# Better printing', content)
        self.assertIn('> **Development pre-release.**', content)
        self.assertIn('An edited introduction.', content)
        self.assertIn('## Summary', content)
        self.assertNotIn('[!WARNING]', content)
        self.assertIn('Improved first-layer preparation.', content)
        self.assertIn('More reliable filament handling.', content)
        self.assertNotIn('Detailed panel information', content)
        self.assertNotIn('Package changes', content)
        self.assertNotIn('release-notes.json', content)
        self.assertIn('v5.9.0-beta.1', content)

    def test_all_six_summary_items_survive_capture_and_plan(self):
        items = [f'- Complete improvement {i}.' for i in range(1, 7)]
        body = '# Edited release\n\nA user-written introduction.\n\n## Summary\n\n' + '\n'.join(items) + '\n\n## Details\n\n- Detailed notes.'
        self.firmware('beta', '5.9.0-beta.1', notes=body)
        self.feed('beta', 'v2.0.1-beta.1', '3.1.0-r0')
        snapshot = self.capture(('beta',))
        self.assertEqual(snapshot['channels']['beta']['firmware']['notes'], body)
        content = self.plan(snapshot)[0]['content']
        for item in items:
            self.assertIn(item, content)
        self.assertNotIn('Detailed notes', content)

    def test_legacy_intro_uses_complete_paragraph_not_breakdown(self):
        body = ('# Printing, filament handling and hardware compatibility\n\n'
                '> [!WARNING]\n> **This is a development pre-release, not a public stable release.**\n\n'
                'This release focuses on making everyday printing more reliable, improving filament handling '
                'and expanding hardware compatibility based on feedback from the first public releases.\n\n'
                '## Platform and hardware compatibility\n\n- ' + 'Detailed panel notes ' * 200)
        summary = notice.release_summary(body)
        self.assertTrue(summary.endswith('first public releases.'))
        self.assertNotIn('Detailed panel', summary)
        self.assertNotIn('[!WARNING]', summary)

    def test_generated_notes_and_long_bullets_have_complete_boundaries(self):
        body = ('## K2 Unlocked\n\n### Improvements\n\n- Distribution change.\n\n'
                '## Platform — v2.0.8\n\n### Bug Fixes\n\n- Better hardware support.\n\n'
                '## Klipper — v3.1.0\n\n### New Features\n\n- Reliable filament swaps.\n')
        self.assertEqual(notice.release_summary(body),
                         '- Distribution change.\n\n- Better hardware support.\n\n- Reliable filament swaps.')
        long = ('## Summary\n\n- ' + '😀' * 1000 + '\n- Complete short item.\n'
                '- ' + 'a' * 150 + '\n- Truncated legacy item…')
        self.assertEqual(notice.release_summary(long, 70), '- Complete short item.')
        self.assertEqual(notice.whole_text(['One sentence.', 'a' * 100], 20), 'One sentence.')

    def test_testing_notes_do_not_fallback_to_generated_components(self):
        generated = '## Summary\n\n- fix: Raw commit bullet\n\n## Platform\n- More commits'
        self.assertEqual(notice.testing_summary(generated, 1200), '')
        self.firmware('beta', '5.9.0-beta.1', notes=generated)
        self.feed('beta', 'v2.0.1-beta.1', '3.1.0-r0')
        self.assertEqual(self.plan(self.capture(('beta',))), [])

    def test_testing_notice_reserves_link_and_whole_utf16_bullets(self):
        body = ('# Release title\n\n> **Development pre-release.**\n\nIntro.\n\n'
                '## Summary\n\n- First complete bullet.\n- ' + '😀' * 1200
                + '\n- Unreachable later bullet.\n\n## Platform\n- Hidden detail')
        self.firmware('beta', '5.9.0-beta.1', notes=body)
        self.feed('beta', 'v2.0.1-beta.1', '3.1.0-r0')
        content = self.plan(self.capture(('beta',)))[0]['content']
        self.assertLessEqual(notice.units(content), notice.LIMIT)
        self.assertIn('First complete bullet.', content)
        self.assertNotIn('😀', content)
        self.assertNotIn('Hidden detail', content)
        self.assertIn('https://github.com/carmanspb/k2-unlocked/releases/tag/v5.9.0-beta.1', content)

    def test_package_only_and_unchanged_archive_removal(self):
        self.firmware('stable', '5.6.0')
        self.firmware('stable', '5.6.0', live=True)
        self.feed('stable', 'v2', '2.1.0-r0')
        self.feed('stable', 'v2', '2.0.0-r0', live=True)
        snapshot = self.capture(('stable',))
        content = self.plan(snapshot)[0]['content']
        self.assertIn('Stable package updates', content)
        self.assertIn('Reviewed component changes', content)
        self.assertIn('k2unlocked.org/apk/v2/armv7/release-notes.json', content)
        self.feed('stable', 'v2', '2.1.0-r0', live=True)
        self.assertEqual(self.plan(snapshot), [])

    def test_automatic_channel_scope_ignores_other_first_publication(self):
        for channel in ('alpha', 'beta'):
            self.firmware(channel, f'5.9.0-{channel}.1')
            self.feed(channel, f'v2.0.1-{channel}.1', '2.0.0-r0')
        self.assertEqual([item['channel'] for item in self.plan(self.capture(('beta',)))], ['beta'])
        self.assertEqual([item['channel'] for item in self.plan(self.capture(('alpha', 'beta')))],
                         ['alpha', 'beta'])

    def test_unchanged_testing_channel_and_pruned_archive_never_notify(self):
        self.firmware('alpha', '5.8.0-alpha.1')
        self.firmware('alpha', '5.8.0-alpha.1', live=True)
        self.feed('alpha', 'v2.0.1-alpha.1', '2.0.0-r0')
        self.feed('alpha', 'v2.0.1-alpha.1', '2.0.0-r0', live=True)
        self.feed('alpha', 'v2.0.0-alpha.1', '1.0.0-r0', live=True)
        snapshot = self.capture(('alpha',))
        snapshot['channels']['alpha']['prior_routes'] = ['alpha/v2.0.1-alpha.1']
        self.assertEqual(self.plan(snapshot), [])

    def test_bad_prior_signature_or_index_does_not_emit_notice(self):
        self.firmware('beta', '5.8.0-beta.1')
        self.feed('beta', 'v2.0.1-beta.1', '2.0.0-r0')
        self.firmware('beta', '5.7.0-beta.1', live=True)
        self.feed('beta', 'v2.0.0-beta.1', '1.0.0-r0', live=True)
        snapshot = self.capture(('beta',))
        self.live['beta']['firmware/beta/latest.json.sig'] = b'invalid'
        self.assertEqual(self.plan(snapshot), [])
        self.firmware('beta', '5.7.0-beta.1', live=True)
        self.live['beta']['beta/v2.0.0-beta.1/armv7/Packages.adb'] = b'invalid'
        self.assertEqual(self.plan(snapshot), [])

    def test_discord_limit_mentions_and_no_duplicate_retry(self):
        full = dict(version='5.8.0-alpha.1', firmware_sha256='a'*64, installer_sha256='b'*64,
                    notes='# Edited release\n\nA complete intro.\n\n## Summary\n- ' + '😀 @everyone ' * 1000)
        candidate = {'firmware': full, 'feed': None}
        item = notice.describe('alpha', {'firmware': None, 'feed': None}, candidate)
        self.assertLessEqual(len(item['content'].encode('utf-16-le')) // 2, 2000)
        self.assertIn('Full release notes', item['content'])
        secret = 'https://discord.com/api/webhooks/123/example_token'
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = b'{"id":"123"}'
        with patch.object(notice, 'build_opener', return_value=opener):
            notice.post([item, item, {**item, 'channel': 'stable'}], ('alpha', 'beta'), secret)
        opener.open.assert_called_once()
        request = opener.open.call_args.args[0]
        self.assertTrue(request.full_url.endswith('?wait=true'))
        self.assertEqual(json.loads(request.data)['allowed_mentions'], {'parse': []})
        opener.reset_mock()
        opener.open.side_effect = TimeoutError('ambiguous response')
        with patch.object(notice, 'build_opener', return_value=opener):
            notice.post([item, item], ('alpha',), secret)
        opener.open.assert_called_once()
        opener.reset_mock()
        with patch.object(notice, 'build_opener', return_value=opener):
            notice.post([item], ('alpha',), '')
            notice.post([item], ('alpha',), 'https://invalid.example/path')
        opener.open.assert_not_called()

    def test_workflow_only_uses_secret_after_success(self):
        workflow = (Path(__file__).resolve().parents[1] / '.github/workflows/development-pages.yml').read_text()
        before, post = workflow.split('      - name: Notify Discord about deployed testing releases', 1)
        self.assertNotIn('DISCORD_RELEASE_WEBHOOK', before)
        self.assertIn("steps.deploy.outcome == 'success'", post)
        self.assertIn('--channel alpha --channel beta', post)
        self.assertIn('continue-on-error: true', post)
        self.assertIn('scripts/discord_release.py plan', before)
        self.assertIn('default: all', before)
        self.assertLess(before.index('Require manually published firmware'), before.index('Stage both approved testing channels'))
        self.assertIn('--check-publication development/config/release-candidate.json', before)
        self.assertIn('--expected-tag', before)
        self.assertIn('NOTIFICATION_CHANNEL: ${{ inputs.notification-channel }}', before)
        self.assertIn('alpha|beta) channels=(--channel "$NOTIFICATION_CHANNEL")', before)
        self.assertIn('all|"") channels=(--channel alpha --channel beta)', before)
        # Scope only notices, not the approved distribution deployment.
        self.assertIn('firmware_pages.py --site site --channel alpha --channel beta', before)
        self.assertLess(before.index('scripts/discord_release.py plan'), before.index('uses: actions/deploy-pages@'))
