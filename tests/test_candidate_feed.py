"""Exercise candidate APK preparation through the normal feed builder entry point."""

import base64
import copy
import hashlib
import importlib.util
import json
import os
import runpy
import sys
import zipfile
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/build_feed.py'
SPEC = importlib.util.spec_from_file_location('candidate_feed_test', SCRIPT)
FEED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FEED)


def approval(sources):
    encoded = json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()
    plan = {'schema_version': 1, 'sources': sources,
            'sources_sha256': hashlib.sha256(encoded).hexdigest(), 'dependencies': {'k2-system': []}}
    return plan, hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


class CandidateFeedTests(unittest.TestCase):
    def test_candidate_mode_requires_approval_before_source_or_package_work(self):
        with patch.object(FEED, 'prepare_candidate_inputs') as sources, \
                patch.object(FEED, 'build_package') as build:
            with self.assertRaisesRegex(ValueError, 'requires dependency approval'):
                FEED.build_feed('1.0.0', None, Path('unused'), candidate_selection={})
            sources.assert_not_called()
            build.assert_not_called()

    def test_selected_dependency_overrides_are_bound_to_the_verified_source_map(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'rootfs.tar'
            archive.write_bytes(b'platform')
            overrides = {'k2-system': []}
            selection = {'schema_version': 1, 'channel': 'alpha',
                         'platform': {'version': '1.0.0'}, 'components': {'services': {}},
                         'dependency_overrides': overrides}
            with patch.object(FEED, 'candidate_platform', return_value=({}, 'a' * 40, archive)), \
                    patch.object(FEED, 'candidate_components', return_value=({'k2-system': {}}, [], {}, {})):
                prepared = FEED.prepare_candidate_inputs(selection, {'services': {}}, root)
            source = prepared['sources']
            self.assertEqual(source['dependency_overrides'], overrides)
            plan, digest = approval(source)
            self.assertEqual(FEED.approved_candidate_dependencies(plan, source, digest), overrides)
            changed = copy.deepcopy(source)
            changed['dependency_overrides']['k2-system'] = ['different']
            with self.assertRaisesRegex(ValueError, 'differs'):
                FEED.approved_candidate_dependencies(plan, changed, digest)

    def test_stable_sources_keep_major_scope_and_testing_sources_use_exact_platform(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / 'rootfs.tar'
            archive.write_bytes(b'platform')
            for channel in ('stable', 'alpha', 'beta'):
                selection = {'schema_version': 1, 'channel': channel,
                             'platform': {'version': '1.0.0'}, 'components': {'services': {}}}
                with self.subTest(channel=channel), \
                        patch.object(FEED, 'candidate_platform', return_value=({}, 'a' * 40, archive)), \
                        patch.object(FEED, 'candidate_components', return_value=({'k2-system': {}}, [], {}, {})):
                    prepared = FEED.prepare_candidate_inputs(selection, {'services': {}}, root)
                self.assertEqual(prepared['sources'].get('repository_scope', 'major'),
                                 'major' if channel == 'stable' else 'platform')

    def test_complete_selection_is_required_before_downloads(self):
        selection = {'schema_version': 1, 'channel': 'alpha',
                     'platform': {'version': '1.0.0'}, 'components': {}}
        with patch.object(FEED, 'candidate_platform') as platform:
            with self.assertRaisesRegex(ValueError, 'complete component selection'):
                FEED.prepare_candidate_inputs(selection, {'component': {}}, Path('unused'))
            platform.assert_not_called()

    def test_component_channel_branch_is_checked_before_loading_payloads(self):
        for channel, branch in [('alpha', 'feature'), ('beta', 'feature'), ('stable', 'develop')]:
            selection = {'channel': channel, 'components': {'component': {'branch': branch}}}
            project = {'component': {'repository': 'owner/component'}}
            with self.subTest(channel=channel), patch.dict(sys.modules), \
                    patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]):
                import candidate_sources
                with patch.object(candidate_sources, 'load_component') as loader:
                    with self.assertRaisesRegex(ValueError, 'branch differs'):
                        FEED.candidate_components(selection, project, Path('unused'))
                    loader.assert_not_called()

    def test_alpha_beta_mix_new_development_payloads_with_stable_main_components_and_services(self):
        import candidate_sources
        projects = {
            'stable-fork': {'repository': 'owner/stable-fork', 'package': 'stable-package', 'tag_prefix': 'k2-v'},
            'changed': {'repository': 'owner/changed', 'package': 'changed-package'},
            'services': {'repository': 'owner/services', 'services': ['service-one', 'service-two']},
        }
        for channel in ('alpha', 'beta'):
            selection = {'channel': channel, 'components': {
                name: {'branch': 'develop' if name == 'changed' else 'main'} for name in projects}}
            def load(source, project, destination):
                destination.mkdir(parents=True)
                name = project['repository'].split('/')[-1]
                versions = {'stable-fork': ['1.0.0'], 'changed': [f'2.0.0-{channel}.1'],
                            'services': ['1.2.0', '2.0.0']}[name]
                names = project.get('services', [project.get('package')])
                entries = {package: {'version': version, 'asset': package + '.tar.gz'}
                           for package, version in zip(names, versions)}
                tag = 'k2-v1.0.0' if name == 'stable-fork' else ('v3.0.0' if name == 'services' else 'v' + versions[0])
                manifest = 'services-manifest.json' if 'services' in project else 'component-manifest.json'
                (destination / manifest).write_text(json.dumps({'release_tag': tag}))
                return entries, []
            with self.subTest(channel=channel), tempfile.TemporaryDirectory() as temp, \
                    patch.object(candidate_sources, 'load_component', side_effect=load):
                packages, _, tags, _ = FEED.candidate_components(selection, projects, Path(temp))
                self.assertEqual(packages['stable-package']['version'], '1.0.0')
                self.assertEqual(packages['changed-package']['version'], f'2.0.0-{channel}.1')
                self.assertEqual(packages['service-two']['version'], '2.0.0')
                self.assertEqual(tags['stable-fork'], 'k2-v1.0.0')

    def test_main_component_rejects_prerelease_aggregate_or_independent_payload_versions(self):
        import candidate_sources
        for services, tag, version in [(False, 'v1.0.0-alpha.1', '1.0.0-alpha.1'),
                                       (True, 'v2.0.0', '1.0.0-alpha.1'),
                                       (True, 'v2.0.0-beta.1', '1.0.0')]:
            project = {'repository': 'owner/component', **({'services': ['package']} if services else {'package': 'package'})}
            def load(source, config, destination):
                destination.mkdir(parents=True)
                (destination / ('services-manifest.json' if services else 'component-manifest.json')).write_text(json.dumps({'release_tag': tag}))
                return {'package': {'version': version, 'asset': 'payload.tar.gz'}}, []
            with self.subTest(services=services, tag=tag, version=version), tempfile.TemporaryDirectory() as temp, \
                    patch.object(candidate_sources, 'load_component', side_effect=load), \
                    self.assertRaisesRegex(ValueError, 'must contain stable versions'):
                FEED.candidate_components({'channel': 'alpha', 'components': {'component': {'branch': 'main'}}},
                                          {'component': project}, Path(temp))

    def test_development_unchanged_preparation_can_reuse_a_stable_payload_version(self):
        import candidate_sources
        def load(source, project, destination):
            destination.mkdir(parents=True)
            (destination / 'component-manifest.json').write_text(json.dumps({'release_tag': 'v1.0.0'}))
            return {'package': {'version': '1.0.0', 'asset': 'payload.tar.gz'}}, []
        with tempfile.TemporaryDirectory() as temp, patch.object(candidate_sources, 'load_component', side_effect=load):
            packages, _, _, _ = FEED.candidate_components(
                {'channel': 'beta', 'components': {'component': {'branch': 'develop'}}},
                {'component': {'repository': 'owner/component', 'package': 'package'}}, Path(temp))
            self.assertEqual(packages['package']['version'], '1.0.0')

    def test_alpha_beta_platform_can_reuse_stable_main_or_develop_candidate(self):
        import candidate_sources
        for channel in ('alpha', 'beta'):
            for branch in ('main', 'develop'):
                with self.subTest(channel=channel, branch=branch), tempfile.TemporaryDirectory() as temp:
                    root = Path(temp)
                    source = {'branch': branch, 'source_commit': 'a' * 40}
                    manifest = {'schema': 1, 'platform_version': '1.0.0', 'source_revision': 'a' * 40,
                                'files': {'rootfs.tar': hashlib.sha256(b'rootfs').hexdigest()}}
                    artifact = root / 'platform.zip'
                    with zipfile.ZipFile(artifact, 'w') as stream:
                        stream.writestr('distribution-assets.json', json.dumps(manifest))
                        stream.writestr('rootfs.tar', b'rootfs')
                    with patch.object(candidate_sources, 'download_candidate', return_value=artifact):
                        release, _, archive = FEED.candidate_platform(
                            {'channel': channel, 'platform': {'version': '1.0.0', 'source': source}}, root / 'out')
                    self.assertFalse(release['prerelease'])
                    self.assertEqual(archive.read_bytes(), b'rootfs')
        with tempfile.TemporaryDirectory() as temp, patch.object(candidate_sources, 'download_candidate') as download:
            with self.assertRaisesRegex(ValueError, 'baseline must be stable'):
                FEED.candidate_platform({'channel': 'alpha', 'platform': {'version': '1.0.0-alpha.1',
                    'source': {'branch': 'main'}}}, Path(temp))
            download.assert_not_called()

    def test_explicit_published_prerelease_platform_can_remain_unchanged(self):
        for channel in ('alpha', 'beta'):
            selection = {'channel': channel, 'platform': {'version': '1.0.0-alpha.1', 'release_tag': 'v1.0.0-alpha.1'}}
            release = {'prerelease': True, 'tag_name': 'v1.0.0-alpha.1'}
            with self.subTest(channel=channel), tempfile.TemporaryDirectory() as temp, \
                    patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]), \
                    patch.object(FEED, 'published', return_value=release) as published, \
                    patch.object(FEED, 'download', return_value=Path(temp) / 'rootfs.tar'), \
                    patch.object(FEED, 'release_commit', return_value='a' * 40):
                result, commit, _ = FEED.candidate_platform(selection, Path(temp))
                self.assertIs(result, release)
                self.assertEqual(commit, 'a' * 40)
                published.assert_called_once_with('carmanspb/k2-unlocked-platform', 'v1.0.0-alpha.1')
        selection['channel'] = 'stable'
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(FEED, 'published', return_value=release), \
                patch.object(FEED, 'download') as download:
            with self.assertRaisesRegex(ValueError, 'baseline must be stable'):
                FEED.candidate_platform(selection, Path(temp))
            download.assert_not_called()

    def test_explicit_published_prerelease_component_baseline_is_allowed_for_alpha_beta(self):
        projects = {'component': {'repository': 'owner/component'}}
        selected = {'release_tag': 'v1.0.0-alpha.1'}
        release = {'prerelease': True, 'tag_name': 'v1.0.0-alpha.1'}
        entries = {'component': {'version': '1.0.0-alpha.1'}}
        for channel in ('alpha', 'beta'):
            selection = {'channel': channel, 'components': {'component': selected}}
            with self.subTest(channel=channel), patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]), \
                    patch.object(FEED, 'published', return_value=release) as published, \
                    patch.object(FEED, 'read_component', return_value=(entries, [])):
                packages, requires, releases, payloads = FEED.candidate_components(selection, projects, Path('unused'))
                self.assertEqual(packages, entries)
                self.assertEqual(releases, {'component': 'v1.0.0-alpha.1'})
                self.assertEqual(payloads, {})
                published.assert_called_once_with('owner/component', 'v1.0.0-alpha.1')
        selection['channel'] = 'stable'
        with patch.object(FEED, 'published', return_value=release), patch.object(FEED, 'read_component') as read:
            with self.assertRaisesRegex(ValueError, 'baseline must be stable'):
                FEED.candidate_components(selection, projects, Path('unused'))
            read.assert_not_called()

    def test_platform_candidate_verifies_distribution_rootfs_before_use(self):
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]):
            import candidate_sources
            root = Path(temp)
            source = {'branch': 'develop', 'source_commit': 'a' * 40}
            selection = {'channel': 'beta', 'platform': {'version': '1.0.0-beta.1', 'source': source}}
            manifest = {'schema': 1, 'platform_version': '1.0.0-beta.1', 'source_revision': 'a' * 40,
                        'files': {'rootfs.tar': hashlib.sha256(b'rootfs').hexdigest()}}
            artifact = root / 'candidate.zip'
            with zipfile.ZipFile(artifact, 'w') as stream:
                stream.writestr('distribution-assets.json', json.dumps(manifest))
                stream.writestr('rootfs.tar', b'rootfs')
            with patch.object(candidate_sources, 'download_candidate', return_value=artifact) as download:
                release, commit, archive = FEED.candidate_platform(selection, root / 'valid')
                self.assertEqual(commit, 'a' * 40)
                self.assertEqual(archive.read_bytes(), b'rootfs')
                self.assertTrue(release['prerelease'])
                download.assert_called_once_with(source, {'repository': 'carmanspb/k2-unlocked-platform'},
                                                 root / 'valid/platform.zip')
                manifest['files']['rootfs.tar'] = '0' * 64
                with zipfile.ZipFile(artifact, 'w') as stream:
                    stream.writestr('distribution-assets.json', json.dumps(manifest))
                    stream.writestr('rootfs.tar', b'rootfs')
                with self.assertRaisesRegex(ValueError, 'rootfs checksum'):
                    FEED.candidate_platform(selection, root / 'tampered')

    def run_candidate(self, root, *, tamper=False, reuse=False, compatible=False, baseline_tamper=False,
                      old_major=False, legacy=False, release_only=False, trusted_source=False, scoped=False, staged=False):
        selected_version = "1.0.1" if staged else "1.0.0-alpha.1"
        project = {FEED.SERVICES: {'repository': 'owner/services', 'services': ['k2-system']}}
        layout = {'k2-system': {'files': {'payload': '/usr/bin/k2-system'}}}
        payload = root / 'payload'
        payload.write_bytes(b'service payload')
        archive = root / 'payload.tar.gz'
        with tarfile.open(archive, 'w:gz') as stream:
            stream.add(payload, arcname='payload')
        packages = {'k2-system': {'version': '1.0.0-alpha.1', 'repository': 'owner/services',
                                 'release_tag': 'v1.0.0-alpha.1', 'source_commit': 'a' * 40,
                                 'sha256': FEED.digest(archive), 'asset': archive.name,
                                 'architecture': 'armv7', 'license': 'MIT'}}
        sources = {'schema_version': 1,
                   'platform': {'version': selected_version, 'source_commit': 'b' * 40,
                                'sha256': hashlib.sha256(b'base').hexdigest()},
                   'packages': packages, 'requires': []}
        if scoped:
            sources['repository_scope'] = 'platform'
        previous = None
        legacy_source = SCRIPT.read_bytes() + b'\n# previous orchestration source\n'
        if reuse:
            prior_folder = root / 'prior/armv7'
            prior_folder.mkdir(parents=True)
            prior_asset = 'k2-system-1.0.0_alpha1-r0.apk'
            (prior_folder / prior_asset).write_bytes(b'existing signed APK')
            (prior_folder / 'Packages.adb').write_bytes(b'old signed index')
            prior_entry = {'version': '1.0.0_alpha1-r0', 'asset': prior_asset,
                           'sha256': FEED.digest(prior_folder / prior_asset),
                           'candidate_sha256': hashlib.sha256(b'old unsigned APK').hexdigest(),
                           'inputs': {'source_sha256': FEED.digest(archive), 'dependencies': [],
                                      'architecture': 'armv7', 'license': 'MIT',
                                      'source_repository': 'owner/services', 'version': '1.0.0_alpha1',
                                      'component_version': '1.0.0-alpha.1',
                                      'recipe': (FEED.Recipe(legacy_source).digest if legacy else FEED.Recipe(SCRIPT.read_bytes()).fingerprint(layout['k2-system'])), 'builder': 'alpine@sha256:' + 'c' * 64,
                                      'layout': layout['k2-system']}}
            prior_manifest = {'signed': True, 'platform_version': '0.9.0' if old_major else '1.0.0-alpha.1',
                              'platform_rootfs_sha256': hashlib.sha256(b'old base' if old_major else b'base').hexdigest(),
                              'packages': {'k2-system': prior_entry},
                              'index_sha256': FEED.digest(prior_folder / 'Packages.adb')}
            if staged:
                folder = root / 'platform-compatibility/1.0.0'
                folder.mkdir(parents=True)
                (folder / 'rootfs.tar').write_bytes(b'previous root')
                checksum = FEED.digest(folder / 'rootfs.tar')
                (folder / 'distribution-assets.json').write_text(json.dumps({
                    'schema': 1, 'platform_version': '1.0.0', 'source_revision': 'd' * 40,
                    'files': {'rootfs.tar': checksum}}))
                prior_manifest.update(platform_version='1.0.0', platform_rootfs_sha256=checksum)
            (root / 'prior/manifest.json').write_text(json.dumps(prior_manifest))
            previous = root / 'previous.tar.gz'
            with tarfile.open(previous, 'w:gz') as stream:
                stream.add(root / 'prior/manifest.json', arcname='manifest.json')
                stream.add(prior_folder, arcname='armv7')
            sources['previous_feed'] = {'release_tag': 'platform-0.9.0-feed-1' if old_major else 'platform-1.0.0-alpha.1-feed-1',
                                        'sha256': FEED.digest(previous)}
            if legacy and not release_only:
                sources['previous_feed']['source'] = {'repository': 'carmanspb/k2-unlocked-package-feed',
                                                      'source_commit': 'e' * 40}
        plan, approved = approval(copy.deepcopy(sources))
        if baseline_tamper:
            previous.write_bytes(b'changed prior bundle')
        if tamper:
            sources['packages']['k2-system']['version'] = '1.0.0-alpha.2'

        def prepare(selection, projects, work, component_baselines=None):
            platform = work / 'platform'
            platform.mkdir()
            (platform / 'rootfs.tar').write_bytes(b'base')
            return {'platform': {'tag_name': 'v' + selected_version, 'prerelease': not staged},
                    'archive': platform / 'rootfs.tar', 'sources': sources,
                    'component_releases': {FEED.SERVICES: 'v1.0.0-alpha.1'},
                    'payloads': {'k2-system': archive}}

        def validate(work, image, folder, *args, **kwargs):
            if old_major:
                self.assertEqual(len(args), 1, 'Do not validate an old-major upgrade against the new firmware base')
            self.assertFalse(kwargs['reindex'])

        def index(work, image, folder):
            (folder / 'Packages.adb').write_bytes(b'verified index')

        def build(work, image, name, version, tree, dependencies, destination, *args, **kwargs):
            self.assertEqual((tree / 'usr/bin/k2-system').read_bytes(), b'service payload')
            destination.write_bytes(b'APK bytes')

        older_platform = root / 'older-rootfs.tar'
        older_platform.write_bytes(b'older base')
        available = [{'tag_name': 'v1.0.0', 'draft': False, 'prerelease': False,
                      'assets': [{'name': 'rootfs.tar'}]}] if compatible or scoped else []
        def resolve(*args, **kwargs):
            self.assertEqual(args[4]('k2-system', 'c' * 40), '1.0.0_alpha1-r0')
            return {}
        configs = [{'projects': project}, {'requires': {}}, {'packages': layout}]
        with patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]), \
                patch.object(FEED.tomllib, 'loads', side_effect=configs), \
                patch.object(FEED, 'prepare_candidate_inputs', side_effect=prepare), \
                patch.object(FEED, 'platform_database', return_value='3.24.4'), \
                patch.object(FEED, 'run', return_value='alpine@sha256:' + 'c' * 64), \
                patch.object(FEED, 'releases', side_effect=lambda repo: [
                    {'tag_name': sources['previous_feed']['release_tag'], 'draft': True, 'target_commitish': 'e' * 40}
                ] if repo == 'carmanspb/k2-unlocked-package-feed' and release_only else available) as releases, \
                patch.object(FEED, 'release_commit', return_value='d' * 40), \
                patch.object(FEED, 'github_json', return_value={'encoding': 'base64', 'content': base64.b64encode(legacy_source).decode()}) as recipe_lookup, \
                patch.object(FEED, 'contains', return_value=False), \
                patch('candidate_sources.release_source_contains', return_value=True), \
                patch.object(FEED, 'published') as published, \
                patch.object(FEED, 'download', return_value=older_platform if compatible else previous) as download, \
                patch.object(FEED, 'resolve_dependencies', side_effect=resolve if compatible or staged else None) as resolver, \
                patch.object(FEED, 'index_packages', side_effect=index) as indexer, \
                patch.object(FEED, 'index_and_validate', side_effect=validate) as validator, \
                patch.object(FEED, 'build_package', side_effect=build) as builder:
            request = {'schema_version': 1, 'channel': 'stable' if staged else 'alpha',
                       'platform': {'version': selected_version}, 'components': {FEED.SERVICES: {}}}
            if reuse:
                request['previous_feed'] = sources['previous_feed']
            if tamper or baseline_tamper:
                with self.assertRaisesRegex(ValueError, 'prior feed checksum' if baseline_tamper else 'approval differs'):
                    FEED.build_feed(selected_version, None, root / 'feed.tar.gz', previous if reuse else None,
                                    candidate_selection=request, approved_plan=plan, approved_digest=approved)
                builder.assert_not_called()
            else:
                FEED.build_feed(selected_version, None, root / 'feed.tar.gz', previous if reuse else None,
                                candidate_selection=request, approved_plan=plan, approved_digest=approved,
                                component_baselines=root if staged else None,
                                previous_source_commit=('e' * 40 if trusted_source else None))
                if reuse:
                    builder.assert_not_called()
                else:
                    builder.assert_called_once()
                indexer.assert_called_once()
                if compatible or staged:
                    self.assertEqual({call.kwargs['database'].name for call in validator.call_args_list},
                                     {'platform-db', '1.0.0'})
            published.assert_not_called()
            if release_only:
                lookup = [call for call in releases.call_args_list if call.args == ('carmanspb/k2-unlocked-package-feed',)]
                self.assertEqual(len(lookup), 0 if trusted_source else 1)
            if legacy:
                recipe_lookup.assert_called_once_with('api', 'repos/carmanspb/k2-unlocked-package-feed/contents/scripts/build_feed.py?ref=' + 'e' * 40)
            else:
                recipe_lookup.assert_not_called()
            if compatible:
                download.assert_called_once()
            else:
                download.assert_not_called()
            if compatible or staged:
                resolver.assert_called_once()
            else:
                resolver.assert_not_called()
        return approved

    def test_withdrawn_base_only_validates_compatibility(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.run_candidate(root, reuse=True, staged=True)
            with tarfile.open(root / 'feed.tar.gz') as stream:
                manifest = json.load(stream.extractfile('manifest.json'))
                self.assertFalse(any(Path(name).name == 'rootfs.tar' for name in stream.getnames()))
            selected = hashlib.sha256(b'base').hexdigest()
            self.assertEqual(manifest['platform_version'], '1.0.1')
            self.assertEqual(manifest['platform_rootfs_sha256'], selected)
            self.assertEqual(manifest['compatible_platforms'], {
                '1.0.0': hashlib.sha256(b'previous root').hexdigest(), '1.0.1': selected})

    def test_feed_uses_approved_unpublished_payloads_and_records_provenance(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            approved = self.run_candidate(root)
            with tarfile.open(root / 'feed.tar.gz') as stream:
                manifest = json.load(stream.extractfile('manifest.json'))
            self.assertEqual(manifest['candidate_channel'], 'alpha')
            self.assertEqual(manifest['approved_dependencies_sha256'], approved)
            self.assertEqual(manifest['packages']['k2-system']['version'], '1.0.0_alpha1-r0')

    def test_prerelease_feed_validates_only_selected_firmware_and_reuses_prior_apks(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.run_candidate(root, reuse=True, scoped=True)
            with tarfile.open(root / 'feed.tar.gz') as stream:
                manifest = json.load(stream.extractfile('manifest.json'))
            self.assertEqual(manifest['schema_version'], 2)
            self.assertEqual(manifest['repository_scope'], 'platform')
            self.assertEqual(set(manifest['compatible_platforms']), {'1.0.0-alpha.1'})

    def test_local_prior_bundle_must_match_the_approved_baseline_before_apk_generation(self):
        with tempfile.TemporaryDirectory() as temp:
            self.run_candidate(Path(temp), reuse=True, baseline_tamper=True)

    def test_other_supported_platforms_use_verified_provider_promotion_ancestry(self):
        with tempfile.TemporaryDirectory() as temp:
            self.run_candidate(Path(temp), compatible=True)

    def test_new_platform_major_can_reuse_verified_apks_without_inheriting_old_abi(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.run_candidate(root, reuse=True, old_major=True)
            with tarfile.open(root / 'feed.tar.gz') as stream:
                manifest = json.load(stream.extractfile('manifest.json'))
                self.assertEqual(set(manifest['compatible_platforms']), {'1.0.0-alpha.1'})
                entry = manifest['packages']['k2-system']
                self.assertEqual(stream.extractfile('armv7/' + entry['asset']).read(), b'existing signed APK')
                expected = manifest['candidate_sources']['previous_feed']['sha256']
            self.assertEqual(FEED.digest(root / 'previous.tar.gz'), expected, 'The archived old-major feed must remain unchanged')

    def test_legacy_recipe_migration_preserves_existing_signed_package_and_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.run_candidate(root, reuse=True, legacy=True)
            with tarfile.open(root / 'feed.tar.gz') as stream:
                manifest = json.load(stream.extractfile('manifest.json'))
                entry = manifest['packages']['k2-system']
                self.assertEqual(entry['version'], '1.0.0_alpha1-r0')
                self.assertTrue(entry['inputs']['recipe'].startswith('apk-v2:'))
                self.assertEqual(stream.extractfile('armv7/' + entry['asset']).read(), b'existing signed APK')

    def test_release_only_legacy_recipe_migration_reuses_verified_bytes(self):
        for trusted_source in (False, True):
            with self.subTest(trusted_source=trusted_source), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                self.run_candidate(root, reuse=True, legacy=True, release_only=True, trusted_source=trusted_source)
                with tarfile.open(root / 'feed.tar.gz') as stream:
                    manifest = json.load(stream.extractfile('manifest.json'))
                    entry = manifest['packages']['k2-system']
                    self.assertEqual(entry['version'], '1.0.0_alpha1-r0')
                    self.assertTrue(entry['inputs']['recipe'].startswith('apk-v2:'))
                    self.assertEqual(stream.extractfile('armv7/' + entry['asset']).read(), b'existing signed APK')

    def test_unchanged_candidate_apk_is_reused_with_its_original_signature(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.run_candidate(root, reuse=True)
            with tarfile.open(root / 'feed.tar.gz') as stream:
                manifest = json.load(stream.extractfile('manifest.json'))
                entry = manifest['packages']['k2-system']
                self.assertEqual(stream.extractfile('armv7/' + entry['asset']).read(), b'existing signed APK')
                self.assertIn('candidate_sha256', entry)

    def test_changed_source_after_approval_never_builds_an_apk(self):
        with tempfile.TemporaryDirectory() as temp:
            self.run_candidate(Path(temp), tamper=True)

    def test_incomplete_dependency_plan_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'complete approved dependency plan'):
            FEED.approved_candidate_dependencies({}, {}, 'a' * 64)

    def test_dependency_map_digest_is_bound_to_every_field(self):
        sources = {'packages': {'k2-system': {}}}
        plan, approved = approval(sources)
        plan['dependencies']['k2-system'] = ['other>=1.0.0-r0']
        with self.assertRaisesRegex(ValueError, 'approval differs'):
            FEED.approved_candidate_dependencies(plan, sources, approved)


@unittest.skipUnless(os.environ.get('K2_TEST_APK_TRANSACTION'), 'requires Docker')
class CandidateFeedDockerTests(unittest.TestCase):
    def platform_archive(self, root, version):
        tree = root / 'base'
        tree.mkdir()
        FEED.docker(root, 'alpine:3.24.4', 'sh', '-ec', '''
            mkdir /tmp/root
            apk --root /tmp/root --arch armv7 --initdb --repositories-file /dev/null add --no-scripts
            cp -a /tmp/root/lib /tmp/root/etc /work/base/
            chown -R "$1:$2" /work/base
        ''', 'test-root', str(os.getuid()), str(os.getgid()))
        identity = tree / 'usr/lib/os-release'
        identity.parent.mkdir(parents=True)
        identity.write_text(f'K2_PLATFORM_VERSION="{version}"\nVERSION_ID="3.24.4"\n')
        (tree / 'etc/apk/arch').write_text('armv7\n')
        archive = root / 'rootfs.tar'
        with tarfile.open(archive, 'w') as stream:
            stream.add(tree, arcname='.')
        outer = root / 'platform.zip'
        with zipfile.ZipFile(outer, 'w') as stream:
            stream.write(archive, 'rootfs.tar')
            stream.writestr('distribution-assets.json', json.dumps({
                'schema': 1, 'source_revision': 'a' * 40, 'platform_version': version,
                'files': {'rootfs.tar': FEED.digest(archive)}}))
        return outer

    def service_archive(self, root, version, selected=None):
        payload = root / 'payload'
        payload.write_text('candidate payload\n')
        archive = root / 'service.tar.gz'
        with tarfile.open(archive, 'w:gz') as stream:
            stream.add(payload, arcname='payload')
        entry = {'version': version, 'release_tag': f'v{version}', 'source_commit': 'a' * 40,
                 'sha256': FEED.digest(archive), 'asset': archive.name}
        outer = root / 'services.zip'
        with zipfile.ZipFile(outer, 'w') as stream:
            stream.write(archive, archive.name)
            stream.writestr('services-manifest.json', json.dumps({
                'schema_version': 1, 'source_commit': 'a' * 40, 'release_tag': f'v{version}',
                'services': {'k2-system': entry},
                **({'selected_source_commit': selected} if selected else {})}))
            stream.writestr('release-metadata.json', json.dumps({
                'schema_version': 1, 'commit': 'a' * 40, 'release_tag': f'v{version}',
                'repository': f'carmanspb/{FEED.SERVICES}', 'requires': []}))
        return outer

    def run_channel(self, root, channel, staged=False, main_workflow=False):
        import candidate_sources
        version = '1.0.0' + (f'-{channel}.1' if channel != 'stable' else '')
        selected_commit = ('b' if channel == 'stable' else 'a') * 40
        artifacts = {FEED.PLATFORM: self.platform_archive(root, version),
                     FEED.SERVICES: self.service_archive(root, version, selected_commit if main_workflow else None)}
        def source(project):
            descriptor = {'repository': f'carmanspb/{project}', 'source_commit': 'a' * 40,
                          'branch': 'main' if channel == 'stable' or main_workflow else 'develop'}
            if main_workflow:
                descriptor.update(source_branch='main' if channel == 'stable' else 'develop',
                                  selected_source_commit=selected_commit, workflow_commit='b' * 40,
                                  workflow_ref='main', run_id=7, channel=channel)
                with zipfile.ZipFile(artifacts[project], 'a') as stream:
                    stream.writestr('release-source.json', json.dumps(candidate_sources.release_receipt(descriptor)))
            descriptor['sha256'] = FEED.digest(artifacts[project])
            return descriptor
        selection = {'schema_version': 1, 'channel': channel,
                     'platform': {'version': version, 'source': source(FEED.PLATFORM)},
                     'components': {FEED.SERVICES: source(FEED.SERVICES)}}
        projects = {FEED.SERVICES: {'repository': f'carmanspb/{FEED.SERVICES}', 'services': ['k2-system']}}
        layout = {'k2-system': {'files': {'payload': '/usr/share/k2-system/payload'}}}
        materializing = True
        def download(descriptor, project, destination):
            if staged and not materializing and descriptor['repository'].endswith('/' + FEED.SERVICES):
                self.fail('Read-only source collection and APK build must use the verified staged payload')
            return artifacts[descriptor['repository'].split('/')[-1]]
        with patch.object(candidate_sources, 'download_candidate', side_effect=download), \
                patch.object(FEED, 'published') as published, patch.object(FEED, 'releases', return_value=[]):
            baseline = None
            if staged:
                baseline = root / 'materialized'
                folder = baseline / FEED.SERVICES
                packages, requires = candidate_sources.load_component(selection['components'][FEED.SERVICES], projects[FEED.SERVICES], folder)
                (folder / 'candidate-inputs.json').write_text(json.dumps({'schema_version': 1, 'source': selection['components'][FEED.SERVICES],
                                                                      'packages': packages, 'requires': requires}))
                (baseline / 'index.json').write_text(json.dumps({'schema_version': 1, 'projects': [FEED.SERVICES]}))
                materializing = False
            selection_file = root / 'candidate-selection.json'
            selection_file.write_text(json.dumps(selection))
            sources_file, builder_file = root / 'package-sources.json', root / 'builder-image.txt'
            argv = [str(SCRIPT.with_name('collect_candidate_sources.py')), '--selection', str(selection_file),
                    '--output', str(sources_file), '--builder-image-output', str(builder_file)]
            if staged:
                argv += ['--component-baselines', str(baseline)]
            with patch.object(sys, 'argv', argv), patch.object(FEED.tomllib, 'loads', return_value={'projects': projects}):
                runpy.run_path(str(SCRIPT.with_name('collect_candidate_sources.py')), run_name='__main__')
            plan, approved = approval(json.loads(sources_file.read_text()))
            with patch.object(FEED.tomllib, 'loads', return_value={'projects': projects, 'requires': {}, 'packages': layout}):
                FEED.build_feed(version, None, root / 'feed.tar.gz', candidate_selection=selection,
                                approved_plan=plan, approved_digest=approved,
                                builder_image=builder_file.read_text().strip(), component_baselines=baseline)
            published.assert_not_called()
        if channel == 'stable' or main_workflow:
            key = root / 'temporary-signing.pem'
            FEED.run('openssl', 'genrsa', '-out', str(key), '2048')
            FEED.run(sys.executable, '-B', str(SCRIPT.with_name('sign_feed.py')),
                     '--bundle', str(root / 'feed.tar.gz'), '--private-key', str(key),
                     '--output', str(root / 'signed-feed.tar.gz'))
            with tarfile.open(root / 'signed-feed.tar.gz') as stream:
                signed = json.load(stream.extractfile('manifest.json'))
                self.assertTrue(signed['signed'])
                self.assertEqual(signed['approved_dependencies_sha256'], approved)
                if main_workflow:
                    self.assertEqual(signed['candidate_sources']['platform']['candidate_source'],
                                     selection['platform']['source'])
        with tarfile.open(root / 'feed.tar.gz') as stream:
            manifest = json.load(stream.extractfile('manifest.json'))
            self.assertEqual(manifest['candidate_channel'], channel)
            self.assertEqual(manifest['approved_dependencies_sha256'], approved)
            self.assertEqual(manifest['packages']['k2-system']['version'], FEED.apk_version(version) + '-r0')

    def test_unpublished_alpha_beta_and_stable_payloads_build_installable_apks(self):
        with patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]):
            for channel in ('alpha', 'beta', 'stable'):
                with self.subTest(channel=channel), tempfile.TemporaryDirectory() as temp:
                    self.run_channel(Path(temp), channel)

    def test_main_workflow_receipts_build_and_sign_installable_apks_in_all_channels(self):
        with patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]):
            for channel in ('alpha', 'beta', 'stable'):
                with self.subTest(channel=channel), tempfile.TemporaryDirectory() as temp:
                    self.run_channel(Path(temp), channel, main_workflow=True)

    def test_verified_staged_payload_builds_without_reading_its_expired_ci_source(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(sys, 'path', [str(SCRIPT.parent), *sys.path]):
            self.run_channel(Path(temp), 'alpha', staged=True)


class MainWorkflowFeedTests(unittest.TestCase):
    def test_main_workflow_with_develop_source_accepts_testing_payload_but_not_stable(self):
        import candidate_sources
        project = {'component': {'repository': 'owner/component', 'package': 'package'}}
        descriptor = {'branch': 'main', 'source_branch': 'develop'}
        def load(source, config, destination):
            destination.mkdir(parents=True)
            (destination / 'component-manifest.json').write_text(json.dumps({'release_tag': 'v2.0.0-beta.1'}))
            return {'package': {'version': '2.0.0-beta.1', 'asset': 'package.tar.gz'}}, []
        with tempfile.TemporaryDirectory() as temp, patch.object(candidate_sources, 'load_component', side_effect=load):
            selection = {'channel': 'beta', 'components': {'component': descriptor}}
            packages, _, _, _ = FEED.candidate_components(selection, project, Path(temp) / 'beta')
            self.assertEqual(packages['package']['version'], '2.0.0-beta.1')
            with self.assertRaisesRegex(ValueError, 'branch differs'):
                FEED.candidate_components(dict(selection, channel='stable'), project, Path(temp) / 'stable')

    def test_main_platform_workflow_with_develop_source_accepts_prerelease_receipt(self):
        import candidate_sources
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = {'repository': 'carmanspb/k2-unlocked-platform', 'branch': 'main',
                      'source_branch': 'develop', 'source_commit': 'a' * 40,
                      'selected_source_commit': 'a' * 40, 'workflow_commit': 'b' * 40,
                      'workflow_ref': 'main', 'run_id': 7, 'channel': 'beta'}
            platform = {'version': '1.0.0-beta.1', 'source': source}
            manifest = {'schema': 1, 'platform_version': '1.0.0-beta.1', 'source_revision': 'a' * 40,
                        'files': {'rootfs.tar': hashlib.sha256(b'rootfs').hexdigest()}}
            path = root / 'platform.zip'
            with zipfile.ZipFile(path, 'w') as stream:
                stream.writestr('distribution-assets.json', json.dumps(manifest))
                stream.writestr('rootfs.tar', b'rootfs')
                stream.writestr('release-source.json', json.dumps(candidate_sources.release_receipt(source)))
            with patch.object(candidate_sources, 'download_candidate', return_value=path):
                release, commit, _ = FEED.candidate_platform({'channel': 'beta', 'platform': platform}, root / 'ok')
                self.assertTrue(release['prerelease'])
                self.assertEqual(commit, 'a' * 40)
                with self.assertRaisesRegex(ValueError, 'branch differs'):
                    FEED.candidate_platform({'channel': 'stable', 'platform': platform}, root / 'blocked')
