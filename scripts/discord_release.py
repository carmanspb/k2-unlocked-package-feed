"""Compare staged and live signed distribution offers; notify after Pages succeeds."""
import argparse
import base64
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

CHANNELS = ('stable', 'alpha', 'beta')
LIMIT = 2000
HASH = re.compile(r'[0-9a-f]{64}')
VERSION = re.compile(r'\d+\.\d+\.\d+(?:-(?:alpha|beta)\.[1-9]\d*)?')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def origin(channel):
    return 'https://k2unlocked.org' if channel == 'stable' else 'https://dev.k2unlocked.org'


def firmware_path(channel):
    return 'firmware/latest.json' if channel == 'stable' else f'firmware/{channel}/latest.json'


def feed_path(channel, path):
    return f'{"apk" if channel == "stable" else channel}/{path}'


def sha(data):
    return hashlib.sha256(data).hexdigest()


SUMMARY_LIMIT = 1200
HEADING = re.compile(r'(?m)^(#{1,6})\s+([^\n]+)$')
LIST_ITEM = re.compile(r'^\s*(?:[-*+]\s+|[0-9]+[.)]\s+)')


def units(text):
    return len(text.encode('utf-16-le')) // 2


def blocks(markdown):
    """Keep whole Markdown paragraphs and list items, not clipped lines."""
    pending, result = [], []
    for line in markdown.splitlines() + ['']:
        stripped = line.strip()
        boundary = (not stripped or HEADING.fullmatch(stripped) or stripped.startswith('>')
                    or stripped == '---' or stripped.startswith('**Full Changelog**'))
        if boundary or LIST_ITEM.match(line):
            if pending:
                item = ' '.join(pending)
                if not item.endswith('…'):
                    result.append(item)
                pending = []
        if not boundary:
            pending.append(stripped)
    return result


def whole_text(items, limit, *, count=None):
    selected = []
    for item in items:
        if count is not None and len(selected) >= count:
            break
        if item.endswith('…') or units(item) > limit:
            continue  # A single oversized paragraph is not a usable summary.
        candidate = '\n\n'.join([*selected, item])
        if units(candidate) > limit:
            break
        selected.append(item)
    return '\n\n'.join(selected)


def heading_body(markdown, headings, index):
    heading = headings[index]
    end = next((other.start() for other in headings[index + 1:]
                if len(other[1]) <= len(heading[1])), len(markdown))
    return markdown[heading.end():end]


def release_summary(markdown, limit=SUMMARY_LIMIT):
    """Use a release's own leading summary; fall back to whole reviewed items."""
    if not isinstance(markdown, str):
        return ''
    markdown = re.sub(r'<!--.*?-->', '', markdown, flags=re.S)
    headings = list(HEADING.finditer(markdown))
    for index, heading in enumerate(headings):
        if len(heading[1]) <= 2 and heading[2].strip().lower() in ('summary', 'highlights'):
            text = whole_text(blocks(heading_body(markdown, headings, index)), limit, count=6)
            if text:
                return text
    sections = [heading for heading in headings if len(heading[1]) == 2]
    intro = markdown[:sections[0].start()] if sections else markdown
    text = whole_text(blocks(intro), limit, count=4)
    if text:
        return text
    # Previous generated notes can start immediately with component headings.
    items = []
    for heading in sections:
        content = blocks(heading_body(markdown, headings, headings.index(heading)))
        if content:
            items.append(content[0])
    return whole_text(dict.fromkeys(items), limit, count=6)



