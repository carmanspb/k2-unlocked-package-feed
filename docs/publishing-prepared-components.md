# Publish prepared component releases

Use **Publish assembled component releases** after K2 Unlocked has validated
the selected signed feed. This workflow publishes prepared component and
Platform Services assets. The distribution owns firmware publication;
Platform has its own publisher using the shared assembly gate.

## Before you begin

Configure the K2 Release App for the selected repositories, Package Feed,
and K2 Unlocked. Verification needs contents, Actions, and pull request read
access. Publication needs contents write access only in the selected component
repositories. Jobs use the `release-orchestration` environment. Configure its deployment
branch policy for trusted control branches with automatic access and no
routine approval. Store `K2_RELEASE_APP_PRIVATE_KEY` as an environment secret;
keep `K2_RELEASE_APP_ID` as a repository variable. A coordinator call supplies a short-lived
`release-token` covering the same reads and selected writes, or pass
`K2_RELEASE_APP_PRIVATE_KEY` so the called job mints its own scoped tokens.
Tokens stay within the job that uses them.

Prepare candidates with the component preparation workflow or the Services
preparation workflow. Services candidates must include the explicit
`release_required` decision in `candidate-build.json`. Commit the complete
selection through the distribution integration PR and run
**Assemble selected firmware candidate**. For stable releases, merge the
reviewed develop-to-main promotion before publishing.

## Run publication

1. Open **Publish assembled component releases** in Package Feed Actions and
   select `main`.
2. Set `assembly-run-id` to the successful distribution assembly run ID.
3. Set `projects-json` to a JSON array of configured project names. For example:

   ```json
   ["k2-unlocked-camera", "k2-unlocked-platform-services"]
   ```
4. Run the workflow and confirm that the selected releases contain the
   prepared notes, manifests, and payload checksums. Alpha and beta remain
   drafts; stable becomes published after upload verification.

The reusable workflow takes the same inputs. Pin it to the reviewed Package
Feed commit and pass one of those secret options from the coordinator.
For resumable stable finalization, also pass the persisted `promotion-sha`
and `assembly-artifact-id`; the gate verifies that approved promotion remains
on main and refuses an artifact that differs from the checkpoint.

## Verification contract

The publisher retrieves the actual `firmware-candidate` artifact from the
trusted distribution assembly workflow. It verifies its run, source, ZIP
digest, `candidate-selection.json`, and schema-2 `assembly-inputs.json`.
Coordinated requests also require `release-identity.json` to bind the exact
raw candidate bytes, request ID, workflow source, and channel. Full firmware
identities carry the calculated distribution version and tag; component-only
identities keep those fields null.
The selected feed must identify a successful Feed preparation run and the
exact signed bundle installed during assembly. Its manifest must name the
same Platform root filesystem and exact prepared component descriptors,
versions, payload sources, and checksums.

Stable publication verifies the same-repository develop-to-main merge and
its identical promoted source through the shared source resolver. The
assembly source must belong to that promoted history. Only `docs/`,
`.agents/`, and root Markdown changes may follow assembly; a runtime,
configuration, packaging, or workflow change requires another assembly.
This permits documentation-only changes without rebuilding firmware.

For each selected prepared component, the publisher verifies the complete
flat asset inventory and retains the existing bytes and generated notes.
It skips published baseline selections and `release_required=false`.
Changed Services create the aggregate tag and, for stable releases, only
the changed service tags;
unchanged service payloads and their original sources remain in the complete
Services release. Canonical tags point to the verified artifact source,
while provenance retains the workflow commit separately.

All selected releases pass conflict checks before the first write. A retry
accepts matching tags and assets, uploads only missing draft assets, and
refuses changed notes, conflicting tags, or replaced bytes. It verifies the
complete uploaded asset set before publishing stable. Rerun the same inputs
after an interrupted upload. Resolve a conflicting version through release
planning; the workflow does not overwrite it.

Saved assembly artifact IDs must include their matching successful
`assembly-run-attempt`. The Root finalizer stores and forwards both
automatically. Calls without a saved artifact select the current successful
attempt; they do not assign a later attempt to a saved artifact ID.
