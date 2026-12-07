# Prepare an approved candidate APK feed

For release workflow maintainers, this guide describes the source selection and
dependency approval contract for `.github/workflows/prepare-release.yml`. The
workflow builds affected APKs, reuses unchanged APKs from an explicit baseline,
and signs the complete repository for firmware assembly.

## Before you begin

Configure `APK_SIGNING_PRIVATE_KEY` in the existing `package-signing` environment.
The workflow reads source history and Actions artifacts using `github.token`;
component repositories must be publicly readable or the caller must supply
appropriate repository access through the release orchestration setup.

Obtain a verified candidate descriptor for each changed component and Platform
from its preparation workflow. See [candidate build inputs](candidate-build-inputs.md)
for the descriptor fields and artifact checks.

## Select the complete source set

The selection JSON uses these fields:

| Field | Value |
| --- | --- |
| `schema_version` | `1` |
| `channel` | `alpha`, `beta`, or `stable` |
| `platform.version` | Exact Platform version without `v` |
| `platform.source` | Verified Platform candidate descriptor |
| `platform.release_tag` | Exact published stable tag, instead of `platform.source` |
| `components` | Every project from `config/projects.toml` |
| `components.PROJECT` | Candidate descriptor, or an object containing `release_tag` for an unchanged published stable component |
| `previous_feed` | Optional object with `release_tag` and the signed bundle's `sha256` |
| `history` | Optional package-to-prior-entries map for dependency version floors |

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

## Approve the dependency plan

Pass `candidate-sources.json` to the centralized dependency planner. Review its
complete plan, including package versions, sources, checksums, and resolved
runtime dependencies. Record the planner's canonical JSON SHA-256 after review.
The plan contains `schema_version`, `sources`, `sources_sha256`, and
`dependencies`.

The release coordinator sends the exact selection, reviewed plan, and approved
digest to **Prepare candidate APK feed** on Package Feed's `main` branch as
`selection-json`, `approved-plan-json`, and `approved-digest`.
The workflow verifies the plan digest, fetches and verifies the selected sources
again, and requires their complete source map to match the approved plan before
building any APK. Changed inputs require a fresh dependency review.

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
