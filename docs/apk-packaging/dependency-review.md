# Review package dependencies

The reusable **Review package dependencies** workflow resolves dependencies
before APK generation. The candidate preparation workflow supplies the complete package
selection, including unchanged packages, as a `package-sources.json` artifact.
It supplies the same pinned Alpine builder image used for APK preparation.

Configure the `release-dependencies` environment as described in the
[release pipeline setup](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/release-orchestration/setup/release-setup.md).
The planning job verifies that at least one required reviewer is configured.
It uses an App token scoped to Contents, Pull requests, and Environments read
access and does not use the APK signing key.

## Package source contract

The source document has schema version 1 and these fields.

| Field | Contents |
| --- | --- |
| `platform` | Selected Platform `version`, full `source_commit`, and rootfs `sha256` |
| `packages` | Every configured package mapped to its version, repository, source commit, and payload SHA-256 |
| `requires` | Cumulative cross-repository PR requirements from component metadata |
| `repository_scope` | `platform` for alpha/beta feeds, binding the feed to the exact selected firmware |
| `history` | Optional prior provider versions and source commits, keyed by package name |
| `dependency_overrides` | Optional release-specific replacement dependency rows |

Build artifact retrieval must verify the recorded checksums and provenance before
producing this document. The planner validates the complete configured package
inventory and repository identities. When the selection includes a previous
signed feed, the planner verifies that exact bundle and uses its resolved
dependency constraints as the baseline.

A constraint carries forward when every previously approved PR on the edge
still applies, the selected provider contains the prior provider source, and
the selected version satisfies the recorded floor. Previous overrides and
removed declarations require revalidation. New requirements use the baseline
provider version if it already contains the PR, or the selected version if the
PR arrived afterward. Without a usable provider baseline, historical releases
can establish an earlier sufficient minimum.

The planner resolves provider repositories concurrently with bounded workers.
Git ancestry identifies the verified source and Alpine compares version
floors. All results go into one complete dependency map for approval.

Testing plans include `platform_compatibility` with the exact supported Platform
version and rootfs checksum. If the prior signed feed used a different Platform,
the plan records that firmware upgrade requirement before approval. The previous
feed remains the package reuse and dependency-history baseline. It does not
extend a testing feed to an older firmware URL.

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
   For an isolated dependency-only diagnostic, see
   [Correct a dependency plan](approved-candidate-feed.md#correct-a-dependency-plan).
   A coordinated request must retain its verified dispatch identity.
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
