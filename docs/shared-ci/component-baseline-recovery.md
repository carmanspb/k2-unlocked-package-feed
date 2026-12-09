# Recover an approved component baseline

Use this API in the isolated component reader job when an unchanged component's
CI artifact might have expired. The caller verifies the previous signed Feed
bundle against its selected checksum and trusted signing registry first.

```python
from pathlib import Path
from materialize_component_baselines import materialize_component

packages, requires = materialize_component(
    selection['components'][project_name],
    projects[project_name],
    previous_manifest,
    Path('materialized') / project_name,
    projects=projects,
)
```

The selection is the existing flat CI descriptor plus an optional
`fallback_release_tag`. The API tries verified CI transport first. Only
`CandidateUnavailable`, after the original run and source have passed shared
validation, permits durable recovery. Failed runs, changed source/digest,
corrupt payloads, and permission errors fail without selecting a release.

For fallback, the previous production signed manifest must contain its complete
`candidate_sources`, APK package inventory, and matching APK source inputs.
Every selected CI identity must match the attested package's `candidate_source`.
The fallback tag must equal that project's prior `component_releases` entry.
The API retrieves that exact draft or published release, verifies its manifests
and source, then checks each payload's version, SHA-256, original build source,
against the signed snapshot. Active consumer requirements come from that
approved snapshot, including metadata-only dependency updates. The durable
release's original requirements remain in `source_metadata_requires`.

Ordinary components retain their attested collection source even when the
durable tag identifies an earlier original build. Services retain each
payload's independent version and source. Verified identical legacy promotion
sources can represent the same original build; ordinary ancestry alone does
not establish that equivalence.

## Materialized files

Each output directory contains the payload archives declared by its package
inventory, `component-manifest.json` or `services-manifest.json`, and
`release-metadata.json`. Original notes are retained in `release-notes.md` when
available; durable recovery uses the exact release's notes. Failure leaves no
component output directory.

Recovered manifests mark `release_required` false and record the exact durable
release under `durable_source`. Package byte/version/build identities come from
the signed snapshot. Their `candidate_source` is normalized to the complete
selected descriptor, including its fallback retrieval hint. The existing
`candidate_sources.validate_manifest` returns exactly the same package map.

The workflow writes its own `candidate-inputs.json` sidecar containing the
selection, returned packages, and requirements. Before the read-only APK build
uses local inputs, recheck the sidecar's exact selection, manifest inventory,
and each archive checksum.

Scope draft-reading credentials to the configured repositories whose trusted
artifacts are unavailable. Keep component materialization separate from APK
execution. The API downloads files and preserves dependency/notes provenance;
it creates no versions, releases, tags, APKs, or replacement source identities.

Run the focused checks from Package Feed:

```sh
python3 -B -m unittest discover -s tests -p test_component_baselines.py -v
```
