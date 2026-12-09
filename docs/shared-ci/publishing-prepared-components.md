# Publish prepared component releases

Use **Publish assembled component releases** after K2 Unlocked has validated
the selected signed feed. This workflow publishes prepared component and
Platform Services assets. The distribution owns firmware publication;
Platform has its own publisher using the shared assembly gate.

## Before you begin

Complete the centralized [release pipeline setup](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/release-orchestration/setup/release-setup.md).
Verification uses Contents, Actions, and Pull requests read access.
Publication requests Contents write access only in the selected component
repositories. Callers can supply a scoped `release-token` or the protected
App key for the called job to mint its own tokens.

Prepare candidates with the component preparation workflow or the Services
preparation workflow. Services candidates must include the explicit
`release_required` decision in `candidate-build.json`. Commit the complete
selection through the distribution integration PR and run
**02 Assemble selected firmware candidate**. For stable releases, merge the
reviewed develop-to-main promotion before publishing.

## Run publication

The normal release flow invokes publication through **03 Finalize approved
release** in K2 Unlocked. Use the standalone workflow only for an authorized
recovery of a verified assembly, not to bypass the release approval steps.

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
Feed commit and pass one of those secret options from the release orchestration workflow.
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
