# Refresh dependencies for an unchanged component

The reusable component preparer reads merged pull request `Requires:` declarations
at the selected source on every run. An updated declaration can request a new Feed
revision while retaining the component version and verified payload bytes.

The trusted reader job runs `collect_release_requirements.py` before transferring
metadata to the read-only packaging job. For a reused version it passes
`--allow-existing-version`, which reads that exact published or draft release
baseline. The default command still rejects an already published target. Neither
mode writes a release.

The resulting `release-metadata.json` identifies the current prepared source and
current requirements. `source_metadata_commit` and `source_metadata_requires`
preserve the original release metadata. An unchanged candidate keeps its original
release notes, payload checksums, version, and `release_required: false`.

Callers that import `collect()` can request the same reachable-PR refresh with
`refresh=True`; its default incremental behavior remains available.
