# Review package dependencies

The reusable **Review package dependencies** workflow resolves dependencies
before APK generation. The candidate preparation workflow supplies the complete package
selection, including unchanged packages, as a `package-sources.json` artifact.
It supplies the same pinned Alpine builder image used for APK preparation.

Configure the Package Feed environment `release-dependencies` with at least one
required reviewer before enabling the workflow. The planning job checks that
protection exists and fails if the environment or required reviewers are absent.
The owner reviews this one-time environment setup with the repository protection
changes. For cross-repository source reads, configure `K2_RELEASE_APP_ID` and
store `K2_RELEASE_APP_PRIVATE_KEY` as an environment secret in
`release-orchestration`, restricted to the `main` branch with no required
reviewers; the workflow mints a scoped App token for Contents,
Pull requests, and Environments read access. Callers pass the key with
`secrets: inherit` or the optional named reusable-workflow secret. The planning
job reads the protected environment secret when it starts. Keep the separate
`release-dependencies` environment approval requirement.

## Package source contract

The source document has schema version 1 and these fields.

| Field | Contents |
| --- | --- |
| `platform` | Selected Platform `version`, full `source_commit`, and rootfs `sha256` |
| `packages` | Every configured package mapped to its version, repository, source commit, and payload SHA-256 |
| `requires` | Cumulative cross-repository PR requirements from component metadata |
| `history` | Optional prior provider versions and source commits, keyed by package name |
| `dependency_overrides` | Optional release-specific replacement dependency rows |

Build artifact retrieval must verify the recorded checksums and provenance before
producing this document. The planner validates the complete configured package
inventory and repository identities. It checks merged provider PR ancestry using
the existing feed resolver and uses Alpine to compare package versions. Historical
provider versions preserve an earlier sufficient minimum when one is available.
A prior main promotion is accepted only after the shared verifier proves its
identical develop source and that source belongs to the selected history.

## Mutually dependent packages

The planner identifies circular dependencies as coordinated package groups.
For example, Config can require a minimum Klipper version while Klipper depends
on Config. The plan lists both requirements and the members of the coordinated
group; you do not need to remove either dependency. APK resolves the group in
one transaction. During feed validation, the builder requests one member and
checks that APK installs every member. The normal full-feed installation and
upgrade checks still apply.

Review version compatibility, rather than treating the presence of a group
as an error. Use a dependency override only to correct an actual requirement.

## Approve a selection

1. Open the planning job summary and inspect the Platform, package versions,
   source identities, and resolved dependency map.
2. Approve the waiting `release-dependencies` environment job when the selection
   is compatible. Reject it when requirements or selected artifacts need changes.
   For dependency-only corrections, reuse the selection with an override as
   described in [Correct a dependency plan](approved-candidate-feed.md#correct-a-dependency-plan).
3. Let APK preparation consume the workflow's returned artifact ID and plan
   digest. The caller must wait for this workflow to succeed before building.

APK preparation verifies the exact approved artifact and canonical digest
against newly verified selected sources before consuming the dependency map.
The caller waits for the protected approval job; a digest supplied at dispatch
cannot replace that approval. Altering a source artifact, selected version, or dependency map invalidates
that approval and requires a fresh run. The workflow generates a dependency plan
artifact and publishes its canonical digest in the summary.

## Verify changes locally

Run the host tests from the Package Feed root.

```sh
python3 -B -m unittest discover -s tests
```

The dependency-plan tests cover missing provider changes, incomplete package
selections, earlier sufficient provider versions, and invalidated approvals.
