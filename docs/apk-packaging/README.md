# APK packaging

This guide is for developers who add or change packages in K2 Unlocked.
Package Feed turns verified component release payloads into Alpine APK v3
packages, resolves their dependencies, validates installation, and signs the
complete APK repository.

For a release rather than a packaging change, use the centralized
[K2 Unlocked release orchestration guide](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/release-orchestration/release.md).

## Package sources and configuration

Component repositories own the source code, compiled or packaged payloads,
licenses, and service definitions. Package Feed owns the APK layout and
dependency rules. Configure packages in these files:

| File | Purpose |
| --- | --- |
| [projects.toml](../../config/projects.toml) | Repository, package name, architecture, license, K2 tag prefix, and independently versioned Platform Services inventory. |
| [package-layouts.toml](../../config/package-layouts.toml) | Maps files and directories in component payload archives to installation paths; records settings, replacements and restart behavior. |
| [dependencies/defaults.toml](../../config/dependencies/defaults.toml) | Unconditional runtime dependencies and shared required provider changes. |

The `packages/` directory is not a store of checked-in, prebuilt APKs.
Builds use the exact verified source release or CI artifact selected for
the release. Platform provides the supported Alpine base, kernel and APK
database for validation. Platform itself is not packaged as an application APK.

Platform Services supplies a collection of independently versioned service
payloads, each mapped to its own APK. The other component repositories
normally supply one APK each. Fluidd, Mainsail, Config, and the Platform
Services NGINX configuration use `noarch`; the other configured packages use
`armv7`. The repository index contains both kinds of package.

## Structure an APK

A component provides a release payload archive and its source metadata.
The archive is not yet an APK. Package Feed maps each input file to its
installed path, generates the package metadata, then builds the APK with
`apk mkpkg` using the pinned Alpine builder.

For example, the Camera payload uses the following layout:

```toml
[packages.k2-unlocked-camera]
settings_scope = "camera"
settings_models = { "camera/{model}.cfg" = "k2-unlocked-services/camera.cfg" }
replaces = ["k2-unlocked-config"]
restart_services = ["k2-camera"]

[packages.k2-unlocked-camera.files]
"K2Plus.cfg" = "/etc/k2-unlocked/defaults/camera/K2Plus.cfg"
"K2Pro.cfg" = "/etc/k2-unlocked/defaults/camera/K2Pro.cfg"
"k2-camera.init" = "/etc/init.d/k2-camera"

[packages.k2-unlocked-camera.directories]
"runtime" = "/usr/lib/k2-unlocked/camera"
"licenses" = "/usr/share/licenses/k2-unlocked-camera"
```

The source names are relative to the payload archive. The destination
names are absolute paths on the printer. Directory mappings copy the
contents recursively. The builder rejects missing, overlapping or unmapped
payload files, unsafe archive paths, unsupported file types, and privileged
file modes. Use `optional_files` only for explicitly named files that are absent
from some supported payload versions, such as the retired Print Watch JPEG
notice. An optional file is installed when present; missing required files and
unmapped archive members still fail packaging.

The generated camera settings manifest maps `camera/{model}.cfg` to the single
installed `k2-unlocked-services/camera.cfg`. K2 application settings gets `K2Plus` or `K2Pro`
from K2 System and selects that source; the camera service keeps reading the
same installed path.

The resulting APK contains the mapped files and its package metadata:

```text
k2-unlocked-camera-1.0.0-r0.apk
├── /usr/lib/k2-unlocked/camera/...
├── /usr/share/licenses/k2-unlocked-camera/...
├── /etc/init.d/k2-camera
├── /etc/k2-unlocked/defaults/camera/K2Plus.cfg
├── /etc/k2-unlocked/defaults/camera/K2Pro.cfg
├── /etc/k2-unlocked/defaults/manifests/camera.json
└── /usr/share/k2-unlocked/apk-restart/k2-unlocked-camera/version
```

The tree illustrates the installed file paths, not the binary APK container
format. APK metadata records the package name, version, architecture, license,
origin, dependency list, and replacements when applicable. Package files
are installed with root ownership and their executable or data modes
preserved. Runtime service users are defined by their own OpenRC service
definitions; root-owned package files do not mean all services run as root.

