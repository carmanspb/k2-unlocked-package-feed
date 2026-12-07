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
[Prepare an approved candidate APK feed](approved-candidate-feed.md).

## Verify the loader

Run the focused checks from Package Feed.

```sh
python3 -B -m unittest discover -s tests -p test_candidate_sources.py -v
```