def testing_summary(markdown, limit):
    """Preserve the edited opening and summary, not component commit notes."""
    if not isinstance(markdown, str):
        return ''
    markdown = re.sub(r'<!--.*?-->', '', markdown, flags=re.S).strip()
    # Discord doesn't render GitHub's warning alert marker.
    markdown = re.sub(r'(?m)^>\s*\[!WARNING\]\s*\n', '', markdown)
    headings = list(HEADING.finditer(markdown))
    section = next((i for i, h in enumerate(headings) if len(h[1]) == 2), None)
    intro = markdown if section is None else markdown[:headings[section].start()]
    # Generated notes without an edited opening must not be broadcast as raw
    # commit summaries. An edited heading or prose establishes that opening.
    if not intro.strip():
        return ''
    selected = intro
    if section is not None and headings[section][2].strip().lower() in ('summary', 'highlights'):
        selected += headings[section].group() + heading_body(markdown, headings, section)
    items, pending = [], []
    for line in selected.splitlines() + ['']:
        if not line.strip() or HEADING.fullmatch(line) or LIST_ITEM.match(line):
            if pending:
                items.append('\n'.join(pending))
                pending = []
        if line.strip():
            pending.append(line)
            if HEADING.fullmatch(line):
                items.append(line)
                pending = []
    retained = []
    for item in items:
        candidate = '\n\n'.join([*retained, item])
        if units(candidate) > limit:
            break
        retained.append(item)
    if retained and HEADING.fullmatch(retained[-1]):
        retained.pop()
    return '\n\n'.join(retained)


def local_reader(site):
    def read(path, limit):
        file = site / path
        if not file.exists():
            return None
        with file.open('rb') as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError('Oversized distribution file')
        return data
    return read


def live_reader(channel):
    def read(path, limit):
        url = f'{origin(channel)}/{path}?release_notice={time.time_ns()}'
        request = Request(url, headers={'Cache-Control': 'no-cache', 'User-Agent': 'K2-Unlocked-release-notice'})
        try:
            with build_opener(NoRedirect()).open(request, timeout=15) as response:
                data = response.read(limit + 1)
        except HTTPError as error:
            if error.code == 404:
                error.close()
                return None
            raise
        if len(data) > limit:
            raise ValueError('Oversized live distribution file')
        return data
    return read


