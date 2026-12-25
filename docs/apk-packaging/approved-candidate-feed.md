# Prepare an approved candidate APK feed

For release workflow maintainers, this guide describes the source selection and
dependency approval contract for `.github/workflows/prepare-release.yml`. The
workflow builds affected APKs, reuses unchanged APKs from an explicit baseline,
and signs the complete repository for firmware assembly.

## Before you begin

Complete the centralized [release pipeline setup](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/release-orchestration/setup/release-setup.md).
The workflow uses separate scoped tokens for source verification, dependency
planning, and APK preparation. GitHub's ordinary workflow token cannot download
other repositories' Actions artifacts, including public artifacts.

Obtain a verified candidate descriptor for each changed component and Platform
from its preparation workflow. See [candidate build inputs](../shared-ci/candidate-build-inputs.md)
for the descriptor fields and artifact checks.

## Select the complete source set

The selection JSON uses these fields:

| Field | Value |
| --- | --- |
| `schema_version` | `1` |
| `channel` | `alpha`, `beta`, or `stable` |
| `platform.version` | Exact Platform version without `v` |
| `platform.source` | Verified Platform candidate descriptor |
| `platform.release_tag` | Exact published tag, instead of `platform.source`; prerelease baselines are accepted for alpha/beta feeds |
| `components` | Every project from `config/projects.toml` |
| `components.PROJECT` | Candidate descriptor, or an object containing `release_tag` for an explicitly pinned unchanged published component; prerelease baselines are accepted for alpha/beta feeds |
| `previous_feed` | Optional object with the signed bundle's `sha256`, a verified Feed `source` descriptor, and/or an exact durable `release_tag` |
| `history` | Optional package-to-prior-entries map for dependency version floors |
| `dependency_overrides` | Optional package-to-replacement-dependency-list map for this release |

Use candidates from `develop` for alpha and beta, or `main` for stable.
Stable selections cannot contain prerelease Platform or package versions.
Each Platform Services candidate includes the complete configured service set,
with independently versioned payloads and their original source checksums.

To collect verified source identities before dependency review, run:

```sh
python3 scripts/collect_candidate_sources.py \
  --selection candidate-selection.json --output candidate-sources.json
```

The output contains the selected Platform identity, complete package inventory,
dependency declarations, and optional history and previous feed identity. This
step verifies downloaded candidate payloads and does not build APKs. To force a
complete APK rebuild for troubleshooting, omit `previous_feed` before collecting
and approving the sources.

## Reuse a prior signed feed

For `previous_feed`, select the exact signed bundle checksum. To reuse an
unpublished feed, also provide its verified Feed Actions descriptor as `source`.
You can include the exact `release_tag` as a durable fallback for an expired or
removed CI artifact. Legacy selections can use `release_tag` and `sha256` alone.

An isolated job reads the prior bundle with own-repository Actions read and
Contents write permissions, so it can retrieve the exact draft release when
needed. It never selects the latest release. A fallback release must identify
the same Feed control commit when a CI source descriptor is present. Invalid
run provenance, mismatched digests, or access errors fail preparation.

The build job receives the verified baseline as a same-run artifact with read
permissions. After dependency approval it checks the bundle checksum against
the approved source map before reusing any APK. To inspect a baseline locally,
run:

```sh
python3 scripts/read_previous_feed.py --selection candidate-selection.json \
  --output previous/apk-feed.tar.gz
```

## Restore exact expired component artifacts

An unchanged component descriptor can include `fallback_release_tag`, selected
from the previous signed Feed's `component_releases`. Keep the original CI
repository, run, artifact, source, and checksum fields. This retrieval hint
never changes the requested version or selects a latest release.

Preparation probes those CI artifacts with read permissions. Only repositories
whose trusted artifacts expired receive a temporary Contents write read token,
which GitHub requires for draft visibility. The isolated restoration job verifies
payload versions, checksums, original source identities, and approved dependency
metadata against the exact previous signed Feed snapshot. It builds no payloads
and creates no releases.

The source and APK jobs receive staged files with read permissions. Each job
rechecks the selected descriptor, manifest, dependency metadata, and payload
checksums before using the staged bytes. Fresh CI artifacts continue through
the normal read-only path.

## Testing feeds follow the exact Platform version

Alpha and beta feeds use separate paths on Package Feed's GitHub Pages site:
`https://dev.k2unlocked.org/alpha/vPLATFORM_VERSION/armv7/Packages.adb`
and `https://dev.k2unlocked.org/beta/vPLATFORM_VERSION/armv7/Packages.adb`.
For example, Platform `2.0.1-beta.1` uses `/beta/v2.0.1-beta.1/`.
A component-only feed update replaces the repository for that exact Platform;
a Platform upgrade creates a new path. Older paths retain their last approved
feed, including legacy `/alpha/vMAJOR/` and `/beta/vMAJOR/` URLs.

