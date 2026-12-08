# Hand off a prepared feed for firmware integration

For release workflow maintainers, **Hand off approved candidate feed** connects
successful Package Feed preparation to the distribution integration proposal.
It runs after **Prepare candidate APK feed** completes and does not repeat APK
builds or create releases.

## Configure the control workflows

Merge the Feed preparation and native dispatch providers, then deploy the
distribution proposal workflow on its `main` control branch before enabling the
handoff. Configure `K2_RELEASE_APP_ID` and `K2_RELEASE_APP_PRIVATE_KEY` in Feed.
Store the App key in the `release-orchestration` environment, restrict that
environment to `main`, and configure no required reviewers. Do not expose the
key as a repository secret. The App installation needs Actions and Contents access to `k2-unlocked`.
Verification and monitoring request read permissions. Only the dispatch job
requests Actions write, restricted to the distribution repository.

## Supply the release request context

The root coordinator adds `orchestration` to the complete Feed selection. The
preparation workflow preserves this object in `candidate-package-sources`.
It contains these fields:

| Field | Value |
| --- | --- |
| `request_id` | Positive root coordinator run ID |
| `workflow_commit` | Exact root coordinator commit |
| `full_firmware` | Whether to prepare full firmware |
| `feed_release_tag` | Exact reserved feed release tag |
| `release_projects` | Selected component project names |
| `release_platform` | Whether Platform publication is selected |

Direct manual Feed preparation without `orchestration` skips this handoff.
The root request remains active only while
`refs/heads/repo/release-request-REQUEST_ID` points to `workflow_commit`.
Replace `REQUEST_ID` with the root coordinator run ID. Completed or canceled
requests skip dispatch. An active ref alone cannot authorize a manual Feed run:
the notifier also requires a successful own-main root coordinator run and its
immutable native dispatch receipt for this exact Feed run. The receipt's complete
`selection-json` must equal the stored Feed selection. Matching receipts across
root attempts are accepted; conflicting receipts fail verification.

## Verify the integration handoff

The verifier requires the exact successful own-repository `main` preparation
run from `workflow_dispatch`. It downloads the immutable selection, source map,
dependency plan, and signed Feed artifacts and checks their API digests. It
compares the full package inventory, component descriptors, Platform checksum,
approved plan digest, and resolved dependencies. It trusts the successful
protected signing workflow and checks the signed manifest, public key, index,
and APK checksums. Distribution preparation verifies signatures before opening
the integration PR.

The resulting candidate sets `release_feed: true` for its newly prepared Feed.
A root relay for an unchanged Feed sets that flag to false. The candidate has no firmware version. The distribution allocates
that version after integration. The handoff retains the root request identity,
selected component and Platform identities, exact signed Feed descriptor and
bundle checksum, and selected publication projects.

The dispatch job rechecks the active request immediately before starting
`propose-release-candidate.yml` on distribution `main`. The native dispatch
action saves GitHub's returned run ID before observing the run. A separate job
uses a fresh read token and waits up to 30 minutes for that exact proposal run.
After it succeeds, review and merge the integration PR through the existing
owner workflow.

## Recover a failed handoff

Inspect the failed callback and its saved `workflow-dispatch` receipt. Rerunning
the failed callback job reads only prior-attempt receipts from that same
callback run, verifies the entire requested selection, and resumes the accepted
proposal run. It does not dispatch a duplicate proposal while the recorded run
is active. A failed or timed-out proposal remains visible as a callback error;
the prepared Feed bundle remains available for investigation.

Run the focused verification checks from Package Feed:

```sh
python3 -B -m unittest discover -s tests -p test_feed_handoff.py
```
