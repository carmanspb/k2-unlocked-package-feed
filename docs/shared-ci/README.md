# Shared CI tooling

Package Feed is the shared home for reusable GitHub Actions, workflows and
Python helpers used by K2 Unlocked repositories. This reference is for
developers maintaining those interfaces. It describes what each helper does,
where its implementation lives, and what callers must preserve.

For the steps to perform a release, use the centralized
[K2 Unlocked release orchestration guide](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/release-orchestration/release.md).
For APK layout, dependency resolution and signing, see
[APK packaging](../apk-packaging/README.md).

## Reusable GitHub Actions

Use the Actions below rather than copying their implementation into an
individual component repository. Pin the exact approved commit in each
caller. The linked action definition lists its inputs, outputs and defaults.

| Action | Responsibility and common callers |
| --- | --- |
| [build-changes](../../.github/actions/build-changes/action.yml) | Detect relevant changed paths before expensive PR builds. Component, Platform and Package Feed checks use it to skip documentation-only and explicitly ignored changes. |
| [release-source](../../.github/actions/release-source/action.yml) | Verify the canonical source commit for the requested release channel. Component and Platform preparation use it before version selection. |
| [release-version](../../.github/actions/release-version/action.yml) | Calculate the semantic base version from relevant source changes. Supports component tag prefixes and independently versioned service namespaces. |
| [release-channel](../../.github/actions/release-channel/action.yml) | Select stable, alpha or beta version and tag; allocate the prerelease sequence from existing releases and drafts; enforce explicit Platform major approval. |
| [component-candidate](../../.github/actions/component-candidate/action.yml) | Verify project configuration, select or restore an unchanged payload, collect current dependency metadata and release notes, and record the verified candidate. |
| [release-notes](../../.github/actions/release-notes/action.yml) | Generate the shared categorized release notes from merged PR titles. Uses the common [template](../../.github/actions/release-notes/template.md), not labels. |
| [dispatch-workflow](../../.github/actions/dispatch-workflow/action.yml) | Start a selected workflow and preserve its exact native run identity and dispatch receipt. Used by release orchestration and Feed integration. |

### Recover a stable component

A forced build restores a pending stable draft after verifying its tag,
source, input fingerprint, payload and required assets. Projects with
`payload_paths` can reuse a draft from an ancestor when the configured
inputs are identical. For example, a Failed Print change can leave a Bed
Debris draft valid. The tag, manifest and release notes stay with the
original draft. The candidate records the newer workflow separately.
Feed validation checks both sides of renames and rejects comparisons
that may be incomplete. Other projects still require the exact source.
The preparation summary records draft recovery separately from ordinary
payload reuse. Batch errors list failures and outstanding runs observed in
the same polling pass.

### Reuse an action

An action caller identifies the shared action and a specific approved revision:

```yaml
- id: changes
  uses: carmanspb/k2-unlocked-package-feed/.github/actions/build-changes@APPROVED_COMMIT_SHA
  with:
    ignored-paths: |
      docs/**
      README.md
```

Replace `APPROVED_COMMIT_SHA` with the approved full commit SHA. The example
only illustrates the calling convention; use the actual repository-specific
ignored paths and a checkout with history. Build decisions must use changed
paths, not PR titles.

For an update to a shared action, test the new implementation in Package Feed
and then update the pins in its callers through reviewed PRs. Do not point
release callers at a moving branch.

## Reusable workflows

These workflows are called by other workflows rather than run independently
for ordinary releases. Their definitions are the source of truth for inputs,
secrets and outputs.

| Workflow | Responsibility |
| --- | --- |
| [prepare-component-candidate.yml](../../.github/workflows/prepare-component-candidate.yml) | Shared component release preparation: calculate versions, build or reuse payloads, generate metadata and notes, and preserve a changed component's draft. |
| [start-preparations.yml](../../.github/workflows/start-preparations.yml) | Dispatch selected component and Platform preparations and retain their run IDs. |
| [wait-preparations.yml](../../.github/workflows/wait-preparations.yml) | Poll the exact dispatched preparation runs and record results without creating duplicate runs. |
| [review-dependencies.yml](../../.github/workflows/review-dependencies.yml) | Resolve and display the complete dependency map, pause for manual approval, and return the exact approved plan. |
| [publish-prepared-components.yml](../../.github/workflows/publish-prepared-components.yml) | Verify prepared component and service assets against the successful firmware assembly before publishing or completing their releases. |
| [release-branch-checks.yml](../../.github/workflows/release-branch-checks.yml) | Shared release branch and promotion checks. |

Package Feed also has repository-owned workflows with separate responsibilities:

| Workflow | Responsibility |
| --- | --- |
| [prepare-release.yml](../../.github/workflows/prepare-release.yml) | **Prepare candidate APK feed**: verify selected sources, obtain dependency approval, build and sign the APK repository. |
| [handoff-candidate-feed.yml](../../.github/workflows/handoff-candidate-feed.yml) | Automatically verify and pass the completed signed APK repository to K2 Unlocked for its integration PR. |
| [development-pages.yml](../../.github/workflows/development-pages.yml) | Manually deploy the approved alpha and beta APK repositories to the testing site. |
| [build-feed.yml](../../.github/workflows/build-feed.yml) | **Build test APK feed**: isolated diagnostic APKs using a temporary key; no production signing or release. |
| [ci.yml](../../.github/workflows/ci.yml) | Host regression tests, package metadata checks and applicable APK installation tests. |
| [release-version-checks.yml](../../.github/workflows/release-version-checks.yml) | Regression tests for the shared version calculation. |

