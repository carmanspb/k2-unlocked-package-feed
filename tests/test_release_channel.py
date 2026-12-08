"""Verify release channel numbering and owner-controlled version decisions."""

import importlib.util
from pathlib import Path
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / '.github/actions/release-channel/select.py'
SPEC = importlib.util.spec_from_file_location('release_channel', SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class ChannelTests(unittest.TestCase):
    def select(self, channel, tags=(), releases=(), **kwargs):
        return MODULE.select('1.4.0', channel, tags, releases, previous='1.3.0', **kwargs)

    def test_alpha_sequence_counts_existing_tags_and_drafts(self):
        result = self.select('alpha', ['v1.4.0-alpha.1'],
                             [{'tag_name': 'v1.4.0-alpha.3', 'draft': True}])
        self.assertEqual(result['tag'], 'v1.4.0-alpha.4')
        self.assertTrue(result['draft'])
        self.assertTrue(result['prerelease'])
        self.assertFalse(result['exists'])

    def test_beta_counter_is_independent(self):
        result = self.select('beta', ['v1.4.0-alpha.8', 'v1.4.0-beta.1', 'v1.5.0-beta.9'])
        self.assertEqual(result['tag'], 'v1.4.0-beta.2')

    def test_stable_preserves_base_and_reports_existing_release(self):
        result = self.select('stable', ['v1.4.0-alpha.2'], [{'tag_name': 'v1.4.0'}])
        self.assertEqual(result['tag'], 'v1.4.0')
        self.assertFalse(result['draft'])
        self.assertTrue(result['exists'])

    def test_service_namespaces_have_independent_counters(self):
        result = self.select('alpha', ['v1.4.0-alpha.1-k2-network', 'v1.4.0-alpha.9-k2-system'],
                             namespace='k2-network')
        self.assertEqual(result['tag'], 'v1.4.0-alpha.2-k2-network')

    def test_initial_version_must_be_explicit(self):
        with self.assertRaisesRegex(ValueError, 'initial version'):
            MODULE.select('0.0.1', 'stable', [], [])
        result = MODULE.select('', 'alpha', [], [], initial='1.0.0')
        self.assertEqual(result['tag'], 'v1.0.0-alpha.1')
        with self.assertRaises(ValueError):
            self.select('stable', initial='2.0.0')

    def test_platform_major_requires_manual_selection(self):
        with self.assertRaisesRegex(ValueError, 'explicit manual'):
            MODULE.select('2.0.0', 'beta', [], [], previous='1.9.0', platform=True)
        result = MODULE.select('2.0.0', 'beta', [], [], previous='1.9.0',
                               platform=True, manual='3.0.0')
        self.assertEqual(result['tag'], 'v3.0.0-beta.1')

    def test_platform_minor_is_automatic(self):
        self.assertEqual(self.select('stable', platform=True)['tag'], 'v1.4.0')

    def test_invalid_inputs_and_backwards_versions_fail(self):
        for kwargs in ({'namespace': '../unsafe'}, {'manual': '2.0.0'},
                       {'namespace': 'foo\nbar'}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.select('stable', **kwargs)
        with self.assertRaises(ValueError):
            MODULE.select('1.2.0', 'stable', [], [], previous='1.3.0')
        with self.assertRaises(ValueError):
            self.select('rc')
        with self.assertRaises(ValueError):
            MODULE.select('v1.4.0', 'stable', [], [], previous='1.3.0')

    def test_malformed_candidate_tags_do_not_affect_numbering(self):
        result = self.select('alpha', ['v1.4.0-alpha.01', 'v1.4.0-alpha.x', 'v1.4.0-alpha.1junk'])
        self.assertEqual(result['tag'], 'v1.4.0-alpha.1')

    def test_fork_initial_seed_ignores_upstream_tags_but_reserves_own_legacy_releases(self):
        result = MODULE.select('', 'alpha', ['v99.0.0', 'v1.0.0-alpha.99'],
            [{'tag_name': 'v1.0.0-alpha.3'}], initial='1.0.0', tag_prefix='k2-v')
        self.assertEqual(result['tag'], 'k2-v1.0.0-alpha.4')
        self.assertEqual(result['version'], '1.0.0-alpha.4')
        self.assertEqual(MODULE.select('', 'stable', ['v99.0.0'], [],
            initial='1.0.0', tag_prefix='k2-v')['tag'], 'k2-v1.0.0')

    def test_prefix_default_and_namespace_counters_stay_independent(self):
        self.assertEqual(self.select('alpha', tag_prefix='k2-v', namespace='k2-network')['tag'],
                         'k2-v1.4.0-alpha.1-k2-network')
        with self.assertRaises(ValueError): self.select('stable', tag_prefix='../v')

    def test_owner_major_overrides_native_minor_or_patch(self):
        for native in ('1.0.1', '1.1.0'):
            result = MODULE.select(native, 'alpha', [], [], previous='1.0.0', platform=True, manual='2.0.0')
            self.assertEqual(result['tag'], 'v2.0.0-alpha.1')

    def test_owner_major_before_first_stable_and_persisted_plan_crosses_channels(self):
        self.assertEqual(MODULE.select('', 'alpha', [], [], platform=True, manual='2.0.0')['tag'], 'v2.0.0-alpha.1')
        result = MODULE.select('0.0.1', 'alpha', [], [], initial='0.1.0', platform=True, manual='2.0.0')
        self.assertEqual(result['tag'], 'v2.0.0-alpha.1')
        for channel in ('alpha', 'beta', 'stable'):
            continued = MODULE.select('0.0.1', channel, ['v2.0.0-alpha.1'], [], initial='0.1.0',
                                      platform=True, planned='2.0.0')
            self.assertEqual(continued['base-version'], '2.0.0')
        self.assertEqual(MODULE.select('1.1.0', 'beta', [], [], previous='1.0.0', platform=True,
                                      planned='2.0.0')['tag'], 'v2.0.0-beta.1')

    def test_native_semver_resumes_after_approved_major_becomes_stable(self):
        self.assertEqual(MODULE.select('2.0.1', 'alpha', [], [], previous='2.0.0',
                                      platform=True, planned='2.0.0')['tag'], 'v2.0.1-alpha.1')
        with self.assertRaisesRegex(ValueError, 'explicit manual'):
            MODULE.select('3.0.0', 'alpha', [], [], previous='2.0.0', platform=True, planned='2.0.0')
        with self.assertRaises(ValueError):
            MODULE.select('1.1.0', 'alpha', [], [], previous='1.0.0', platform=True, manual='1.9.0')