### Layout options

| Field | Meaning |
| --- | --- |
| `files` | Map individual payload files to absolute installation paths. |
| `directories` | Map the contents of a payload directory to the target directory. |
| `version_file` | Optional file recording the component version without the APK packaging revision. |
| `settings_scope` | Application or printer settings scope; generates a package-owned defaults manifest and settings update hook. |
| `settings_models` | Model-specific default-to-active filename mappings for the printer configuration scope. |
| `restart_services` | Running OpenRC services to restart at the end of a successful package transaction. |
| `restart_fail_fast` | Stop on the first service restart failure (defaults to true). |
| `reboot_required` | Record that the package needs a reboot instead of relying on a service restart. |
| `replaces` | Explicit ownership transition from an older package, when necessary. |

Use `replaces` only for a reviewed ownership transition. Verify both fresh
installation and upgrades from the preceding package versions.

## Version packages and reuse unchanged APKs

Each APK installs `/usr/share/k2-unlocked/versions/<package>.json`. The
`component_version` field comes from the component or service manifest.
Use it for display when `apk_version` matches the installed APK version.
APK still uses the complete version for dependencies and upgrades.

| Component release tag | APK version |
| --- | --- |
| `v1.2.3` | `1.2.3-r0` |
| `v1.2.3-alpha.1` | `1.2.3_alpha1-r0` |
| `k2-v1.2.3-beta.2` | `1.2.3_beta2-r0` |

Fork-specific tag prefixes identify the source release; they are not part of
the numeric APK version. When packaging inputs change but the component
version does not, Package Feed increments the packaging revision (for example,
`1.2.3-r1`). It refuses to downgrade an existing package to a different,
older component version.

APK reuse checks the source payload checksum, resolved dependencies, component
version, architecture, license, source repository, builder image, packaging
recipe and installation layout. If they all match, Package Feed copies the
exact existing signed APK. It does not rebuild, re-sign or increment it.

Every APK has recorded provenance in the repository manifest, including
its source release, commit, asset checksum, resolved inputs, version,
resulting APK checksum, and reboot requirement. Never replace an existing APK
version with different bytes.

## Manage application defaults and updates

Applications own their defaults under
`/etc/k2-unlocked/defaults/<application>/`. Config owns printer profiles
and macros under `defaults/klipper/`; it does not own application settings
or service definitions.

The Config APK includes both K2 Plus and K2 Pro printer profiles, both
Cartographer profiles, and shared Cartographer macros. Model mappings select
the appropriate printer and Cartographer filenames. Other shared files retain
their names.

For a package with `settings_scope`, Package Feed generates a manifest under
`/etc/k2-unlocked/defaults/manifests/<scope>.json`. The APK transaction-end
trigger calls `k2-application-settings -scope <scope>` to apply that scope.
The settings service preserves local overrides and backs up affected
settings. If provisioning fails, the trigger fails without restarting services.

After successful provisioning, the trigger restarts only the affected running
OpenRC services. A restart failure is reported as a failed package trigger.
The APK owns this restart behavior, not K2 System or the settings service.
Packages requiring a reboot record it instead of restarting boot-time one-shot
services.

## Declare and resolve dependencies

Put unconditional runtime dependencies in
[dependencies/defaults.toml](../../config/dependencies/defaults.toml).
Declare release-specific provider requirements in the component's merged PR
description using `Requires:`. For example:

```text
Requires: k2-unlocked-touchscreen -> k2-unlocked-platform-services/k2-system#456
```

The number identifies the provider PR whose change the consuming component
requires. Use the individual service name for Platform Services dependencies,
not the aggregate repository as an installable package.

Package Feed resolves the complete dependency map from the selected versions,
prior provider history, shared defaults and merged declarations. It checks
provider ancestry and Alpine version constraints. Circular dependencies
such as Config and Klipper form coordinated installation groups; they do not
require deleting a valid dependency.

- [Review package dependencies](dependency-review.md): dependency source map,
  coordinated groups and approved plan verification.
- [Refresh dependencies for an unchanged component](current-requirements.md):
  collect new requirements without bumping its payload version.
