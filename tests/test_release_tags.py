"""Configured tag ownership never changes numeric package identities."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from release_tags import package_version, version_from_tag
from test_candidate_sources import MODULE, SOURCE, PROJECT, ENTRY


class ReleaseTagTests(unittest.TestCase):
    def test_configured_and_legacy_owned_tags_parse_to_numeric_versions(self):
        project = {'tag_prefix': 'k2-v'}
        for tag in ['k2-v1.2.3-alpha.4', 'v1.2.3-alpha.4']:
            self.assertEqual(version_from_tag(tag, project), '1.2.3-alpha.4')
        with self.assertRaises(ValueError): version_from_tag('v1.2.3', project, allow_legacy=False)
        for tag in ['other-v1.2.3', 'k2-v01.2.3', '1.2.3', 'k2-v1.2.3-alpha.0']:
            with self.subTest(tag=tag), self.assertRaises(ValueError): version_from_tag(tag, project)
        self.assertEqual(package_version('v1.2.3'), '1.2.3')
        with self.assertRaises(ValueError): package_version('k2-v1.2.3')

    def test_configured_candidate_keeps_package_version_numeric(self):
        project = dict(PROJECT, tag_prefix='k2-v')
        entry = dict(ENTRY, release_tag='k2-v1.0.0-alpha.1')
        manifest = {'schema_version': 1, 'source_commit': SOURCE['source_commit'],
                    'release_tag': entry['release_tag'], 'packages': {'component': entry}}
        metadata = {'schema_version': 1, 'repository': SOURCE['repository'],
                    'commit': SOURCE['source_commit'], 'release_tag': entry['release_tag'], 'requires': []}
        packages = MODULE.validate_manifest(SOURCE, project, manifest, metadata)
        self.assertEqual(packages['component']['version'], '1.0.0-alpha.1')
        for field, value in [('version', 'k2-v1.0.0-alpha.1'), ('version', '9.0.0'),
                             ('release_tag', 'other-v1.0.0-alpha.1')]:
            bad = copy.deepcopy(manifest)
            bad['packages']['component'][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                MODULE.validate_manifest(SOURCE, project, bad, metadata)

    def test_explicit_component_overrides_use_each_projects_configured_prefix(self):
        from build_feed import validate_component_tags
        projects = {'fork': {'tag_prefix': 'k2-v'}, 'ordinary': {}}
        validate_component_tags({'fork': 'k2-v1.0.0-alpha.4', 'ordinary': 'v1.0.0'}, projects)
        validate_component_tags({'fork': 'v1.0.0-alpha.1'}, projects)
        for tags in [{'fork': 'other-v1.0.0'}, {'ordinary': 'k2-v1.0.0'}, {'missing': 'v1.0.0'}]:
            with self.subTest(tags=tags), self.assertRaises(ValueError):
                validate_component_tags(tags, projects)