The central [workflow input reference](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/release-orchestration/workflow-options.md)
documents the complete operator-facing dispatch and reusable workflow
options. Do not duplicate those release instructions in component repositories.

## Shared Python scripts

The scripts in `scripts/` are called by shared workflows and, where needed,
by other repositories' pinned checkouts of Package Feed. Not every script is
a command for a release engineer to run manually. Check its callers and
command-line interface before changing it.

### Source and version identities

| Script | Responsibility |
| --- | --- |
| [release_history.py](../../scripts/release_history.py) | Resolve the canonical released source in development history without reverse history-sync merges. |
| [release_tags.py](../../scripts/release_tags.py) | Separate exact repository tags from numeric package versions, including K2 fork prefixes. |
| [release_assets.py](../../scripts/release_assets.py) | Identify redundant standalone web downloads superseded by the K2 package payload. |
| [collect_release_requirements.py](../../scripts/collect_release_requirements.py) | Collect merged PR dependency declarations and selected source metadata. |

### Workflow dispatch and artifact retrieval

| Script | Responsibility |
| --- | --- |
| [workflow_dispatch.py](../../scripts/workflow_dispatch.py) | Dispatch the requested GitHub workflow and preserve the exact run receipt. |
| [preparation_batch.py](../../scripts/preparation_batch.py) | Start and wait for selected preparations without redispatching completed runs. |
| [candidate_artifacts.py](../../scripts/candidate_artifacts.py) | Select the exact artifact from the successful emitting job's workflow attempt. |
| [candidate_sources.py](../../scripts/candidate_sources.py) | Verify source identity, manifest, archive structure and component payload checksums. |
| [component_baseline_inputs.py](../../scripts/component_baseline_inputs.py) | Reverify staged component payloads before the read-only source collection and build steps consume them. |
| [materialize_component_baselines.py](../../scripts/materialize_component_baselines.py) | Restore an exact approved component release or draft when its CI artifact is unavailable. |
| [materialize_platform_baseline.py](../../scripts/materialize_platform_baseline.py) | Recover the exact verified Platform release assets against the approved APK repository. |
| [materialize_selected_components.py](../../scripts/materialize_selected_components.py) | Probe selected artifacts and stage exact durable replacements for expired component or Platform inputs. |

### APK packaging and publication verification

| Script | Responsibility |
| --- | --- |
| [collect_candidate_sources.py](../../scripts/collect_candidate_sources.py) | Collect the complete selected package source map for dependency review. |
| [plan_dependencies.py](../../scripts/plan_dependencies.py) | Resolve package requirements and produce the dependency plan. |
| [read_previous_feed.py](../../scripts/read_previous_feed.py) | Retrieve the exact previous signed APK repository. |
| [next_feed_tag.py](../../scripts/next_feed_tag.py) | Allocate the next APK repository snapshot number. |
| [build_feed.py](../../scripts/build_feed.py) | Build and validate unsigned APKs and repository index. |
| [sign_feed.py](../../scripts/sign_feed.py) | Sign newly built APKs and the repository index, then verify their signatures. |
| [handoff_candidate_feed.py](../../scripts/handoff_candidate_feed.py) | Verify the signed APK repository and its approval and original dispatch receipt before K2 Unlocked integration. |
| [assembly_gate.py](../../scripts/assembly_gate.py) | Verify the exact successful assembly and selected release inputs before publication. |
| [publish_prepared_components.py](../../scripts/publish_prepared_components.py) | Verify and publish exact prepared component and Platform Services assets; preserve edited draft descriptions. |

The [APK packaging guide](../apk-packaging/README.md) covers packaging-specific
inputs and validation.

## Artifact and release contracts

Use these guides when changing the data passed between shared workflows.
They are technical references, not alternative release procedures.

- [Consume candidate build artifacts](candidate-build-inputs.md): source
  descriptors, artifact selection by attempt, component materialization and
  Platform recovery.
- [Recover an approved component baseline](component-baseline-recovery.md):
  restore verified durable release assets after CI artifact expiry.
- [Keep fork release tags separate from upstream](fork-release-tags.md):
  source tag prefixes and numeric APK versions.
- [Start and wait for component preparations](preparation-batches.md):
  preparation dispatch, checkpoints and exact run IDs.
- [Hand off a prepared APK repository for firmware integration](feed-handoff.md):
  signed selections, original dispatch receipts and integration retry.
- [Publish prepared component releases](publishing-prepared-components.md):
  verify the successful firmware assembly and the required release inventory.

Preserve the exact repository, source commit, workflow revision, run and
attempt, artifact ID and checksum when transferring inputs. An expired
artifact may be restored only from its verified durable release or draft.
Do not substitute a newer version or overwrite an existing release asset.

## Verify changes to shared tooling

Run the Package Feed regression suite:

```sh
python3 -B -m unittest discover -s tests
```

When changing APK construction or dependencies, follow
[Verify packaging changes](../apk-packaging/README.md#verify-packaging-changes)
for the APK transaction tests.

Check the callers before changing an input, output, artifact schema, tag
format, or permission requirement. Verify changed and unchanged sources,
alpha/beta versus stable source selection, retry behavior, exact artifact
reuse, and rejected verification cases as applicable. Preserve existing
release behavior unless the corresponding callers are updated and reviewed.
