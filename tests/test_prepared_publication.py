"""Exercise prepared-byte publication with local artifacts and simulated GitHub APIs."""

from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import assembly_gate as gate
import candidate_sources as candidates
import publish_prepared_components as publisher

CAMERA = 'k2-unlocked-camera'
SERVICES = 'k2-unlocked-platform-services'
SERVICE_NAMES = ['k2-system', 'k2-network']


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, sort_keys=True) + '\n').encode()


class PreparedPublicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.artifacts, self.runs, self.tags, self.releases, self.commands = {}, {}, {}, {}, []
        self.config = {CAMERA: {'repository': 'carmanspb/' + CAMERA, 'package': CAMERA, 'architecture': 'armv7'},
                       SERVICES: {'repository': 'carmanspb/' + SERVICES, 'services': SERVICE_NAMES}}
        self.channel = 'alpha'

    def version(self):
        return '1.2.3' + ('' if self.channel == 'stable' else '-' + self.channel + '.1')

    def source(self, project, number, files, *, branch=None, commit=None):
        branch = branch or ('main' if self.channel == 'stable' else 'develop')
        source = commit or str(number) * 40
        workflow = source if branch == 'develop' or project == 'k2-unlocked-package-feed' else '9' * 40
        repository = 'carmanspb/' + project
        run_id, artifact_id = number + 100, number + 200
        path = self.root / f'{artifact_id}.zip'
        with zipfile.ZipFile(path, 'w') as archive:
            for name, content in files.items():
                archive.writestr(name, content)
        name = ('service-release-assets' if project == SERVICES else 'component-candidate')
        name = 'candidate-apk-feed' if project == 'k2-unlocked-package-feed' else name
        name = 'firmware-candidate' if project == 'k2-unlocked' else name
        prepare = gate.ASSEMBLE if project == 'k2-unlocked' else gate.PREPARE
        self.runs[run_id] = {'status': 'completed', 'conclusion': 'success', 'event': 'workflow_dispatch',
                             'head_repository': {'full_name': repository}, 'head_sha': workflow,
                             'head_branch': branch, 'path': prepare}
        self.artifacts[artifact_id] = {'name': name, 'id': artifact_id, 'expired': False,
            'workflow_run': {'id': run_id, 'head_sha': workflow}, 'digest': 'sha256:' + candidates.digest(path)}
        return {'repository': repository, 'source_commit': source, 'workflow_commit': workflow,
                'branch': branch, 'workflow': prepare, 'run_id': run_id,
                'artifact_id': artifact_id, 'sha256': candidates.digest(path)}

    def metadata(self, project, source, packages=None):
        value = {'schema_version': 1, 'repository': 'carmanspb/' + project,
                 'commit': source, 'release_tag': 'v' + self.version(), 'requires': []}
        if packages:
            value['service_versions'] = {name: entry['version'] for name, entry in packages.items()}
        return value

    def component(self, required=True):
        prefix = self.config[CAMERA].get('tag_prefix', 'v')
        payload = b'exact camera payload'
        entry = {'version': self.version(), 'release_tag': prefix + self.version(), 'source_commit': '1' * 40,
                 'architecture': 'armv7', 'asset': CAMERA + '.tar.gz', 'sha256': digest(payload)}
        manifest = {'schema_version': 1, 'repository': 'carmanspb/' + CAMERA, 'source_commit': '1' * 40,
                    'release_tag': entry['release_tag'], 'release_required': required, 'packages': {CAMERA: entry}}
        metadata = dict(self.metadata(CAMERA, '1' * 40), release_tag=entry['release_tag'])
        files = {entry['asset']: payload, 'component-manifest.json': encoded(manifest),
                 'release-metadata.json': encoded(metadata),
                 'release-notes.md': b'## Improvements\nPrepared camera notes.\n'}
        source = self.source(CAMERA, 1, files)
        return source, {CAMERA: dict(entry, candidate_source=source)}

    def services(self, required=True):
        version = self.version()
        payloads = {'k2-system': b'new system', 'k2-network': b'original network'}
        entries, plan = {}, []
        for name in SERVICE_NAMES:
            changed = name == 'k2-system'
            selected_version = version if changed else '0.4.0'
            source = '2' * 40 if changed else '0' * 40
            asset = name + '-linux-armv7.tar.gz'
            entries[name] = {'version': selected_version, 'release_tag': 'v' + version if changed else 'v0.4.0',
                             'source_commit': source, 'asset': asset, 'sha256': digest(payloads[name])}
            plan.append({'service': name, 'version': selected_version, 'source_commit': '2' * 40,
                         'changed': changed, 'tag': f'v{selected_version}-{name}'})
        manifest = {'schema_version': 1, 'release_tag': 'v' + version, 'source_commit': '2' * 40, 'services': entries}
        aggregate = 'k2-platform-services-linux-armv7.tar.gz'
        build = {'repository': 'carmanspb/' + SERVICES, 'source_commit': '2' * 40,
                 'workflow_commit': '9' * 40 if self.channel == 'stable' else '2' * 40,
                 'run_id': 102, 'branch': 'main' if self.channel == 'stable' else 'develop',
                 'workflow': gate.PREPARE, 'release_required': required}
        files = {entries[name]['asset']: value for name, value in payloads.items()}
        files.update({aggregate: b'complete aggregate', aggregate + '.sha256':
                      (digest(b'complete aggregate') + '  ' + aggregate + '\n').encode(),
                      'services-manifest.json': encoded(manifest), 'service-version-plan.json': encoded(plan),
                      'candidate-build.json': encoded(build), 'release-notes.md': b'Prepared Services notes.\n',
                      'release-metadata.json': encoded(self.metadata(SERVICES, '2' * 40, entries))})
        source = self.source(SERVICES, 2, files)
        return source, {name: dict(entry, candidate_source=source) for name, entry in entries.items()}

    def fixture(self, required=True):
        camera, packages = self.component(required)
        services, service_packages = self.services(required)
        packages.update(service_packages)
        manifest = {'schema_version': 1, 'signed': True, 'candidate_channel': self.channel,
                    'platform_rootfs_sha256': 'b' * 64,
                    'candidate_sources': {'packages': packages, 'platform': {
                        'version': '1.0.0', 'sha256': 'b' * 64, 'source_commit': 'a' * 40}}}
        signed = {'armv7/Packages.adb': b'signed index', 'keys/k2-unlocked.rsa.pub': b'public key'}
        manifest.update(architecture='armv7', index_sha256=digest(signed['armv7/Packages.adb']),
                        signing_key_sha256=digest(signed['keys/k2-unlocked.rsa.pub']), packages={})
        for name in packages:
            data = ('signed ' + name).encode()
            manifest['packages'][name] = {'asset': name + '.apk', 'sha256': digest(data), 'version': packages[name]['version'] + '-r0'}
            signed['armv7/' + name + '.apk'] = data
        signed['manifest.json'] = encoded(manifest)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
            for name, data in signed.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        bundle = buffer.getvalue()
        feed = self.source('k2-unlocked-package-feed', 3, {'apk-feed.tar.gz': bundle}, branch='main')
        self.selection = {'schema_version': 1, 'channel': self.channel, 'components': {CAMERA: camera, SERVICES: services},
                          'feed': {'source': feed, 'bundle_sha256': digest(bundle)}, 'platform': {'version': '1.0.0'}}
        record = {'repository': gate.FEED, 'branch': 'main', 'revision': feed['source_commit'],
                  'filename': 'apk-feed.tar.gz', 'sha256': digest(bundle)}
        self.assembly = {'schema': 2, 'artifacts': {'apk-feed': record,
                         'platform': {'sha256': 'b' * 64, 'revision': 'a' * 40}}}
        self.selection.update(full_firmware=True, orchestration={'request_id': 123, 'workflow_commit': 'e' * 40})
        identity = {'schema_version': 1, 'repository': gate.DISTRIBUTION, 'channel': self.channel,
                    'source_commit': '4' * 40, 'workflow_commit': '4' * 40,
                    'candidate_sha256': digest(encoded(self.selection)), 'request_id': 123,
                    'version': self.version(), 'tag': 'v' + self.version()}
        self.source('k2-unlocked', 4, {'candidate-selection.json': encoded(self.selection),
                    'assembly-inputs.json': encoded(self.assembly),
                    'release-identity.json': encoded(identity)}, branch='develop')

    def api(self, repository, endpoint, **kwargs):
        if endpoint.startswith('actions/runs/'):
            run = int(endpoint.split('/')[2])
            if endpoint.endswith('/artifacts?name=firmware-candidate'):
                return {'artifacts': [self.artifacts[run + 100]]}
            return deepcopy(self.runs[run])
        if endpoint.startswith('actions/artifacts/'):
            return deepcopy(self.artifacts[int(endpoint.split('/')[2])])
        if endpoint == 'branches/develop':
            return {'commit': {'sha': '4' * 40}}
        if endpoint == 'branches/main':
            return {'commit': {'sha': '8' * 40}}
        if endpoint.startswith('compare/'):
            return {'status': 'ahead', 'files': [{'filename': 'docs/release.md'}]}
        if endpoint.startswith('releases/'):
            release_id = int(endpoint.split('/')[1])
            return deepcopy(next(row for (repo, _), row in self.releases.items()
                                 if repo == repository and row['id'] == release_id))
        if endpoint.startswith('git/matching-refs/tags/'):
            tag = endpoint.removeprefix('git/matching-refs/tags/')
            source = self.tags.get((repository, tag))
            return [{'ref': 'refs/tags/' + tag, 'object': {'type': 'commit', 'sha': source}}] if source else []
        raise AssertionError(endpoint)

    def download(self, source, project, destination, **policy):
        candidates.validate_source(source, project, **policy)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.root / f"{source['artifact_id']}.zip", destination)
        if candidates.digest(destination) != source['sha256']:
            raise ValueError('Transport digest mismatch')
        return destination

    def canonical(self, repository, workflow):
        return ('5' if repository == gate.DISTRIBUTION else '2' if repository.endswith(SERVICES) else '1') * 40

    def verify(self):
        with (patch.object(publisher, 'projects', return_value=self.config),
              patch.object(candidates, 'github_json', side_effect=self.api),
              patch.object(candidates, 'stable_source', side_effect=self.canonical),
              patch.object(candidates, 'download_candidate', side_effect=self.download)):
            return publisher.verify('104', list(self.config), self.root / 'verified')

    def create(self, command, **kwargs):
        self.commands.append(command)
        repository = command[4].removeprefix('repos/').removesuffix('/releases')
        release = json.loads(kwargs['input'])
        release.update(id=len(self.releases) + 1, assets=[])
        self.releases[repository, release['tag_name']] = release
        return json.dumps(release)

    def mutate(self, command, **kwargs):
        self.commands.append(command)
        endpoint = command[4]
        if endpoint.endswith('/git/refs'):
            repository = endpoint.removeprefix('repos/').removesuffix('/git/refs')
            tag = command[6].removeprefix('ref=refs/tags/')
            self.tags[repository, tag] = command[8].removeprefix('sha=')
        elif endpoint.startswith('https://uploads.github.com/'):
            url = urlsplit(endpoint)
            repository, release_id = url.path.removeprefix('/repos/').split('/releases/')
            release_id = int(release_id.removesuffix('/assets'))
            record = next(row for (repo, _), row in self.releases.items()
                          if repo == repository and row['id'] == release_id)
            path = Path(command[-1])
            self.assertEqual(parse_qs(url.query)['name'], [path.name])
            record['assets'].append({'name': path.name, 'digest': 'sha256:' + candidates.digest(path)})
        elif command[3] == 'DELETE':
            repository, asset_id = endpoint.removeprefix('repos/').split('/releases/assets/')
            for (repo, _), record in self.releases.items():
                if repo == repository:
                    record['assets'] = [asset for asset in record['assets'] if asset.get('id') != int(asset_id)]
        elif command[3] == 'PATCH':
            repository, release_id = endpoint.removeprefix('repos/').split('/releases/')
            record = next(row for (repo, _), row in self.releases.items()
                          if repo == repository and row['id'] == int(release_id))
            record.update(json.loads(kwargs['input']))
        else:
            raise AssertionError(command)

    def publish(self, receipt):
        # A new draft is not visible in the list until the next invocation.
        listed = deepcopy(self.releases)
        with (patch.object(candidates, 'github_json', side_effect=self.api),
              patch.object(publisher, 'existing_release', side_effect=lambda repo, tag: listed.get((repo, tag))),
              patch.object(publisher.subprocess, 'check_output', side_effect=self.create),
              patch.object(publisher.subprocess, 'run', side_effect=self.mutate)):
            publisher.publish(receipt)

    def test_alpha_and_beta_publish_exact_prepared_bytes_as_drafts(self):
        for channel in ('alpha', 'beta'):
            with self.subTest(channel=channel):
                self.channel = channel
                self.fixture()
                receipt = self.verify()
                self.publish(receipt)
                self.assertTrue(all(row['draft'] and row['prerelease'] for row in self.releases.values()))
                for record in receipt['releases']:
                    self.assertEqual(self.releases[record['repository'], record['tag']]['target_commitish'],
                                     record['source']['source_commit'])
                service = next(row for row in receipt['releases'] if row['repository'].endswith(SERVICES))
                payload = Path(service['assets']) / 'k2-network-linux-armv7.tar.gz'
                self.assertEqual(payload.read_bytes(), b'original network')
                self.assertNotIn(('carmanspb/' + SERVICES, 'v0.4.0-k2-network'), self.tags)
                self.assertNotIn(('carmanspb/' + SERVICES, 'v' + self.version() + '-k2-system'), self.tags)
                shutil.rmtree(self.root / 'verified')

    def root_record(self, channel, complete=True):
        self.channel = channel
        tag = 'v' + self.version()
        folder = self.root / channel
        folder.mkdir()
        firmware = f'k2-unlocked-{tag}.zip'
        names = {firmware, firmware + '.sha256', 'updater.cpio.gz',
                 'assembly-inputs.json', 'release-identity.json', 'apk-feed-manifest.json', 'release-notes.md'}
        if not complete:
            names.remove('updater.cpio.gz')
        for name in names:
            (folder / name).write_bytes(name.encode())
        return {'repository': gate.DISTRIBUTION, 'tag': tag, 'channel': channel,
                'release_required': True, 'tags': {tag: '5' * 40}, 'assets': str(folder),
                'checksums': {path.name: candidates.digest(path) for path in folder.iterdir()}}

    def test_all_approved_full_root_releases_remain_drafts_and_retry_safe(self):
        for channel in ('stable', 'alpha', 'beta'):
            with self.subTest(channel=channel):
                record = self.root_record(channel)
                receipt = {'schema_version': 1, 'releases': [record]}
                self.publish(receipt)
                release = self.releases[record['repository'], record['tag']]
                self.assertTrue(release['draft'])
                self.assertEqual(release['prerelease'], channel != 'stable')
                self.assertEqual({asset['name'] for asset in release['assets']},
                                 set(record['checksums']) - {'release-notes.md'})
                before = len(self.commands)
                release['body'] = 'Owner edited release notes'
                self.publish(receipt)
                self.assertEqual(len(self.commands), before)
                self.assertTrue(release['draft'])
                # A subsequent owner publication must not be reverted or edited.
                release['draft'] = False
                self.publish(receipt)
                self.assertEqual(len(self.commands), before)
                self.assertFalse(release['draft'])
                self.assertEqual(release['body'], 'Owner edited release notes')

    def test_incomplete_testing_root_or_public_testing_component_rejected(self):
        for channel in ('stable', 'alpha', 'beta'):
            record = self.root_record(channel, complete=False)
            with self.assertRaisesRegex(ValueError, 'complete approved firmware'):
                self.publish({'schema_version': 1, 'releases': [record]})
        self.assertFalse(self.commands)
        self.channel = 'alpha'
        self.fixture()
        receipt = self.verify()
        self.publish(receipt)
        component = receipt['releases'][0]
        release = self.releases[component['repository'], component['tag']]
        release['draft'] = False
        with self.assertRaisesRegex(ValueError, 'approved prepared candidate'):
            self.publish(receipt)

    def test_prepare_draft_preserves_candidate_without_tags_and_finalizes_later(self):
        for channel in ("alpha", "stable"):
            with self.subTest(channel=channel):
                self.channel = channel
                self.fixture()
                receipt = self.verify()
                record = next(row for row in receipt['releases'] if row['repository'].endswith(CAMERA))
                with (patch.object(publisher, 'projects', return_value=self.config),
                      patch.object(candidates, 'github_json', side_effect=self.api),
                      patch.object(publisher, 'existing_release', return_value=None),
                      patch.object(publisher.subprocess, 'check_output', side_effect=self.create),
                      patch.object(publisher.subprocess, 'run', side_effect=self.mutate)):
                    draft = publisher.preserve_component_draft(
                        record['repository'], CAMERA, channel, record['tag'],
                        record['source']['source_commit'], record['source']['sha256'], Path(record['assets']))
                self.assertTrue(draft['draft'])
                self.assertEqual(draft['prerelease'], channel != 'stable')
                self.assertFalse(self.tags)
                self.assertEqual({asset['name'] for asset in draft['assets']}, set(record['checksums']) - {'release-notes.md'})
                self.publish(receipt)
                self.assertEqual(self.releases[record['repository'], record['tag']]['draft'], channel != 'stable')
                self.tags.clear()
                self.releases.clear()
                shutil.rmtree(self.root / 'verified')

    def test_stable_draft_retry_with_identical_assets_and_new_zip_digest_finalizes(self):
        self.channel = 'stable'
        self.fixture()
        receipt = self.verify()
        record = next(row for row in receipt['releases'] if row['repository'].endswith(CAMERA))
        with (patch.object(publisher, 'projects', return_value=self.config),
              patch.object(candidates, 'github_json', side_effect=self.api),
              patch.object(publisher, 'existing_release', return_value=None),
              patch.object(publisher.subprocess, 'check_output', side_effect=self.create),
              patch.object(publisher.subprocess, 'run', side_effect=self.mutate)):
            publisher.preserve_component_draft(record['repository'], CAMERA, 'stable', record['tag'],
                record['source']['source_commit'], record['source']['sha256'], Path(record['assets']))
        self.releases[record['repository'], record['tag']]['body'] = 'Edited release description'
        retry = deepcopy(record)
        retry['source']['sha256'] = 'a' * 64
        self.commands.clear()
        self.publish({'schema_version': 1, 'releases': [retry]})
        release = self.releases[record['repository'], record['tag']]
        self.assertFalse(release['draft'])
        self.assertEqual(release['body'], 'Edited release description')
        self.assertFalse(any(command[4].startswith('https://uploads.github.com/') for command in self.commands))

    def test_services_draft_uses_same_shared_publisher_and_no_tags(self):
        self.fixture()
        receipt = self.verify()
        record = next(row for row in receipt['releases'] if row['repository'].endswith(SERVICES))
        source = record['source']
        with (patch.object(publisher, 'configured_projects', return_value=self.config),
              patch.object(candidates, 'github_json', side_effect=self.api),
              patch.object(publisher, 'existing_release', return_value=None),
              patch.object(publisher.subprocess, 'check_output', side_effect=self.create),
              patch.object(publisher.subprocess, 'run', side_effect=self.mutate),
              patch.dict(publisher.os.environ, GITHUB_SHA=source['workflow_commit'],
                         GITHUB_RUN_ID=str(source['run_id']), GITHUB_REF_NAME=source['branch'])):
            draft = publisher.preserve_component_draft(
                record['repository'], SERVICES, 'alpha', record['tag'],
                source['source_commit'], source['sha256'], Path(record['assets']))
        self.assertTrue(draft['draft'])
        self.assertFalse(self.tags)
        self.assertEqual({asset['name'] for asset in draft['assets']}, set(record['checksums']) - {'release-notes.md'})

    def test_stable_uses_canonical_tags_and_publishes_after_verified_uploads(self):
        self.channel = 'stable'
        self.fixture()
        receipt = self.verify()
        self.publish(receipt)
        self.assertTrue(all(not row['draft'] and not row['prerelease'] for row in self.releases.values()))
        self.assertEqual(self.tags['carmanspb/' + CAMERA, 'v1.2.3'], '1' * 40)
        self.assertEqual(self.tags['carmanspb/' + SERVICES, 'v1.2.3-k2-system'], '2' * 40)
        before = len(self.commands)
        self.publish(receipt)
        self.assertEqual(len(self.commands), before)

    def test_retry_keeps_withdrawn_components_private_and_requires_exact_tags_and_assets(self):
        self.channel = 'stable'
        self.fixture()
        receipt = self.verify()
        self.publish(receipt)
        self.commands.clear()
        for release in self.releases.values():
            release.update(draft=True, published_at='2026-12-24T21:44:50Z')
        original = deepcopy(self.releases)
        self.publish(receipt)
        self.assertEqual(self.releases, original)
        self.assertFalse(self.commands)
        key = ('carmanspb/' + CAMERA, 'v1.2.3')
        draft = self.releases[key]
        asset = draft['assets'].pop()
        with self.assertRaisesRegex(ValueError, 'lacks approved'):
            self.publish(receipt)
        draft['assets'].append(asset)
        asset['digest'] = 'sha256:' + 'f' * 64
        with self.assertRaisesRegex(ValueError, 'assets differ'):
            self.publish(receipt)
        self.releases = original
        del self.tags[key]
        with self.assertRaisesRegex(ValueError, 'missing.*tag'):
            self.publish(receipt)
        self.assertFalse(self.commands)

    def test_withdrawn_feed_and_distribution_tags_require_new_releases(self):
        self.channel = 'stable'
        self.fixture()
        receipt = self.verify()
        for repository in (gate.FEED, gate.DISTRIBUTION):
            record = (self.root_record('stable') if repository == gate.DISTRIBUTION
                      else deepcopy(receipt['releases'][0]))
            record['repository'] = repository
            selected = {'schema_version': 1, 'releases': [record]}
            self.publish(selected)
            draft = self.releases[repository, record['tag']]
            draft.update(draft=True, published_at='2026-12-24T21:44:50Z')
            self.commands.clear()
            with self.assertRaisesRegex(ValueError, 'Refusing to reopen'):
                self.publish(selected)
            self.assertFalse(self.commands)

    def test_recovered_model_keeps_draft_tag_and_new_workflow_identity(self):
        self.channel = 'stable'
        project = dict(self.config[CAMERA], payload_paths=['models/bed', '.github/actions/shared'])
        source, packages = self.component()
        source['source_commit'] = '3' * 40
        selection = {'components': {CAMERA: source}, 'channel': 'stable'}
        feed = {'candidate_sources': {'packages': packages}}
        path = self.root / '201.zip'
        with zipfile.ZipFile(path) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        manifest = json.loads(files['component-manifest.json'])
        manifest['input_sha256'] = 'a' * 64
        files['component-manifest.json'] = encoded(manifest)
        with zipfile.ZipFile(path, 'w') as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        source['sha256'] = candidates.digest(path)
        comparison = {'status': 'ahead', 'files': [{'filename': 'models/other/tool.py'}]}
        with patch.object(candidates, 'download_candidate', return_value=path), patch.object(
                candidates, 'github_json', side_effect=[self.artifacts[201], comparison]):
            record = publisher.prepare_project(CAMERA, project, selection, feed, self.root)
        self.assertEqual(record['source'], source)
        self.assertEqual(record['tags'], {'v1.2.3': '1' * 40})
        draft = {'draft': True, 'prerelease': False, 'target_commitish': '1' * 40, 'assets': []}
        with patch.object(publisher, 'existing_tag', return_value=None), patch.object(
                publisher, 'existing_release', return_value=draft):
            self.assertEqual(publisher.preflight(record), draft)
            draft['target_commitish'] = source['source_commit']
            with self.assertRaisesRegex(ValueError, 'Existing release differs'):
                publisher.preflight(record)

    def test_release_required_false_creates_no_tags_or_releases(self):
        self.fixture(required=False)
        receipt = self.verify()
        self.publish(receipt)
        self.assertFalse(self.commands)
        self.assertFalse(self.tags)

    def test_untrusted_assembly_blocks_publication(self):
        self.fixture()
        self.runs[104]['conclusion'] = 'failure'
        with self.assertRaisesRegex(ValueError, 'trusted source build'):
            self.verify()
        self.assertFalse(self.commands)

    def test_selected_feed_digest_mismatch_blocks_publication(self):
        self.fixture()
        original = gate.read_receipt

        def altered(run_id, destination, promotion_sha=None, artifact_id=None, run_attempt=None):
            selection, inputs = original(run_id, destination, promotion_sha, artifact_id, run_attempt)
            selection['feed']['bundle_sha256'] = '0' * 64
            return selection, inputs

        with patch.object(gate, 'read_receipt', side_effect=altered):
            with self.assertRaisesRegex(ValueError, 'APK feed differs'):
                self.verify()
        self.assertFalse(self.commands)

    def test_assembled_platform_must_match_signed_feed(self):
        self.fixture()
        original = gate.read_receipt

        def altered(run_id, destination, promotion_sha=None, artifact_id=None, run_attempt=None):
            selection, inputs = original(run_id, destination, promotion_sha, artifact_id, run_attempt)
            inputs['artifacts']['platform']['sha256'] = '0' * 64
            return selection, inputs

        with patch.object(gate, 'read_receipt', side_effect=altered):
            with self.assertRaisesRegex(ValueError, 'Platform differs'):
                self.verify()
        self.assertFalse(self.commands)

    def test_conflicting_tag_is_found_before_any_mutation(self):
        self.fixture()
        receipt = self.verify()
        self.tags['carmanspb/' + SERVICES, 'v' + self.version()] = 'f' * 40
        with self.assertRaisesRegex(ValueError, 'another canonical source'):
            self.publish(receipt)
        self.assertFalse(self.commands)

    def test_changed_staged_bytes_are_rejected(self):
        self.fixture()
        receipt = self.verify()
        (Path(receipt['releases'][0]['assets']) / 'release-notes.md').write_text('changed')
        with self.assertRaisesRegex(ValueError, 'changed before publication'):
            self.publish(receipt)
        self.assertFalse(self.commands)

    def test_retry_uploads_only_missing_draft_asset(self):
        self.fixture()
        receipt = self.verify()
        self.publish(receipt)
        key = ('carmanspb/' + CAMERA, 'v' + self.version())
        removed = self.releases[key]['assets'].pop()
        self.commands.clear()
        self.publish(receipt)
        self.assertEqual(len(self.commands), 1)
        self.assertTrue(self.commands[0][4].startswith('https://uploads.github.com/'))
        self.assertEqual(Path(self.commands[0][-1]).name, removed['name'])

    def test_modified_remote_notes_are_preserved_and_extra_assets_are_rejected(self):
        self.fixture()
        receipt = self.verify()
        self.publish(receipt)
        key = ('carmanspb/' + CAMERA, 'v' + self.version())
        original = deepcopy(self.releases[key])
        for field in ('body', 'assets'):
            self.releases[key] = deepcopy(original)
            if field == 'body':
                self.releases[key]['body'] += 'changed notes'
            else:
                self.releases[key]['assets'].append({'name': 'unexpected', 'digest': 'sha256:' + '0' * 64})
            self.commands.clear()
            if field == 'body':
                self.publish(receipt)
                self.assertEqual(self.releases[key]['body'], original['body'] + 'changed notes')
            else:
                with self.assertRaisesRegex(ValueError, 'differs|differ'):
                    self.publish(receipt)
            self.assertFalse(self.commands)

    def test_web_drafts_omit_duplicate_and_remove_legacy_attachment(self):
        self.fixture()
        receipt = self.verify()
        record = next(row for row in receipt['releases'] if row['repository'].endswith(CAMERA))
        record['repository'] = 'carmanspb/k2-unlocked-mainsail'
        directory = Path(record['assets'])
        for name in ('mainsail.zip', 'unique.zip'):
            (directory / name).write_bytes(name.encode())
            record['checksums'][name] = candidates.digest(directory / name)
        selected = {'schema_version': 1, 'releases': [record]}
        self.publish(selected)
        release = self.releases[record['repository'], record['tag']]
        self.assertNotIn('mainsail.zip', {asset['name'] for asset in release['assets']})
        self.assertIn('unique.zip', {asset['name'] for asset in release['assets']})
        release['assets'].append({'name': 'mainsail.zip', 'id': 99,
                                  'digest': 'sha256:' + record['checksums']['mainsail.zip']})
        release['body'] = 'Manually edited description'
        self.commands.clear()
        self.publish(selected)
        self.assertEqual(release['body'], 'Manually edited description')
        self.assertNotIn('mainsail.zip', {asset['name'] for asset in release['assets']})
        self.assertEqual([command[3] for command in self.commands], ['DELETE'])

    def test_legacy_declared_web_zip_can_be_absent_but_other_extra_cannot(self):
        source = {'repository': 'carmanspb/k2-unlocked-fluidd'}
        manifest = {'release_required': True, 'additional_assets': {'fluidd.zip': 'a' * 64}}
        entries = {'web': {'asset': 'web.tar.gz', 'sha256': 'b' * 64}}
        files = dict.fromkeys(['web.tar.gz', 'release-metadata.json', 'release-notes.md', 'component-manifest.json'])
        with patch.object(candidates, 'validate_manifest', return_value=entries):
            _, checksums, _, _ = publisher.inventory(None, files, source, {}, manifest, {})
            self.assertEqual(checksums, {'web.tar.gz': 'b' * 64})
            manifest['additional_assets']['other.zip'] = 'c' * 64
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                publisher.inventory(None, files, source, {}, manifest, {})

    def test_another_valid_zip_descriptor_cannot_replace_the_assembled_component(self):
        self.fixture()
        self.artifacts[205] = dict(self.artifacts[201], id=205)
        shutil.copyfile(self.root / '201.zip', self.root / '205.zip')
        original = gate.read_receipt

        def altered(run_id, destination, promotion_sha=None, artifact_id=None, run_attempt=None):
            selection, inputs = original(run_id, destination, promotion_sha, artifact_id, run_attempt)
            selection['components'][CAMERA]['artifact_id'] = 205
            return selection, inputs

        with patch.object(gate, 'read_receipt', side_effect=altered):
            with self.assertRaisesRegex(ValueError, 'another candidate'):
                self.verify()
        self.assertFalse(self.commands)

    def test_configured_fork_prefix_publishes_exact_tag_and_numeric_package_version(self):
        self.channel = 'stable'
        self.config[CAMERA]['tag_prefix'] = 'k2-v'
        self.fixture()
        receipt = self.verify()
        self.publish(receipt)
        self.assertEqual(self.tags['carmanspb/' + CAMERA, 'k2-v1.2.3'], '1' * 40)
        self.assertNotIn(('carmanspb/' + CAMERA, 'v1.2.3'), self.tags)

    def test_new_fork_release_cannot_create_legacy_upstream_prefix(self):
        self.fixture()
        self.config[CAMERA]['tag_prefix'] = 'k2-v'
        with self.assertRaisesRegex(ValueError, 'configured prefix'):
            self.verify()
        self.assertFalse(self.commands)

    def test_unchanged_legacy_fork_release_is_read_without_republishing(self):
        self.fixture(required=False)
        self.config[CAMERA]['tag_prefix'] = 'k2-v'
        receipt = self.verify()
        self.publish(receipt)
        self.assertFalse(self.commands)
