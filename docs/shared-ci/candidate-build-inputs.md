# Consume candidate build artifacts

Release preparation obtains component payloads from verified GitHub Actions
builds before a GitHub Release is published. Use `scripts/candidate_sources.py`
for transport and the existing component manifest format for package selection.

## Record the build identity

Each candidate source descriptor contains the repository, successful workflow
run, artifact, and source identity.

```json
{
  "repository": "carmanspb/k2-unlocked-platform-services",
  "branch": "develop",
  "workflow": ".github/workflows/ci.yml",
  "run_id": 123,
  "run_attempt": 1,
  "artifact_id": 456,
  "source_commit": "0123456789abcdef0123456789abcdef01234567",
  "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
}
```

Replace the example IDs and digests with the selected run's actual values.
For development component and Platform builds, `source_commit` must equal the
run's `head_sha`. Stable builds also record `workflow_commit` as the main merge
commit. The shared release-source resolver verifies that `source_commit` is
the develop parent of a same-repository promotion merge with identical trees
and reachable branch histories.

Package Feed is a control workflow: its signed candidate runs on `main` through
`.github/workflows/prepare-release.yml` and must identify that exact workflow
commit as its source. Component identities remain recorded inside the approved
feed manifest. Feed candidates do not undergo component promotion normalization.

The artifact SHA-256 is the GitHub artifact API's `digest` without its
`sha256:` prefix. The caller token needs read access to the repository's Actions
artifacts and source history.

The loader accepts successful `push` or `workflow_dispatch` runs from the
configured repository's `main` or `develop` branch. It verifies the expected
workflow path, source commit, artifact run association, expiration, and digest
before downloading. The downloaded ZIP must match the recorded digest.

## Discover artifacts after a workflow retry

For a new selection, call
`candidate_artifacts.select_artifact(repository, run, name, job_names)` with a
successful run API record and the trusted producer job's display name. Pass a
list of names only for mutually exclusive producer jobs. The helper supports
reusable workflow job-name prefixes and enumerates all artifact and job pages.
It selects the one artifact created during the successful emitting job's exact
start/completion interval in that run attempt. GitHub retains the original
interval for successful jobs inherited by a failed-jobs-only rerun.

Record `run_attempt` from that successful run with the exact artifact ID and
digest. This optional field binds subsequent reads to the successful attempt,
so a later failed rerun does not invalidate an already selected input. The
loader also verifies that the exact artifact was created during its trusted
producer job in that successful attempt, including inherited job intervals. Legacy
descriptors without it retain the latest-run validation behavior.

Read an already selected artifact by its recorded ID. Do not rediscover it by
name or overwrite it during a retry. A full rerun may add another same-name
artifact; it does not change which bytes an approved descriptor selects.

## Mix new candidates with stable baselines

Alpha and beta feeds may select new `develop` candidates alongside unchanged
`main` candidates whose Platform version, component release tag, and individual
payload versions are stable. An unchanged `develop` preparation may also reuse
a stable payload version. Stable feeds require `main` candidates and stable
versions throughout. Exact published alpha/beta baselines remain available to
alpha and beta feeds.

## Materialize component payloads

Call `load_component(source, project, destination)` with the descriptor, the
project's entry from `config/projects.toml`, and a new output directory. It
returns `(packages, requires)` using the existing manifest entry fields.
Package entries also record `repository`, configured architecture and license,
and `candidate_source` provenance.

The CI artifact must contain `component-manifest.json` or
`services-manifest.json`, `release-metadata.json`, and every declared individual
payload archive. The payload manifest identifies the selected build source and release version.
Dependency metadata may precede a legacy metadata-only merge when GitHub
ancestry and file comparison prove that only `release-metadata.json` changed. Services can retain earlier payload source commits when
GitHub ancestry proves those commits belong to the selected source history.
An earlier verified stable promotion is also accepted when its identical
develop parent belongs to that history; the original payload source remains
recorded.
The service versions and original payload identities remain intact.

The loader writes only declared payloads, verifies their checksums, and rejects
unsafe or duplicate ZIP members. Failed validation leaves no output payload
directory. Feed preparation uses the returned complete package set and
dependency declarations for the centralized dependency review gate.

For Platform inputs, call `download_candidate(source, project, destination)`
to obtain the verified ZIP, then validate the Platform distribution manifest
and its selected asset checksums before assembly. The transport helper does
not interpret Platform's distribution manifest.

For complete source selection, dependency approval, APK reuse, and signing, see
[Prepare an approved candidate APK feed](../apk-packaging/approved-candidate-feed.md).

## Verify the loader

Run the focused checks from Package Feed.

```sh
python3 -B -m unittest discover -s tests -p test_candidate_sources.py -v
```

## Consume a Root signed-feed relay

Root consumers can use the fixed `ROOT_SIGNED_FEED_RELAY` control policy when a
firmware preparation reuses an approved signed feed without rebuilding APKs:

```python
from candidate_sources import ROOT_SIGNED_FEED_RELAY, download_candidate

archive = download_candidate(
    source,
    {'repository': 'carmanspb/k2-unlocked'},
    destination,
    control_policy=ROOT_SIGNED_FEED_RELAY,
    wait_timeout=180,
)
```

This policy accepts the `reused-signed-feed` artifact from the selected
successful `workflow_dispatch` run of
`.github/workflows/prepare-selected-release.yml` in `carmanspb/k2-unlocked` on
`main`. Both source commits identify that exact Root workflow commit. The API
verifies the run, artifact ID, artifact name, run association, and ZIP checksum.

Completion polling defaults to zero seconds. An explicit timeout can wait up
to 180 seconds for that known Root control run to finish. Its identity is
checked before waiting; failed or unrelated runs fail immediately. Run API
requests share the same bounded wait. This API only observes the existing run.

The Root consumer must also bind the descriptor to its orchestration request
and workflow commit, then verify the signed feed against the pinned registry.
Preserve the original Package Feed descriptor separately for durable fallback;
future preparation retrieves that original feed rather than chaining Root
relay artifacts. Ordinary component calls retain their existing source policy.

## Recover an expired Platform baseline

Feed preparation probes the selected Platform's CI descriptor without downloading
its assets. Only an expired or removed trusted artifact enables a privileged
read scoped to `k2-unlocked-platform`. The same staging job handles expired
components; its existing `index.json.projects` list is unchanged and an optional
`platform: true` marks the staged Platform directory.

Call
`materialize_platform_baseline.materialize_platform(platform, signed_manifest, destination)`
with the existing Platform selection and an already verified production signed
Feed manifest. The manifest must attest the selected Platform version, source
commit, and rootfs SHA-256. Root firmware preparation must verify that signed
Feed before retrieving Platform assets.

The helper prefers trusted CI bytes. If the artifact is unavailable, it reads
only the exact `v<version>` durable release, including a draft visible to the
isolated read token. It verifies the immutable release source and its ancestry,
API digests for every asset, and all distribution/compatibility manifest
checksums. It restores rootfs, kernel, tools, compatibility assets, and any
other checksummed release assets. The staged manifest retains original source
provenance while recording the selected effective source.

Use `load_staged_platform(platform, staged, destination,
approved_signed_manifest=manifest)` to recheck the exact selection, complete
inventory, approved rootfs hash, and all staged checksums before a read-only
consumer copies the assets. Feed source collection and APK generation perform
this check automatically. Permission errors, untrusted source runs, checksum
failures, and missing signed authority never enable fallback. Recovery does
not allocate a version, build assets, or change a release.