Testing manifests use schema version 2 and `repository_scope: "platform"`.
The source map and approved plan bind that scope to the selected Platform.
The plan displays its rootfs checksum and any change from the previous Platform.
All declared Platform PRs must be present in that selected source before approval.
The builder validates installation and same-major package upgrades on the selected
rootfs. A previous signed feed provides unchanged APKs and dependency history;
it does not require new packages to support the previous firmware.

The Assembler must support schema 2 before these feeds can be integrated or
published. Its registry archives the old feed identity, assembly writes the
exact Platform URL, and rootfs validation checks that URL. Older tooling rejects
schema 2 rather than publishing it at a shared-major path. Testing Pages reads
trusted Assembler tooling from `main` and the reviewed registry from `develop`;
promote the Assembler support to `main` before deploying this format.
Stable feeds retain their existing major-version paths and compatibility checks.
Before dependency approval, the planner rejects a new root filesystem checksum
for an already approved Platform version. Issue a new Platform version when
the root filesystem changes. If an older same-major Platform release is now
a draft, the build checks its root filesystem against the signed feed and uses
it only for compatibility tests. The new feed keeps its selected Platform.

A previously published component that the owner returned to draft stays private.
A publication retry accepts that component only when the existing tags, source
and release assets still match. A withdrawn firmware or feed release blocks
publication under its old tag.

## Start a new Platform major channel

Preparation updates only the selected newest Platform major. An older major's
last compatible feed remains archived and unchanged. A new major can use the
previous signed Feed as component provenance and an APK reuse cache. It does
not inherit the old major's supported Platform bases or run cross-major upgrade
checks. An APK is reused only when its full builder, layout, dependency, source,
and version inputs match; the complete new feed is validated on its selected
new-major base.

## Approve the dependency plan

Send the complete selection to **Prepare candidate APK feed** on Package
Feed's `main` branch as `selection-json`. The workflow collects the verified
sources and pins the Alpine builder, then calls the centralized dependency
planner. It displays the complete package versions, sources, checksums, and
resolved runtime dependencies before the `release-dependencies` environment
approval. Configure that environment with at least one required reviewer;
preparation fails if the reviewer requirement is absent.

Approve the displayed dependency plan in that environment. The protected job
returns the exact plan artifact ID and its canonical JSON SHA-256 to APK
preparation. Dispatch callers cannot supply an approval claim or skip the gate.
There is one dependency review per preparation run.

### Correct a dependency plan

If a dependency needs correction, reject the pending approval. For a
standalone diagnostic, start **Prepare
candidate APK feed** again with the same `selection-json` and set
`dependency-overrides-json` to the corrected package rows, for example:

```json
{"k2-unlocked-config":["k2-application-settings>=0.1.0_alpha1-r0"]}
```

Specify the complete dependency list for each package you change. All other rows
retain their automatically resolved dependencies. An empty list removes all
package dependencies from that row. Use package names or minimum APK version
constraints (`package>=version-r0`). The planner still verifies the original
declared provider changes and Platform compatibility, validates the override
against the selected inventory, and displays the original and revised rows.
Review and approve this new plan before APK generation.

A manually dispatched run with altered inputs cannot complete the automatic
integration of the original release request, because the handoff verifies
the original exact dispatch receipt. For a coordinated release, follow
[Correct a rejected dependency plan](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/release-orchestration/release.md#correct-a-rejected-dependency-plan)
instead of trying to replace its saved selection.

The override applies to this selection only and does not change the shared
defaults or a component's source metadata. The same component artifacts are
retrieved and verified; you do not need to rerun component preparation.

After approval, the workflow downloads that exact plan artifact, fetches and
verifies the selected sources again, and requires their complete source map to
match the approved plan before building any APK. Changed inputs require a
fresh preparation run and dependency review.

For local verification with an already approved plan, run:

```sh
python3 scripts/build_feed.py --platform-version PLATFORM_VERSION \
  --candidate-selection candidate-selection.json \
  --approved-plan approved-plan.json --approved-digest APPROVED_DIGEST \
  --output unsigned-apk-feed.tar.gz
```

Replace `PLATFORM_VERSION` with the selected Platform version and
`APPROVED_DIGEST` with the reviewed plan's canonical SHA-256.

## Verify the signed result

Confirm that the workflow succeeds and returns the `candidate-apk-feed` artifact
containing `apk-feed.tar.gz` and `apk-feed.tar.gz.sha256`. Record its run ID,
artifact ID, and artifact digest for the firmware assembly source descriptor.
The bundle manifest records the approved plan digest, source map, package
checksums, and compatible Platform bases. Signature verification uses the
existing production key. This workflow creates no GitHub Release or tag.

To verify the candidate builder's approval and payload checks, run:

```sh
python3 -B -m unittest discover -s tests -p 'test_candidate*.py'
```
