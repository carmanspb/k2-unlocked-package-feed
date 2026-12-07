# Prepare reusable component payloads

Use this action in a component's manually triggered `prepare-release.yml` on
`develop` for alpha and beta candidates or `main` for stable candidates.
Resolve the effective source with the shared `release-source` action and select
the version with `release-version` and `release-channel` before packaging.

1. Check out the effective source with complete history.
2. Call `mode: baseline` before allocating a version. If `unchanged-tag` is set,
   retain that same-channel version and set `changed: false` for later calls.
3. Call this action with `mode: restore`, the source SHA, selected tag,
   centralized package name, and target architecture.
4. If `reused` is not `true`, run the repository's payload packaging steps.
   Write exactly one component `.tar.gz` into `release-assets`.
5. Call this action again with `mode: finalize` and the same identity inputs.
6. Upload `release-assets` as the `component-candidate` Actions artifact.

Finalization writes `component-manifest.json`, centrally collected
`release-metadata.json`, and categorized `release-notes.md`. The artifact can
then enter the Package Feed dependency review flow without creating a tag,
release, or metadata PR. Use the workflow input `force_rebuild` as the action's
`force-rebuild` input to rebuild for troubleshooting.

## Verify payload reuse

The input identity includes tracked Git object IDs and file modes, the selected
version, package name, and architecture. Changes under `docs/` and `.agents/`,
and changes to the root `README.md`, `AGENTS.md`, `CONTRIBUTING.md`,
`CHANGELOG.md`, and `CODE_OF_CONDUCT.md` do not change the identity. Other
Markdown, including packaged notices and runtime Markdown, remains an input.
Build scripts, workflow recipes, submodule IDs, and dependency lockfiles also
remain inputs.

Reuse prefers the exact existing release payload, then searches up to 100 successful `prepare-release.yml` runs from this
repository's `main` or `develop` branch. It verifies the artifact's successful
run association, GitHub SHA-256 digest, declared payload checksum, original
source ancestry, and the original source's actual input identity. For a changed or initially unpublished version, missing, expired, corrupt, or
incompatible artifacts cause a source build. An unchanged existing version
requires a prior verified payload; preparation fails if none remains. A forced
recovery rebuild must match the recorded payload checksum. New manifests
record the selected effective source while retaining `build_source_commit` and
`reused_from` for reused payload bytes.

The Actions artifact retention window limits candidate reuse. Released payloads
must also remain attached to their approved GitHub Release for durable storage.
Existing alpha and beta drafts can also retain their version when their source
inputs match. This action never publishes or modifies a release.

Run the regression suite from Package Feed:

```sh
python3 -B -m unittest discover -s tests -p test_component_candidate.py -v
```

Fresh or rebuilt archives normalize timestamps, ownership, and entry ordering.
Reused immutable bytes retain their original archive metadata. Forced recovery
checks out the verified original build source and sets `SOURCE_DATE_EPOCH` so
embedded source hashes and build timestamps remain stable. Unchanged existing
versions retain verified dependency metadata and release notes without invoking
the new-release-only metadata collector.