- [Prepare an approved candidate APK repository](approved-candidate-feed.md):
  source selection, dependency overrides, APK reuse, and signed result.

## Structure the signed APK repository

Package Feed prepares the complete repository for the selected Platform major
and channel. Its signed release contains:

```text
apk-feed.tar.gz
├── manifest.json
├── armv7/
│   ├── Packages.adb
│   ├── k2-unlocked-camera-1.0.0-r0.apk
│   └── ... other selected APKs
└── keys/
    └── k2-unlocked.rsa.pub
```

The release also attaches `apk-feed.tar.gz.sha256` and
`apk-feed-manifest.json`. The private signing key is never an artifact.

The manifest records the Platform version and root filesystem hash, supported
Platform bases, component release tags, package inventory, dependency plan
digest, builder image, index hash and public signing-key fingerprint.

Each Pages deployment reads the current GitHub release descriptions for
the exact source repository and tag recorded for each APK. Testing Pages
includes reviewed drafts. Stable Pages uses published releases only.
To publish a wording correction, edit the component release and redeploy
Pages. No build, signing or finalization rerun is needed.

APKs with the same source repository and release tag share one description.
Edit the GitHub release once for the whole group. Different tags stay separate.
Pages writes `release-notes.json` beside each verified `Packages.adb`. The
`releases` list includes the repository, tag, up to 8 KiB of shared text and
the member APK names and versions. Individual packages keep the existing
`packages` format and 1 KiB limit. Both use the same signed index digest.
Display text stays outside the signed bundle.

The signing script verifies the unsigned input manifest, signs newly built
packages, preserves the signatures of unchanged APKs, signs the repository
index, and verifies every signature. K2 Unlocked publishes the approved
stable and testing repositories separately. Older Platform major repositories
retain their last compatible packages.

## Packaging scripts

| Script | Responsibility |
| --- | --- |
| [build_feed.py](../../scripts/build_feed.py) | Map payloads, resolve approved package metadata, build APKs, reuse matching APKs, generate the index and validate installation. |
| [plan_dependencies.py](../../scripts/plan_dependencies.py) | Resolve and validate the complete dependency map before APK generation. |
| [collect_release_requirements.py](../../scripts/collect_release_requirements.py) | Collect merged PR dependency declarations and source metadata. |
| [collect_candidate_sources.py](../../scripts/collect_candidate_sources.py) | Collect the complete verified package source map for dependency review. |
| [read_previous_feed.py](../../scripts/read_previous_feed.py) | Retrieve the exact previously approved signed APK repository for reuse. |
| [next_feed_tag.py](../../scripts/next_feed_tag.py) | Allocate the next APK repository snapshot number for the selected Platform version. |
| [sign_feed.py](../../scripts/sign_feed.py) | Sign and verify the prepared packages and repository index. |

The [shared CI tooling](../shared-ci/README.md) guide covers artifact
verification, reusable component preparation and publication.

## Verify packaging changes

From the Package Feed repository root, run the host tests:

```sh
python3 -B -m unittest discover -s tests
```

To exercise the transaction-end upgrade tests, run the following with Docker
available:

```sh
K2_TEST_APK_TRANSACTION=1 python3 -B -m unittest discover -s tests -p test_build_feed.py
```

Confirm that installation and upgrades leave the Alpine base package
inventory intact, install the expected files with their specified ownership,
retain unchanged APKs, and fail on incompatible dependencies or corrupted
inputs.

The **Build test APK feed** workflow can build an isolated diagnostic
repository with a temporary signing key. It marks the output test-only
and does not use the production signing environment or create releases.
These diagnostics do not establish compatibility with an actual Platform
base or qualify a live printer.

## Network update lifecycle

The `k2-network` package is reboot-required and has no automatic service
restart. Package validation rejects restart hooks targeting `networking`,
`k2-network`, or `k2-dev-wifi`, and rejects combining reboot-required metadata
with automatic service restarts.

K2 System retains its own restart trigger. Preventing that restart from taking
down networking is the responsibility of the OpenRC service and firmware startup
relationships; package policy does not replace those checks. Apply deliberate
network configuration changes separately from routine package installation.