def verify_signature(raw, signature, key):
    if not signature:
        raise ValueError('Missing signature')
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for name, data in [('metadata', raw), ('signature', signature), ('key', key)]:
            (root / name).write_bytes(data)
        subprocess.run(['openssl', 'dgst', '-sha256', '-verify', root / 'key',
                        '-signature', root / 'signature', root / 'metadata'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)


def firmware(read, channel, key):
    path = firmware_path(channel)
    raw = read(path, 256 << 10)
    if raw is None:
        if read(path + '.sig', 4096) is not None:
            raise ValueError('Firmware signature without metadata')
        return None
    verify_signature(raw, read(path + '.sig', 4096), key)
    meta = json.loads(raw)
    version = meta['version']
    suffix = '' if channel == 'stable' else '-' + channel + '.'
    if (not isinstance(version, str) or not VERSION.fullmatch(version)
            or (suffix and suffix not in version) or (not suffix and '-' in version)
            or not all(HASH.fullmatch(meta[field]) for field in ('firmware_sha256', 'installer_sha256'))):
        raise ValueError('Invalid firmware metadata')
    # Render once, after selecting the notification, so no complete items are lost.
    return dict(version=version, firmware_sha256=meta['firmware_sha256'],
                installer_sha256=meta['installer_sha256'], notes=meta.get('notes', ''))


def read_feed(read, route, *, include_notes=False):
    raw = read(route + '/manifest.json', 4 << 20)
    index = read(route + '/armv7/Packages.adb', 4 << 20)
    if raw is None:
        if index is not None:
            raise ValueError('Index without manifest')
        return None
    manifest = json.loads(raw)
    channel = 'stable' if route.startswith('apk/') else route.split('/', 1)[0]
    if (index is None or sha(index) != manifest['index_sha256'] or manifest.get('signed') is not True
            or manifest.get('candidate_channel', 'stable') != channel):
        raise ValueError('Manifest/index mismatch')
    packages = {}
    for name, entry in manifest['packages'].items():
        if not re.fullmatch(r'[A-Za-z0-9+_.-]{1,100}', name) or not HASH.fullmatch(entry['sha256']):
            raise ValueError('Invalid package identity')
        version = entry['version']
        if not isinstance(version, str) or not re.fullmatch(r'[A-Za-z0-9+_.-]{1,100}', version):
            raise ValueError('Invalid package version')
        packages[name] = dict(version=version, sha256=entry['sha256'])
    result = dict(route=route, index=manifest['index_sha256'], packages=packages)
    if include_notes:
        notes = read(route + '/armv7/release-notes.json', 4 << 20)
        if notes:
            body = json.loads(notes)
            if body.get('index_sha256') == result['index']:
                direct = {p['name']: whole_text(p['notes'].splitlines(), 350) for p in body.get('packages', [])
                          if p['name'] in packages and p.get('version') == packages[p['name']]['version']}
                grouped = {(r['repository'], r['tag']): whole_text(r['notes'].splitlines(), 350)
                           for r in body.get('releases', [])}
                result['notes'] = {name: direct.get(name) or grouped.get(
                    (entry.get('source_repository'), entry.get('source_release')), '')
                    for name, entry in manifest['packages'].items()}
    return result


def recency(apk_feed, entry):
    _, version, seq = apk_feed.parse_tag(entry['release_tag'])
    base, _, suffix = version.partition('-')
    match = re.fullmatch(r'(alpha|beta|pre|rc)\.?(\d*)', suffix)
    rank = ('alpha', 'beta', 'pre', 'rc').index(match[1]) if match else 4
    return (*map(int, base.split('.')), rank, int(match[2] or 0) if match else 0, seq)


def capture(site, registry, public, channels):
    import apk_feed
    publication = apk_feed.load_registry(registry, public)
    key = public.read_bytes()
    read = local_reader(site)
    snapshots = {}
    for channel in channels:
        entries = apk_feed.channel_entries(publication, channel)
        paths = apk_feed.publication_entries(publication, channel)
        ordered = sorted(paths, key=lambda path: recency(apk_feed, paths[path]), reverse=True)
        current = entries[max(entries, key=int)] if entries else None
        route = feed_path(channel, apk_feed.repository_path(channel, current)) if current else None
        candidate = read_feed(read, route, include_notes=True) if route else None
        if route and candidate is None:
            raise ValueError('Current staged feed missing')
        snapshots[channel] = dict(firmware=firmware(read, channel, key), feed=candidate,
                                  prior_routes=[feed_path(channel, path) for path in ordered])
    return dict(key=base64.b64encode(key).decode('ascii'), channels=snapshots)


def package_changes(previous, candidate):
    if not candidate:
        return []
    old = previous['packages'] if previous else {}
    new = candidate['packages']
    return [(name, old.get(name), new.get(name)) for name in sorted(old.keys() | new.keys())
            if old.get(name) != new.get(name)]


def firmware_identity(meta):
    return tuple(meta[field] for field in ('version', 'firmware_sha256', 'installer_sha256')) if meta else None


def package_details(changes, feed, limit):
    lines = []
    for name, old, new in changes:
        version = new['version'] if new else 'removed'
        transition = f'{old["version"]} → {version}' if old else version
        if new and old and old['version'] == version:
            transition = version + ' (rebuilt)'
        lines.append(f'- {name}: {transition}')
    listing = whole_text(lines, limit)
    available = limit - units(listing) - 2
    unique = dict.fromkeys(feed.get('notes', {}).get(name, '') for name, _, _ in changes)
    notes = whole_text((item for note in unique for item in note.splitlines()), available) if available > 0 else ''
    return '\n\n'.join(item for item in (listing, notes) if item)


def describe(channel, prior, candidate):
    full = candidate['firmware']
    changed_firmware = full and firmware_identity(full) != firmware_identity(prior['firmware'])
    feed = candidate['feed']
    changes = package_changes(prior['feed'], feed)
    if not changed_firmware and not changes:
        return None
    title = f'**K2 Unlocked {channel.title()}'
    if changed_firmware:
        title += f' {full["version"]} is available**'
        footer = f'[Full release notes](https://github.com/carmanspb/k2-unlocked/releases/tag/v{full["version"]})'
        available = LIMIT - units(title + footer) - 4
        if channel == 'stable':
            summary = release_summary(full.get('notes', ''), min(SUMMARY_LIMIT, available))
        else:
            summary = testing_summary(full.get('notes', ''), available)
            if not summary:
                print(f'::warning::No edited {channel} release opening; notification skipped.')
                return None
    else:
        title += ' package updates are available**'
        footer = f'[Package release notes]({origin(channel)}/{feed["route"]}/armv7/release-notes.json)'
        summary = package_details(changes, feed, LIMIT - units(title + footer) - 4)
    return dict(channel=channel, content='\n\n'.join(item for item in (title, summary, footer) if item))


def plan(snapshot):
    notices = []
    key = base64.b64decode(snapshot['key'], validate=True) if snapshot.get('channels') else b''
    for channel, candidate in snapshot.get('channels', {}).items():
        if channel not in CHANNELS:
            raise ValueError('Invalid notification channel')
        try:
            read = live_reader(channel)
            previous = firmware(read, channel, key)
            prior_feed = None
            for route in candidate['prior_routes']:
                prior_feed = read_feed(read, route)
                if prior_feed:
                    break
            notice = describe(channel, dict(firmware=previous, feed=prior_feed), candidate)
            if notice:
                notices.append(notice)
        except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
            print(f'::warning::Cannot verify previous {channel} Pages distribution; notification skipped.')
    return notices


def webhook_url(secret):
    url = urlsplit(secret)
    if (url.scheme != 'https' or url.netloc not in ('discord.com', 'discordapp.com') or url.query
            or url.fragment or not re.fullmatch(r'/api/webhooks/[0-9]+/[A-Za-z0-9_-]+', url.path)):
        raise ValueError('Invalid Discord webhook')
    return secret + '?wait=true'


def post(notices, channels, secret):
    if not secret:
        print('Discord release notification skipped: DISCORD_RELEASE_WEBHOOK is not configured.')
        return
    if not notices:
        print('No changed release channels; no Discord notification needed.')
        return
    try:
        url = webhook_url(secret)
    except ValueError:
        print('::warning::Discord release webhook is invalid; notification skipped.')
        return
    seen = set()
    for notice in notices:
        channel, content = notice['channel'], notice['content']
        if channel not in channels or channel in seen or not content or units(content) > LIMIT:
            print('::warning::Invalid or duplicate Discord release notice; skipped.')
            continue
        seen.add(channel)
        body = json.dumps(dict(content=content, allowed_mentions={'parse': []})).encode()
        request = Request(url, data=body, headers={'Content-Type': 'application/json',
                                                  'User-Agent': 'K2-Unlocked-release-notice'}, method='POST')
        try:
            with build_opener(NoRedirect()).open(request, timeout=15) as response:
                receipt = json.loads(response.read(65536))
                if response.status != 200 or not re.fullmatch(r'[0-9]+', str(receipt.get('id', ''))):
                    raise ValueError('Missing Discord confirmation')
            print(f'Discord {channel} release notification sent.')
        except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
            print(f'::warning::Discord {channel} release notification not confirmed; not retried.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    collect = commands.add_parser('capture')
    for name in ('site', 'registry', 'public', 'output'):
        collect.add_argument('--' + name, type=Path, required=True)
    collect.add_argument('--channel', choices=CHANNELS, action='append', required=True)
    compare = commands.add_parser('plan')
    compare.add_argument('--snapshot', type=Path, required=True)
    compare.add_argument('--output', type=Path, required=True)
    send = commands.add_parser('post')
    send.add_argument('--plan', type=Path, required=True)
    send.add_argument('--channel', choices=CHANNELS, action='append', required=True)
    args = parser.parse_args()
    if args.action == 'post':
        try:
            post(json.loads(args.plan.read_text()), args.channel, os.environ.get('DISCORD_RELEASE_WEBHOOK', ''))
        except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
            print('::warning::Discord release notification plan unavailable; skipped.')
        return
    try:
        result = (capture(args.site, args.registry, args.public, args.channel)
                  if args.action == 'capture' else plan(json.loads(args.snapshot.read_text())))
    except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        print('::warning::Release notification comparison unavailable; skipped.')
        result = {} if args.action == 'capture' else []
    args.output.write_text(json.dumps(result))


if __name__ == '__main__':
    main()
