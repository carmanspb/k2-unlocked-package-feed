# Start component preparation

Use this action to start a configured K2 Unlocked repository's preparation
workflow on `main` or `develop`. GitHub API version `2026-03-10` returns the
created run ID directly. The action saves that ID before observing the run.
It does not wait for completion or publish a release.

```yaml
- name: Start selected component preparation
  id: preparation
  uses: carmanspb/k2-unlocked-package-feed/.github/actions/dispatch-workflow@<reviewed-commit>
  with:
    repository: carmanspb/k2-unlocked-config
    ref: develop
    inputs-json: '{"channel":"alpha"}'
    token: ${{ steps.component-token.outputs.token }}
```

Pass a short-lived GitHub App installation token with Actions write access to
the selected repository. The default job token works only when its repository
permissions cover the target. The runner needs Python 3.11 or later and `gh`.

The action returns `run-id`, `url`, and `receipt-artifact-id`. Its artifact
`workflow-dispatch-<run-id>-<attempt>` contains `dispatched-workflow.json`,
including the repository, workflow, branch, inputs, and exact run ID. After
successful observation, the receipt also includes the workflow commit.

If observation fails after GitHub accepts the dispatch, recover this receipt
and pass its JSON as `existing-receipt-json` with the same request inputs.
The action then observes the saved run without starting another. A run with
different repository, workflow, branch, inputs, or recorded workflow commit
cannot satisfy that request. Downstream artifact validation must also verify
the source run's successful conclusion, checksums, and payload provenance.

If the dispatch response itself is lost, the action fails without retrying.
Inspect GitHub's source workflow runs before repeating that request, because
GitHub may already have accepted it. GitHub does not provide an idempotency
key for workflow dispatch.

The coordinator should wait for the returned run ID separately, using a token
that is valid when it polls. An observation timeout is not evidence that the
source build stopped. Poll the same run again; do not dispatch a replacement.
