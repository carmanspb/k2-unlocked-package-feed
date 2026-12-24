"""Keep APK identities stable across orchestration-only changes."""

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from recipe_fingerprints import Recipe, reusable

SOURCE = (ROOT / 'scripts/build_feed.py').read_bytes()


class RecipeFingerprintTests(unittest.TestCase):
    def test_dependency_resolver_change_does_not_change_any_recipe(self):
        original = Recipe(SOURCE)
        changed = Recipe(SOURCE.replace(b'Platform Services dependencies must name a service',
                                        b'Platform Services dependencies must identify a package'))
        self.assertNotEqual(original.digest, changed.digest)
        for layout in ({}, {'restart_services': ['k2-system']}, {'settings_scope': 'printer'}):
            self.assertEqual(original.fingerprint(layout), changed.fingerprint(layout))

    def test_restart_recipe_change_affects_only_packages_that_use_it(self):
        original = Recipe(SOURCE)
        changed = Recipe(SOURCE.replace(b'rc-service --ifstarted {service} restart',
                                        b'rc-service --ifstarted {service} stop'))
        self.assertEqual(original.fingerprint({}), changed.fingerprint({}))
        layout = {'restart_services': ['k2-system']}
        self.assertNotEqual(original.fingerprint(layout), changed.fingerprint(layout))

    def test_component_metadata_is_part_of_every_recipe(self):
        changed = Recipe(SOURCE.replace(b'"component_version": component_version',
                                        b'"release_version": component_version'))
        self.assertNotEqual(Recipe(SOURCE).fingerprint({}), changed.fingerprint({}))

    def test_settings_change_affects_only_packages_with_settings_scope(self):
        original = Recipe(SOURCE)
        changed = Recipe(SOURCE.replace(b'indent=2)', b'indent=4)', 1))
        self.assertEqual(original.fingerprint({}), changed.fingerprint({}))
        self.assertNotEqual(original.fingerprint({'settings_scope': 'printer'}),
                            changed.fingerprint({'settings_scope': 'printer'}))

    def test_packaging_call_options_are_tracked(self):
        original = Recipe(SOURCE)
        changed = Recipe(SOURCE.replace(b'fail_fast=layouts[name].get("restart_fail_fast", True)',
                                        b'fail_fast=layouts[name].get("restart_fail_fast", False)'))
        self.assertNotEqual(original.fingerprint({}), changed.fingerprint({}))

    def test_legacy_migration_requires_exact_script_and_equivalent_recipe(self):
        old = Recipe(SOURCE)
        current = Recipe(SOURCE + b'\n# unrelated CI comment\n')
        layout = {'restart_services': ['k2-system']}
        inputs = {'source_sha256': 'a' * 64, 'layout': layout, 'recipe': current.fingerprint(layout)}
        prior = {'inputs': {**inputs, 'recipe': old.digest}}
        self.assertTrue(reusable(prior, inputs, current, old))
        self.assertFalse(reusable(prior, inputs, current))
        self.assertFalse(reusable(prior, inputs, current, Recipe(SOURCE + b'\n# different\n')))
        self.assertFalse(reusable(prior, {**inputs, 'source_sha256': 'b' * 64}, current, old))
        altered = Recipe(SOURCE.replace(b'rc-service --ifstarted {service} restart',
                                       b'rc-service --ifstarted {service} stop'))
        self.assertFalse(reusable(prior, {**inputs, 'recipe': altered.fingerprint(layout)}, altered, old))
