"""Check version conversion, requirement resolution, and service payloads."""
import json

import importlib.util
from pathlib import Path
import tarfile
import subprocess
import os
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/build_feed.py"
SPEC = importlib.util.spec_from_file_location("feed", SCRIPT)
FEED = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(FEED)


class FeedTests(unittest.TestCase):
    def test_hardware_bus_binary_and_service_packages_are_independent(self):
        import tomllib
        root = SCRIPT.parents[1]
        projects = tomllib.loads((root / "config/projects.toml").read_text())["projects"]
        layouts = tomllib.loads((root / "config/package-layouts.toml").read_text())["packages"]
        defaults = tomllib.loads((root / "config/dependencies/defaults.toml").read_text())["requires"]
        service = projects["k2-unlocked-platform-services"]
        self.assertIn("k2-hardware-bus", service["services"])
        self.assertEqual(service["service_architectures"]["k2-hardware-bus"], "noarch")
        self.assertEqual(projects["k2-unlocked-hardware-bus"]["architecture"], "armv7")
        self.assertEqual(layouts["k2-unlocked-hardware-bus"]["files"], {
            "k2-hardware-bus": "/usr/sbin/k2-hardware-bus",
            "LICENSE": "/usr/share/licenses/k2-unlocked-hardware-bus/LICENSE",
        })
        self.assertEqual(layouts["k2-hardware-bus"]["files"], {
            "k2-hardware-bus.init": "/etc/init.d/k2-hardware-bus",
            "recovery-v1.conf": "/etc/k2-unlocked/hardware-bus/recovery-v1.conf",
            "readiness-v1.conf": "/etc/k2-unlocked/hardware-bus/readiness-v1.conf",
        })
        packages = {"k2-unlocked-hardware-bus", "k2-hardware-bus", "k2-unlocked-klipper",
                    "k2-application-settings", "k2-system", "k2-data-layout", "k2-unlocked-config"}
        resolved = FEED.resolve_dependencies(defaults, packages, [], None, None, None)
        self.assertEqual(resolved["k2-hardware-bus"], ["k2-application-settings"])
        self.assertEqual(resolved["k2-unlocked-hardware-bus"], ["k2-hardware-bus"])
        self.assertEqual(resolved["k2-unlocked-klipper"], ["k2-application-settings", "k2-unlocked-config", "k2-unlocked-hardware-bus"])
        self.assertEqual(FEED.dependency_groups(resolved), [])
        for name in ("k2-unlocked-hardware-bus", "k2-hardware-bus", "k2-unlocked-klipper"):
            self.assertTrue(layouts[name]["reboot_required"])
            self.assertNotIn("restart_services", layouts[name])
        pair = {"k2-unlocked-hardware-bus": {}, "k2-hardware-bus": {}, "k2-unlocked-config": {}}
        first = FEED.transport_activation_layouts(layouts, pair)
        self.assertTrue(first["k2-unlocked-config"]["reboot_required"])
        self.assertNotIn("restart_services", first["k2-unlocked-config"])
        self.assertEqual(first["k2-unlocked-config"]["settings_scope"], "printer")
        self.assertEqual(layouts["k2-unlocked-config"]["restart_services"], ["k2-klipper"])
        self.assertIs(FEED.transport_activation_layouts(layouts, {}), layouts)
        self.assertIs(FEED.transport_activation_layouts(layouts, {"k2-unlocked-config": {}}), layouts)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = root / "payload"
            payload.mkdir()
            settings = first["k2-unlocked-config"]
            FEED.restart_hook(root, "k2-unlocked-config", "1.0.0-r0", payload,
                              settings.get("restart_services", []),
                              settings_scope=settings["settings_scope"])
            hook = (root / "restart-hooks/k2-unlocked-config").read_text()
            self.assertIn("k2-application-settings -scope printer || exit", hook)
            self.assertNotIn("rc-service", hook)
        with self.assertRaisesRegex(ValueError, "k2-unlocked-hardware-bus"):
            FEED.resolve_dependencies(defaults, packages - {"k2-unlocked-hardware-bus"}, [], None, None, None)

    def test_historical_smoke_allows_only_complete_bus_absence(self):
        defaults = {"k2-unlocked-klipper": ["k2-application-settings", "k2-unlocked-config",
                                            "k2-unlocked-hardware-bus"]}
        historical = {"k2-unlocked-klipper": {}, "k2-application-settings": {},
                      "k2-unlocked-config": {}}
        selected = FEED.smoke_dependency_defaults(defaults, historical, test_only=True)
        self.assertEqual(selected["k2-unlocked-klipper"],
                         ["k2-application-settings", "k2-unlocked-config"])
        self.assertIs(FEED.smoke_dependency_defaults(defaults, historical, test_only=False), defaults)
        for name in ("k2-unlocked-hardware-bus", "k2-hardware-bus"):
            self.assertIs(FEED.smoke_dependency_defaults(defaults, dict(historical, **{name:{}}),
                                                        test_only=True), defaults)

    def test_camera_and_bridge_own_settings_without_direct_printer_config_dependency(self):
        import tomllib
        root = SCRIPT.parents[1]
        layouts = tomllib.loads((root / "config/package-layouts.toml").read_text())["packages"]
        defaults = tomllib.loads((root / "config/dependencies/defaults.toml").read_text())["requires"]
        packages = {"k2-unlocked-camera", "k2-unlocked-creality-bridge", "k2-unlocked-moonraker",
                    "k2-unlocked-klipper", "k2-unlocked-hardware-bus", "k2-hardware-bus",
                    "k2-unlocked-config", "k2-application-settings", "k2-system", "k2-data-layout"}
        resolved = FEED.resolve_dependencies(defaults, packages, [], None, None, None)
        self.assertEqual(resolved["k2-unlocked-camera"], ["k2-application-settings"])
        self.assertEqual(resolved["k2-unlocked-creality-bridge"],
                         ["k2-application-settings", "k2-unlocked-moonraker"])
        self.assertIn("k2-unlocked-config", resolved["k2-unlocked-moonraker"])
        for name, scope in (("k2-unlocked-camera", "camera"),
                            ("k2-unlocked-creality-bridge", "creality-bridge")):
            self.assertEqual(layouts[name]["settings_scope"], scope)
            self.assertIn("k2-unlocked-config", layouts[name]["replaces"])
        self.assertEqual(layouts["k2-unlocked-camera"]["settings_models"],
                         {"camera/{model}.cfg": "k2-unlocked-services/camera.cfg"})
        self.assertEqual(layouts["k2-unlocked-creality-bridge"]["settings_targets"],
                         {"creality-bridge/creality-bridge.cfg": "k2-unlocked-services/creality-bridge.cfg"})

    def test_native_timelapse_service(self):
        import tomllib
        config = SCRIPT.parents[1] / 'config'
        projects = tomllib.loads((config / 'projects.toml').read_text())['projects']
        services = projects['k2-unlocked-platform-services']
        self.assertIn('k2-timelapse', services['services'])
        self.assertIn('k2-timelapse', services['historical_optional_services'])
        layouts = tomllib.loads((config / 'package-layouts.toml').read_text())['packages']
        self.assertEqual(layouts['k2-timelapse']['files'], {
            'k2-timelapse': '/usr/sbin/k2-timelapse',
            'k2-timelapse.init': '/etc/init.d/k2-timelapse',
            'timelapse.cfg': '/etc/k2-unlocked/defaults/timelapse/timelapse.cfg',
        })
        with tempfile.TemporaryDirectory() as tmp:
            payload = Path(tmp)
            defaults = payload / 'etc/k2-unlocked/defaults'
            (defaults / 'timelapse').mkdir(parents=True)
            (defaults / 'timelapse/timelapse.cfg').write_text('[timelapse]\n')
            FEED.write_settings_manifest(payload, layouts['k2-timelapse'])
            self.assertEqual(json.loads((defaults / 'manifests/timelapse.json').read_text()), [
                {'source': 'timelapse/timelapse.cfg', 'target': 'k2-unlocked-services/timelapse.cfg'},
            ])
        deps = tomllib.loads((config / 'dependencies/defaults.toml').read_text())['requires']
        self.assertCountEqual(deps['k2-timelapse'], [
            'k2-system', 'k2-application-settings', 'k2-unlocked-camera', 'k2-unlocked-moonraker',
        ])

    def test_print_watch_layout_installs_runner_without_model(self):
        import tomllib
        root = SCRIPT.parents[1]
        projects = tomllib.loads((root / 'config/projects.toml').read_text())['projects']
        layouts = tomllib.loads((root / 'config/package-layouts.toml').read_text())['packages']
        self.assertIn('k2-print-watch', projects['k2-unlocked-platform-services']['services'])
        self.assertIn('k2-print-watch', projects['k2-unlocked-platform-services']['historical_optional_services'])
        files = layouts['k2-print-watch']['files']
        self.assertEqual(files['runner'], '/usr/lib/k2-unlocked/print-watch/runner')
        self.assertEqual(files['print-watch.cfg'], '/etc/k2-unlocked/defaults/print-watch/print-watch.cfg')
        self.assertEqual(files['k2-print-watch.init'], '/etc/init.d/k2-print-watch')
        self.assertFalse(any(path.endswith(('.pt', '.bin', '.param')) for path in files))

    def test_print_watch_payloads_accept_nv12_only_and_preserve_legacy_notice(self):
        import io
        import tomllib
        layout = tomllib.loads((SCRIPT.parents[1] / 'config/package-layouts.toml').read_text())['packages']['k2-print-watch']
        names = ['k2-print-watch', 'k2-print-watch.init', 'print-watch.cfg', 'runner', 'ncnn-LICENSE.txt']
        for legacy_jpeg in (False, True):
            with self.subTest(legacy_jpeg=legacy_jpeg), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                archive = root / 'service.tar.gz'
                with tarfile.open(archive, 'w:gz') as stream:
                    for name in names + (['libjpeg-turbo-LICENSE.md'] if legacy_jpeg else []):
                        data = ('fixture ' + name).encode()
                        member = tarfile.TarInfo(name)
                        member.size = len(data)
                        stream.addfile(member, io.BytesIO(data))
                payload = root / 'payload'
                FEED.install_payload(archive, payload, layout)
                notices = payload / 'usr/share/licenses/k2-print-watch'
                self.assertTrue((notices / 'ncnn-LICENSE.txt').is_file())
                self.assertEqual((notices / 'libjpeg-turbo-LICENSE.md').is_file(), legacy_jpeg)
                self.assertTrue((payload / 'usr/lib/k2-unlocked/print-watch/runner').is_file())

    def test_print_watch_requires_both_models(self):
        import tomllib
        path = SCRIPT.parents[1] / "config/dependencies/defaults.toml"
        defaults = tomllib.loads(path.read_text())["requires"]
        models = {"k2-print-watch-model-bed-debris", "k2-print-watch-model-failed-print"}
        packages = {"k2-print-watch", "k2-application-settings", "k2-system", "k2-data-layout"} | models
        resolved = FEED.resolve_dependencies(defaults, packages, [], None, None, None)
        self.assertCountEqual(resolved["k2-print-watch"], models | {"k2-application-settings"})
        for missing in models:
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, missing):
                FEED.resolve_dependencies(defaults, packages - {missing}, [], None, None, None)

    def test_print_watch_models_have_independent_packages(self):
        import tomllib
        root = SCRIPT.parents[1] / 'config'
        layouts = tomllib.loads((root / 'package-layouts.toml').read_text())['packages']
        projects = tomllib.loads((root / 'projects.toml').read_text())['projects']
        bed = projects['k2-unlocked-print-watch']
        failed = projects['k2-unlocked-print-watch-failed-print']
        self.assertEqual(bed['repository'], failed['repository'])
        self.assertEqual(bed['license'], 'CC-BY-NC-SA-4.0')
        self.assertIn('AGPL-3.0-only', failed['license'])
        self.assertNotIn('CC-BY', failed['license'])
        for model, project in [('bed-debris', bed), ('failed-print', failed)]:
            self.assertEqual(project['package'], 'k2-print-watch-model-' + model)
            self.assertEqual(project['tag_prefix'], model + '-v')
            files = layouts[project['package']]['files']
            for suffix in ('param', 'bin'):
                filename = model + '.' + suffix
                self.assertEqual(files[filename], '/usr/share/k2-unlocked/print-watch/' + filename)
            self.assertEqual(files['model-manifest.json'],
                             '/usr/share/k2-unlocked/print-watch/' + model + '-manifest.json')
        self.assertFalse(set(layouts[bed['package']]['files'].values()) & set(files.values()))
        for notice in ('AGPL-3.0.txt', 'APACHE-2.0.txt', 'LICENSE.md', 'THIRD_PARTY_NOTICES.md'):
            self.assertEqual(files['licenses/' + notice],
                             '/usr/share/licenses/k2-print-watch-model-failed-print/' + notice)

    def test_network_packages_are_reboot_only_and_system_restart_stays_allowed(self):
        import tomllib
        layouts = tomllib.loads((SCRIPT.parents[1] / 'config/package-layouts.toml').read_text())['packages']
        FEED.validate_update_policy(layouts)
        self.assertTrue(layouts['k2-network']['reboot_required'])
        self.assertFalse(layouts['k2-network'].get('restart_services'))
        self.assertEqual(layouts['k2-system']['restart_services'], ['k2-system'])

    def test_packaging_rejects_network_restarts_and_conflicting_reboot_policy(self):
        with self.assertRaisesRegex(ValueError, 'reboot_required'):
            FEED.validate_update_policy({'k2-network': {}})
        for services, reboot in ((['networking'], False), (['k2-network'], False),
                                 (['k2-dev-wifi'], False), (['k2-system'], True)):
            with self.subTest(services=services, reboot=reboot), self.assertRaises(ValueError):
                FEED.validate_update_policy({'fixture': {'restart_services': services,
                                                        'reboot_required': reboot}})

    def test_prior_platform_diagnostics_separate_missing_and_changed_roots(self):
        prior = {"2.0.1": "a" * 64, "2.0.2": "b" * 64}
        FEED.verify_platform_bases(prior, {**prior, "2.0.3": "c" * 64})
        with self.assertRaises(ValueError) as error:
            FEED.verify_platform_bases(prior, {"2.0.2": "c" * 64})
        self.assertIn("Platform 2.0.1 is missing", str(error.exception))
        self.assertIn("expected " + "a" * 64, str(error.exception))
        self.assertIn("Platform 2.0.2 rootfs SHA-256 changed", str(error.exception))
        self.assertIn("expected " + "b" * 64 + ", actual " + "c" * 64, str(error.exception))

    def test_selects_explicit_alpha_without_adding_unqualified_older_alphas(self):
        def release(tag, prerelease):
            return {"tag_name": tag, "draft": False, "prerelease": prerelease,
                    "assets": [{"name": "rootfs.tar"}]}
        old = release("v0.1.0-alpha.1", True)
        selected = release("v0.1.0-alpha.2", True)
        stable = release("v0.0.1", False)
        self.assertEqual(FEED.compatible_platforms([old, selected, stable], "0.1.0-alpha.2", selected),
                         {"0.0.1": stable, "0.1.0-alpha.2": selected})
        self.assertEqual(FEED.compatible_platforms([old, selected, stable], "0.1.0-alpha.2", selected,
                                                   {"0.1.0-alpha.1": "validated-checksum"}),
                         {"0.0.1": stable, "0.1.0-alpha.1": old, "0.1.0-alpha.2": selected})

    def test_published_alpha_platform_can_start_production_build(self):
        alpha = {"tag_name": "v0.1.0-alpha.1", "draft": False, "prerelease": True,
                 "published_at": "2026-12-07", "assets": [{"name": "rootfs.tar"}]}
        with tempfile.TemporaryDirectory() as temp:
            with (patch.object(FEED, "releases", return_value=[alpha]),
                  patch.object(FEED, "download", side_effect=RuntimeError("rootfs requested")) as download):
                with self.assertRaisesRegex(RuntimeError, "rootfs requested"):
                    FEED.build_feed("0.1.0-alpha.1", None, Path(temp) / "feed.tar.gz")
            self.assertEqual(download.call_args.args[1], alpha)
            self.assertEqual(download.call_args.args[2], "rootfs.tar")

    def test_restart_hook_is_private_and_ignores_stopped_services(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = root / "payload"
            payload.mkdir()
            args = FEED.restart_hook(root, "k2-system", "1.0.0-r1", payload, ["k2-system"])
            marker = Path("usr/share/k2-unlocked/apk-restart/k2-system")
            self.assertEqual((payload / marker / "version").read_text(), "1.0.0-r1\n")
            self.assertEqual(args[:2], ["--trigger", f"/{marker}"])
            tools = root / "bin"
            tools.mkdir()
            mock = tools / "rc-service"
            mock.write_text(
                '#!/bin/sh\n'
                '[ "$1:$2:$3" = "--ifstarted:k2-system:restart" ] || exit 2\n'
                '[ "$STARTED" = yes ] && echo restarted\n'
                'exit 0\n'
            )
            mock.chmod(0o755)
            env = dict(os.environ, PATH=str(tools), STARTED="no")
            hook = root / "restart-hooks/k2-system"
            self.assertEqual(subprocess.check_output(["/bin/sh", hook], env=env), b"")
            env["STARTED"] = "yes"
            self.assertEqual(subprocess.check_output(["/bin/sh", hook], env=env), b"restarted\n")

    def test_application_defaults_are_owned_by_component_packages(self):
        import tomllib

        packages = tomllib.loads((SCRIPT.parents[1] / "config/package-layouts.toml").read_text())["packages"]
        config = packages["k2-unlocked-config"]
        self.assertTrue(all(path == "LICENSE" or path.startswith("printer/klipper/")
                            for path in config["files"]))
        self.assertFalse(config.get("directories"))
        for component, filename in (("moonraker", "moonraker.conf"),
                                     ("touchscreen", "touchscreen.cfg"),
                                     ("creality-bridge", "creality-bridge.cfg")):
            layout = packages["k2-unlocked-" + component]
            self.assertEqual(layout["files"][filename],
                             f"/etc/k2-unlocked/defaults/{component}/{filename}")
            self.assertEqual(layout["replaces"], ["k2-unlocked-config"])
        camera = packages["k2-unlocked-camera"]
        for model in ("K2Plus", "K2Pro"):
            self.assertEqual(camera["files"][model + ".cfg"],
                             f"/etc/k2-unlocked/defaults/camera/{model}.cfg")
        self.assertEqual(camera["settings_models"],
                         {"camera/{model}.cfg": "k2-unlocked-services/camera.cfg"})
        self.assertEqual(camera["replaces"], ["k2-unlocked-config"])

    def test_camera_manifest_selects_one_model_profile(self):
        import tomllib

        layout = tomllib.loads((SCRIPT.parents[1] / "config/package-layouts.toml").read_text())[
            "packages"]["k2-unlocked-camera"]
        with tempfile.TemporaryDirectory() as temp:
            payload = Path(temp)
            defaults = payload / "etc/k2-unlocked/defaults/camera"
            defaults.mkdir(parents=True)
            for model in ("K2Plus", "K2Pro"):
                (defaults / (model + ".cfg")).write_text("[camera]\n")
            FEED.write_settings_manifest(payload, layout)
            manifest = payload / "etc/k2-unlocked/defaults/manifests/camera.json"
            self.assertEqual(json.loads(manifest.read_text()), [
                {"source": "camera/{model}.cfg", "target": "k2-unlocked-services/camera.cfg"}])
            manifest.unlink()
            (defaults / "K2Pro.cfg").unlink()
            with self.assertRaisesRegex(ValueError, "Missing model setting default"):
                FEED.write_settings_manifest(payload, layout)

    def test_scoped_lifecycle_requires_compatible_service_versions(self):
        requirements = FEED.configured_requirements({"k2-unlocked-config": {}, "k2-unlocked-fluidd": {}})
        self.assertEqual({row["provider"] for row in requirements}, {
            "k2-unlocked-platform-services/k2-application-settings",
            "k2-unlocked-platform-services/k2-data-layout",
        })
        self.assertEqual({row["consumer"] for row in requirements}, {"k2-unlocked-config"})
        self.assertEqual({row["pull_request"] for row in requirements}, {59, 70})

    def test_flat_layout_requires_updated_component_sources(self):
        rules = [{"package": "k2-unlocked-moonraker", "pull_request": 23}]
        services = {"k2-unlocked-moonraker": {
            "repository": "carmanspb/k2-unlocked-moonraker", "source_commit": "b" * 40}}
        with patch.object(FEED, "merged_commit", return_value="a" * 40):
            with self.assertRaisesRegex(ValueError, "requires source PR #23"):
                FEED.validate_required_sources(services, rules, lambda *_: False)
            FEED.validate_required_sources(services, rules, lambda *_: True)

    def test_printer_manifest_contains_both_model_selectors_and_shared_files(self):
        import tomllib

        packages = tomllib.loads((SCRIPT.parents[1] / "config/package-layouts.toml").read_text())["packages"]
        layout = packages["k2-unlocked-config"]
        with tempfile.TemporaryDirectory() as temp:
            payload = Path(temp)
            for path in layout["files"].values():
                if path.startswith("/etc/k2-unlocked/defaults/"):
                    target = payload / path.lstrip("/")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text("default")
            FEED.write_settings_manifest(payload, layout)
            manifest = payload / "etc/k2-unlocked/defaults/manifests/printer.json"
            rows = {row["source"]: row["target"] for row in json.loads(manifest.read_text())}
            self.assertEqual(rows["klipper/{model}.cfg"], "printer.cfg")
            self.assertEqual(rows["klipper/cartographer-{model}.cfg"], "cartographer.cfg")
            self.assertEqual(rows["klipper/cartographer-macros.cfg"], "cartographer-macros.cfg")
            self.assertNotIn("klipper/K2Plus.cfg", rows)
            self.assertNotIn("klipper/K2Pro.cfg", rows)
            self.assertSetEqual(set(rows.values()), {path.removeprefix("/etc/k2-unlocked/defaults/klipper/")
                for path in layout["files"].values() if path.startswith("/etc/k2-unlocked/defaults/")
                and not path.endswith(("K2Plus.cfg", "K2Pro.cfg"))}
                | {"printer.cfg", "cartographer.cfg"})

    def test_application_trigger_applies_only_its_scope_and_stops_on_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = root / "payload"
            payload.mkdir()
            tools = root / "bin"
            tools.mkdir()
            for name, script in {
                "k2-application-settings": 'echo "$1 $2"; [ "$APPLY" = yes ]',
                "rc-service": 'echo "$2"; [ "$RESTART" = yes ]',
            }.items():
                executable = tools / name
                executable.write_text("#!/bin/sh\n" + script + "\n")
                executable.chmod(0o755)
            FEED.restart_hook(root, "k2-unlocked-moonraker", "1.0-r0", payload,
                              ["k2-moonraker"], settings_scope="moonraker")
            hook = root / "restart-hooks/k2-unlocked-moonraker"
            for apply, restart, expected in (("no", "yes", ["-scope moonraker"]),
                                              ("yes", "no", ["-scope moonraker", "k2-moonraker"])):
                result = subprocess.run(["/bin/sh", hook], capture_output=True, text=True,
                                        env=dict(os.environ, PATH=str(tools), APPLY=apply, RESTART=restart))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout.splitlines(), expected)

    def test_all_packages_ship_component_identity_independent_of_revision(self):
        for apk in ("1.2.3_beta1-r0", "1.2.3_beta1-r4"):
            with self.subTest(apk=apk), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                FEED.write_component_version(root, {}, "k2-demo", "1.2.3-beta.1", apk)
                marker = root / "usr/share/k2-unlocked/versions/k2-demo.json"
                self.assertEqual(json.loads(marker.read_text()), {
                    "component_version": "1.2.3-beta.1", "apk_version": apk})
                with self.assertRaises(FileExistsError):
                    FEED.write_component_version(root, {}, "k2-demo", "1.2.3-beta.1", apk)

    @unittest.skipUnless(os.environ.get("K2_TEST_APK_TRANSACTION"), "requires Docker")
    def test_apk_revision_upgrade_refreshes_component_marker_without_base_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = "alpine:3.25"
            architecture = FEED.docker(root, image, "apk", "--print-arch")
            for apk in ("1.2.3-r0", "1.2.3-r1"):
                payload = root / apk
                FEED.write_component_version(payload, {}, "k2-demo", "1.2.3", apk)
                FEED.build_package(root, image, "k2-demo", apk, payload, [],
                                   root / f"{apk}.apk", architecture=architecture)
            FEED.docker(root, image, "sh", "-ec", """
                apk --repositories-file /dev/null --no-network info -v | sort > /tmp/base
                for apk in 1.2.3-r0 1.2.3-r1; do
                    apk --repositories-file /dev/null --allow-untrusted --no-network add "/work/$apk.apk"
                    cmp /usr/share/k2-unlocked/versions/k2-demo.json \
                        "/work/$apk/usr/share/k2-unlocked/versions/k2-demo.json"
                    apk --repositories-file /dev/null --no-network info -v | grep -v '^k2-demo-' | sort | diff /tmp/base -
                done
                apk --no-network del k2-demo
                test ! -e /usr/share/k2-unlocked/versions/k2-demo.json
            """)

    def test_config_component_version_and_activation_order(self):
        import tomllib

        config = tomllib.loads((SCRIPT.parents[1] / "config/package-layouts.toml").read_text())
        layout = config["packages"]["k2-unlocked-config"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = root / "payload"
            payload.mkdir()
            FEED.write_component_version(payload, layout, "k2-unlocked-config", "1.2.3-alpha.1", "1.2.3_alpha1-r2")
            marker = payload / "etc/k2-unlocked/defaults/config-version"
            self.assertEqual(marker.read_text(), "1.2.3_alpha1\n")
            FEED.restart_hook(root, "k2-unlocked-config", "1.2.3_alpha1-r2", payload,
                              layout["restart_services"], fail_fast=layout["restart_fail_fast"],
                              settings_scope=layout["settings_scope"])
            self.assertEqual(marker.read_text(), "1.2.3_alpha1\n")
            tools = root / "bin"
            tools.mkdir()
            mock = tools / "rc-service"
            mock.write_text('#!/bin/sh\n' 'echo "$2"\n')
            mock.chmod(0o755)
            apply = tools / "k2-application-settings"
            apply.write_text('#!/bin/sh\n' 'echo "$1 $2"\n' '[ "$APPLY" = yes ]\n')
            apply.chmod(0o755)
            hook = root / "restart-hooks/k2-unlocked-config"
            env = dict(os.environ, PATH=str(tools), APPLY="no")
            result = subprocess.run(["/bin/sh", hook], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(result.stdout.splitlines(), ["-scope printer"])
            env["APPLY"] = "yes"
            result = subprocess.run(["/bin/sh", hook], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.splitlines(), ["-scope printer", "k2-klipper"])

    @unittest.skipUnless(os.environ.get("K2_TEST_APK_TRANSACTION"), "requires Docker")
    def test_apk_payload_is_root_owned_without_changing_source_permissions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = root / "payload"
            executable = payload / "usr/sbin/k2-fixture"
            executable.parent.mkdir(parents=True)
            executable.write_text("#!/bin/sh\n")
            executable.chmod(0o755)
            data = payload / "etc/k2-fixture.conf"
            data.parent.mkdir()
            data.write_text("fixture\n")
            data.chmod(0o640)
            owner = (executable.stat().st_uid, executable.stat().st_gid)
            image = "alpine:3.24.4"
            architecture = FEED.docker(root, image, "apk", "--print-arch")
            FEED.build_package(root, image, "k2-fixture", "1.0.0-r0", payload, [],
                               root / "fixture.apk", architecture=architecture)
            self.assertEqual((executable.stat().st_uid, executable.stat().st_gid), owner)
            FEED.docker(root, image, "sh", "-ec", """
                apk --repositories-file /dev/null --no-network --allow-untrusted add /work/fixture.apk
                test "$(stat -c '%u:%g:%a' /usr/sbin/k2-fixture)" = 0:0:755
                test "$(stat -c '%u:%g:%a' /etc/k2-fixture.conf)" = 0:0:640
                test "$(stat -c '%u:%g' /etc)" = 0:0
            """)

    @unittest.skipUnless(os.environ.get("K2_TEST_APK_TRANSACTION"), "requires Docker")
    def test_mutually_dependent_apks_install_and_upgrade_together(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = "alpine:3.24.4"
            architecture = FEED.docker(root, image, "apk", "--print-arch")
            for version in ("1.0.0-r0", "1.1.0-r0"):
                folder = root / version
                folder.mkdir()
                for name, provider in (("k2-fixture-config", "k2-fixture-engine"),
                                       ("k2-fixture-engine", "k2-fixture-config")):
                    payload = root / (name + version)
                    payload.mkdir()
                    (payload / name).write_text(version)
                    FEED.build_package(root, image, name, version, payload,
                                       [f"{provider}>={version}"], folder / f"{name}-{version}.apk",
                                       architecture=architecture)
                FEED.docker(root, image, "apk", "--allow-untrusted", "mkndx", "-o",
                            f"/work/{version}/Packages.adb",
                            *(f"/work/{version}/{path.name}" for path in sorted(folder.glob("*.apk"))))
            FEED.docker(root, image, "sh", "-ec", """
                apk --repositories-file /dev/null --repository /work/1.0.0-r0/Packages.adb \
                    --allow-untrusted --no-network add k2-fixture-config
                test "$(cat /k2-fixture-config)" = 1.0.0-r0
                test "$(cat /k2-fixture-engine)" = 1.0.0-r0
                apk --repositories-file /dev/null --repository /work/1.1.0-r0/Packages.adb \
                    --allow-untrusted --no-network upgrade
                test "$(cat /k2-fixture-config)" = 1.1.0-r0
                test "$(cat /k2-fixture-engine)" = 1.1.0-r0
            """)

    @unittest.skipUnless(os.environ.get("K2_TEST_APK_TRANSACTION"), "requires Docker")
    def test_config_apk_upgrade_exposes_new_marker_before_restarting(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = "alpine:3.24.4"
            architecture = FEED.docker(root, image, "apk", "--print-arch")
            layout = {"version_file": "/etc/k2-unlocked/defaults/config-version"}
            with patch.object(FEED, "ARCH", architecture):
                for version in ("1.0.0", "1.1.0"):
                    payload = root / version
                    payload.mkdir()
                    FEED.write_component_version(payload, layout, "k2-unlocked-config", version, version + "-r0")
                    FEED.build_package(root, image, "k2-unlocked-config", version + "-r0",
                                       payload, [], root / f"config-{version}.apk",
                                       ["k2-application-settings", "k2-klipper"], fail_fast=True)
            FEED.docker(root, image, "sh", "-ec", """
                cat >/sbin/rc-service <<'EOF'
#!/bin/sh
[ ! -e /tmp/running ] && exit 0
[ "$1" = "--ifstarted" ] && [ "$3" = restart ] || exit 1
printf '%s ' "$2" >>/tmp/restarts
cat /etc/k2-unlocked/defaults/config-version >>/tmp/restarts
EOF
                chmod +x /sbin/rc-service
                apk --repositories-file /dev/null --allow-untrusted --no-network add /work/config-1.0.0.apk
                test ! -e /tmp/restarts
                touch /tmp/running
                apk --repositories-file /dev/null --allow-untrusted --no-network add /work/config-1.1.0.apk
                printf 'k2-application-settings 1.1.0\nk2-klipper 1.1.0\n' >/tmp/expected
                diff /tmp/expected /tmp/restarts
            """)

    @unittest.skipUnless(os.environ.get("K2_TEST_APK_TRANSACTION"), "requires Docker")
    def test_restart_hook_runs_after_actual_apk_upgrade(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = "alpine:3.24.4"
            architecture = FEED.docker(root, image, "apk", "--print-arch")
            with patch.object(FEED, "ARCH", architecture):
                for version in ("1.0.0-r0", "1.0.1-r0", "1.0.2-r0"):
                    payload = root / version
                    payload.mkdir()
                    FEED.build_package(root, image, "k2-demo", version, payload, [],
                                       root / f"demo-{version}.apk", ["demo"])
                payload = root / "other"
                payload.mkdir()
                (payload / "unrelated").write_text("unrelated")
                FEED.build_package(root, image, "k2-other", "1.0.0-r0", payload, [],
                                   root / "other.apk")
            FEED.docker(root, image, "sh", "-ec", """
                cat >/sbin/rc-service <<'EOF'
#!/bin/sh
[ "$1:$2:$3" = "--ifstarted:demo:restart" ] || exit 2
[ ! -e /tmp/running ] || cat /usr/share/k2-unlocked/apk-restart/k2-demo/version >>/tmp/restarts
EOF
                chmod +x /sbin/rc-service
                install() {
                    apk --repositories-file /dev/null --allow-untrusted --no-network add "$@"
                }
                install /work/demo-1.0.0-r0.apk
                test ! -e /tmp/restarts
                touch /tmp/running
                install /work/demo-1.0.1-r0.apk
                test "$(cat /tmp/restarts)" = 1.0.1-r0
                install /work/other.apk
                test "$(cat /tmp/restarts)" = 1.0.1-r0
                install --no-scripts /work/demo-1.0.2-r0.apk
                test "$(cat /tmp/restarts)" = 1.0.1-r0
            """)

    @unittest.skipUnless(os.environ.get("K2_TEST_APK_TRANSACTION"), "requires Docker")
    def test_mixed_architecture_dependency_upgrade_from_an_older_feed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = "alpine:3.24.4"
            database = root / "platform-db"
            database.mkdir()
            FEED.docker(root, image, "sh", "-ec", """
                mkdir /tmp/root
                apk --root /tmp/root --arch armv7 --initdb --repositories-file /dev/null add --no-scripts
                cp -a /tmp/root/lib /tmp/root/etc /work/platform-db/
                chown -R "$1:$2" /work/platform-db
            """, "test-root", str(os.getuid()), str(os.getgid()))
            old = root / "prior/armv7"
            new = root / "bundle/armv7"

            def candidate(folder, entries):
                folder.mkdir(parents=True)
                packages = {}
                for name, version, arch, dependencies in entries:
                    payload = root / (folder.parent.name + name)
                    payload.mkdir()
                    (payload / name).write_text(version)
                    FEED.build_package(root, image, name, version, payload, dependencies,
                                       folder / f"{name}-{version}.apk", architecture=arch)
                    packages[name] = {"version": version}
                FEED.index_and_validate(root, image, folder, packages)
                return packages

            prior = candidate(old, [
                ("k2-provider", "1.0.0-r0", "armv7", []),
                ("k2-consumer", "1.0.0-r0", "noarch", ["k2-provider>=1.0.0-r0"]),
            ])
            current = candidate(new, [
                ("k2-provider", "1.2.0-r0", "armv7", []),
                ("k2-consumer", "1.3.0-r0", "noarch", ["k2-provider>=1.2.0-r0"]),
                ("k2-config", "1.0.0-r0", "noarch", []),
            ])
            (root / "prior-names.txt").write_text(" ".join(sorted(prior)))
            FEED.index_and_validate(root, image, new, current, old)
            FEED.docker(root, image, "sh", "-ec", """
                mkdir /tmp/root
                apk --root /tmp/root --arch armv7 --initdb --repositories-file /dev/null \
                    --repository /work/bundle/armv7/Packages.adb --allow-untrusted --no-network \
                    add --no-scripts k2-consumer
                apk --root /tmp/root --arch armv7 --repositories-file /dev/null info --exists k2-provider
            """)

    def test_restart_hook_rejects_invalid_service(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                FEED.restart_hook(Path(temp), "k2-system", "1.0.0-r0", Path(temp), ["bad;command"])

    def test_nginx_inventory_is_required_for_production_but_legacy_history_is_valid(self):
        import json
        import tomllib

        projects = tomllib.loads((SCRIPT.parents[1] / "config/projects.toml").read_text())
        project = projects["projects"][FEED.SERVICES]
        name = "k2-unlocked-ngnix-config"
        repo = project["repository"]
        commit = "a" * 40
        release = {"tag_name": "v1.0.0"}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            metadata = root / "release-metadata.json"
            metadata.write_text(json.dumps({"schema_version": 1, "repository": repo,
                                            "release_tag": "v1.0.0", "commit": commit, "requires": []}))
            manifest = root / "services-manifest.json"

            def write_manifest(names):
                manifest.write_text(json.dumps({"schema_version": 1, "release_tag": "v1.0.0",
                                                "source_commit": commit,
                                                "services": {n: {} for n in names}}))
            with (patch.object(FEED, "download", side_effect=lambda *args: root / args[2]),
                  patch.object(FEED, "release_commit", return_value=commit),
                  patch.object(FEED, "contains", return_value=True)):
                old = set(project["services"]) - {name}
                write_manifest(old)
                with self.assertRaisesRegex(ValueError, "inventory differs"):
                    FEED.read_component(repo, release, root, project)
                self.assertEqual(set(FEED.read_component(repo, release, root, project, historical=True)[0]), old)
                write_manifest(project["services"])
                entries, _ = FEED.read_component(repo, release, root, project)
                self.assertEqual(entries[name]["architecture"], "noarch")

    def test_apk_versions(self):
        self.assertEqual(FEED.apk_version("0.1.0-alpha.1"), "0.1.0_alpha1")
        self.assertEqual(FEED.apk_version("v1.2.3"), "1.2.3")

    def test_named_model_resolves_within_its_repository(self):
        import tomllib
        projects = tomllib.loads((SCRIPT.parents[1] / "config/projects.toml").read_text())["projects"]
        model = "k2-print-watch-model-failed-print"
        self.assertEqual(FEED.package_name("k2-unlocked-print-watch", model, projects), model)
        with self.assertRaises(ValueError):
            FEED.package_name("k2-unlocked-camera", model, projects)

    def test_dependency_metadata_maps_model_repository_to_package(self):
        repository = "k2-unlocked-print-watch"
        model = "k2-print-watch-model-bed-debris"
        service = "k2-print-watch"
        services = {model: {"source_commit": "a" * 40}, service: {"source_commit": "b" * 40}}
        requirements = [
            {"consumer": repository, "provider": f"{FEED.SERVICES}/{service}", "pull_request": 1},
            {"consumer": f"{FEED.SERVICES}/{service}", "provider": repository, "pull_request": 2},
        ]
        with patch.object(FEED, "merged_commit", return_value="c" * 40):
            result = FEED.resolve_dependencies(
                {}, services, requirements, None, lambda *_: "1.0.0-r0", None,
                contains_source=lambda *_: True, projects={repository: {"package": model}},
            )
        self.assertEqual(result, {model: [f"{service}>=1.0.0-r0"], service: [f"{model}>=1.0.0-r0"]})

    def test_requirements_use_strongest_minimum(self):
        services = {
            "k2-system": {"source_commit": "a" * 40},
            "k2-network": {"source_commit": "b" * 40},
        }
        requirements = [{
            "consumer": f"{FEED.SERVICES}/k2-network",
            "provider": f"{FEED.SERVICES}/k2-system",
            "pull_request": number,
        } for number in (1, 2)]
        with patch.object(FEED, "merged_commit", side_effect=["c" * 40, "d" * 40]), patch.object(
            FEED, "contains", return_value=True
        ):
            result = FEED.resolve_dependencies(
                {"k2-network": ["k2-system"]}, services, requirements, "e" * 40,
                lambda _, commit: "1.0.0-r0" if commit.startswith("c") else "1.1.0-r0",
                lambda left, right: ">" if left > right else "<",
            )
        self.assertEqual(result["k2-network"], ["k2-system>=1.1.0-r0"])

    def test_corrected_service_dependency_supersedes_stale_collection_entry(self):
        consumer = 'k2-unlocked-touchscreen'
        provider = 'k2-system'
        stale = {'consumer': consumer, 'provider': FEED.SERVICES, 'pull_request': 65}
        corrected = {**stale, 'provider': FEED.SERVICES + '/' + provider}
        services = {consumer: {'source_commit': 'a' * 40}, provider: {'source_commit': 'b' * 40}}
        with patch.object(FEED, 'merged_commit', return_value='c' * 40), \
                patch.object(FEED, 'contains', return_value=True) as contains:
            result = FEED.resolve_dependencies({}, services, [stale, corrected], 'd' * 40,
                                               lambda *_: '1.0.1_alpha1-r0', lambda *_: '=')
            self.assertEqual(result[consumer], ['k2-system>=1.0.1_alpha1-r0'])
            contains.assert_called_once_with('carmanspb/' + FEED.SERVICES, 'c' * 40, 'b' * 40)
            for wrong in ({**corrected, 'pull_request': 66},
                          {**corrected, 'consumer': 'k2-unlocked-camera'}):
                with self.assertRaisesRegex(ValueError, 'must name a service'):
                    FEED.resolve_dependencies({}, services, [stale, wrong], 'd' * 40, None, None)
        with patch.object(FEED, 'merged_commit', return_value='c' * 40), \
                patch.object(FEED, 'contains', return_value=False):
            with self.assertRaisesRegex(ValueError, 'requires missing service change'):
                FEED.resolve_dependencies({}, services, [stale, corrected], 'd' * 40, None, None)

    def test_cross_project_dependencies(self):
        consumer = "k2-unlocked-fluidd"
        provider = "k2-unlocked-moonraker"
        entries = {consumer: {"source_commit": "a" * 40}, provider: {"source_commit": "b" * 40}}
        requirements = [{"consumer": consumer, "provider": provider, "pull_request": 123}]
        with patch.object(FEED, "merged_commit", return_value="c" * 40), patch.object(
            FEED, "contains", return_value=True
        ):
            result = FEED.resolve_dependencies(
                {consumer: [provider]}, entries, requirements, "e" * 40,
                lambda _, commit: "1.1.0-r0", lambda left, right: "=",
            )
        self.assertEqual(result[consumer], [f"{provider}>=1.1.0-r0"])

    def test_legacy_feed_prerequisite_is_verified_but_not_an_apk_dependency(self):
        consumer = "k2-unlocked-config"
        requirement = {"consumer": consumer, "provider": "k2-unlocked-package-feed", "pull_request": 59}
        with patch.object(FEED, "merged_commit", return_value="c" * 40) as merged, \
                patch.object(FEED, "run", return_value="d" * 40), \
                patch.object(FEED, "contains", return_value=True) as contains:
            result = FEED.resolve_dependencies({}, {consumer: {}}, [requirement], None, None, None)
        self.assertEqual(result, {consumer: []})
        merged.assert_called_once_with("carmanspb/k2-unlocked-package-feed", 59)
        contains.assert_called_once_with("carmanspb/k2-unlocked-package-feed", "c" * 40, "d" * 40)

    def test_unmet_feed_prerequisite_fails_closed(self):
        consumer = "k2-unlocked-config"
        requirement = {"consumer": consumer, "provider": "k2-unlocked-package-feed", "pull_request": 59}
        with patch.object(FEED, "merged_commit", return_value="c" * 40), \
                patch.object(FEED, "run", return_value="d" * 40), \
                patch.object(FEED, "contains", return_value=False):
            with self.assertRaisesRegex(ValueError, "requires Package Feed"):
                FEED.resolve_dependencies({}, {consumer: {}}, [requirement], None, None, None)

    def test_component_requirement_rejects_absent_provider(self):
        consumer = "k2-unlocked-fluidd"
        requirement = {"consumer": consumer, "provider": "k2-unlocked-moonraker", "pull_request": 123}
        with patch.object(FEED, "merged_commit", return_value="c" * 40):
            with self.assertRaisesRegex(ValueError, "Required provider is absent"):
                FEED.resolve_dependencies({}, {consumer: {}}, [requirement], None, None, None)

    def test_rejects_unmet_platform_requirement(self):
        requirement = {"consumer": f"{FEED.SERVICES}/k2-system",
                       "provider": FEED.PLATFORM, "pull_request": 1}
        with patch.object(FEED, "merged_commit", return_value="a" * 40), patch.object(
            FEED, "contains", return_value=False
        ):
            with self.assertRaisesRegex(ValueError, "requires Platform"):
                FEED.resolve_dependencies({}, {"k2-system": {}}, [requirement], "b" * 40,
                                          None, None)

    def test_rejects_unsafe_payload(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "payload.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                member = tarfile.TarInfo("../escape")
                stream.addfile(member)
            with self.assertRaises(ValueError):
                FEED.install_payload(archive, root / "output", {})

    def test_maps_flat_files_and_directory_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            (source / "dist/assets").mkdir(parents=True)
            (source / "dist/index.html").write_text("index")
            (source / "dist/assets/app.js").write_text("javascript")
            (source / "service").write_text("binary")
            (source / "service").chmod(0o755)
            archive = root / "payload.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                stream.add(source, arcname=".")
            output = root / "output"
            FEED.install_payload(archive, output, {
                "files": {"service": "/usr/sbin/service"},
                "directories": {"dist": "/var/www/application"},
            })
            self.assertEqual((output / "usr/sbin/service").stat().st_mode & 0o777, 0o755)
            self.assertEqual((output / "var/www/application/assets/app.js").read_text(), "javascript")
            self.assertEqual((output / "var/www/application/index.html").read_text(), "index")

    def test_optional_files_do_not_relax_required_or_unmapped_payload_checks(self):
        cases = [({'files': {'required': '/required'}, 'optional_files': {'notice': '/notice'}},
                  'Missing mapped payload'),
                 ({'optional_files': {'notice': '/notice'}}, 'Unmapped payload files'),
                 ({'files': {'service': '/service'}, 'optional_files': {'../notice': '/notice'}},
                  'Invalid installation mapping')]
        for layout, error in cases:
            with self.subTest(error=error), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / 'service'
                source.write_bytes(b'fixture')
                archive = root / 'payload.tar.gz'
                with tarfile.open(archive, 'w:gz') as stream:
                    stream.add(source, arcname='service')
                with self.assertRaisesRegex(ValueError, error):
                    FEED.install_payload(archive, root / 'output', layout)

    def test_installed_rootfs_paths_are_not_implicit_sources(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source"
            (source / "usr/sbin").mkdir(parents=True)
            (source / "usr/sbin/service").write_text("binary")
            archive = root / "payload.tar.gz"
            with tarfile.open(archive, "w:gz") as stream:
                stream.add(source, arcname=".")
            with self.assertRaisesRegex(ValueError, "Missing mapped payload"):
                FEED.install_payload(archive, root / "output", {
                    "files": {"service": "/usr/sbin/service"},
                })

    def test_test_only_records_unvalidated_platform_requirement(self):
        requirement = {"consumer": f"{FEED.SERVICES}/k2-system",
                       "provider": FEED.PLATFORM, "pull_request": 1}
        pending = []
        with patch.object(FEED, "merged_commit", return_value="a" * 40):
            result = FEED.resolve_dependencies({}, {"k2-system": {}}, [requirement], None,
                                               None, None, unresolved_platform=pending)
        self.assertEqual(result, {"k2-system": []})
        self.assertEqual(pending, [requirement])


class RetainedServiceTransportTests(unittest.TestCase):
    def setUp(self):
        self.repo = f"{FEED.OWNER}/{FEED.SERVICES}"
        self.service = {"release_tag": "v4.0.1", "source_commit": "a" * 40,
                        "asset": "k2-bootsplash-v4.0.1-linux-armv7.tar.gz", "sha256": "b" * 64}
        self.aggregate = {"tag_name": "v4.2.1", "assets": [{"name": self.service["asset"]}]}

    def test_retained_original_source_uses_selected_aggregate_bytes(self):
        with (patch.object(FEED, "release_commit", side_effect=["a" * 40, "c" * 40]),
              patch.object(FEED, "contains", return_value=True) as contains,
              patch.object(FEED, "published", return_value=self.aggregate) as published,
              patch.object(FEED, "download", return_value=Path("payload")) as download):
            result = FEED.published_payload(self.repo, self.service, Path("target"), "v4.2.1")
        self.assertEqual(result, Path("payload"))
        published.assert_called_once_with(self.repo, "v4.2.1")
        contains.assert_called_once_with(self.repo, "a" * 40, "c" * 40)
        download.assert_called_once_with(self.repo, self.aggregate, self.service["asset"],
                                         Path("target"), self.service["sha256"])

    def test_original_tag_and_containing_history_are_required(self):
        with (patch.object(FEED, "release_commit", return_value="d" * 40),
              patch.object(FEED, "published") as published, self.assertRaisesRegex(ValueError, "original Git tag")):
            FEED.published_payload(self.repo, self.service, Path("target"), "v4.2.1")
        published.assert_not_called()
        with (patch.object(FEED, "release_commit", side_effect=["a" * 40, "c" * 40]),
              patch.object(FEED, "contains", return_value=False),
              patch.object(FEED, "published", return_value=self.aggregate),
              patch.object(FEED, "download") as download,
              self.assertRaisesRegex(ValueError, "selected aggregate history")):
            FEED.published_payload(self.repo, self.service, Path("target"), "v4.2.1")
        download.assert_not_called()

    def test_wrong_aggregate_payload_checksum_fails_without_origin_fallback(self):
        with (patch.object(FEED, "release_commit", side_effect=["a" * 40, "c" * 40]),
              patch.object(FEED, "contains", return_value=True),
              patch.object(FEED, "published", return_value=self.aggregate) as published,
              patch.object(FEED, "download", side_effect=ValueError("Manifest checksum mismatch"))):
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                FEED.published_payload(self.repo, self.service, Path("target"), "v4.2.1")
        published.assert_called_once_with(self.repo, "v4.2.1")

    def test_missing_aggregate_asset_retains_original_release_transport(self):
        self.aggregate["assets"] = []
        origin = {"tag_name": "v4.0.1"}
        with (patch.object(FEED, "release_commit", side_effect=["a" * 40, "c" * 40]),
              patch.object(FEED, "contains", return_value=True),
              patch.object(FEED, "published", side_effect=[self.aggregate, origin]),
              patch.object(FEED, "download", return_value=Path("payload")) as download):
            FEED.published_payload(self.repo, self.service, Path("target"), "v4.2.1")
        download.assert_called_once_with(self.repo, origin, self.service["asset"], Path("target"),
                                         self.service["sha256"])
