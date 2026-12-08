# Start and wait for component preparations

The reusable `start-preparations.yml` workflow starts the selected repositories'
`prepare-release.yml` workflows through GitHub's native dispatch API. It returns
an immutable checkpoint artifact and the selected repository names. Call
`wait-preparations.yml` with those outputs to observe the same runs.

## Select preparations

Pass a JSON object as `request-json` with this shape:

```json
{
  "schema_version": 1,
  "request_id": 123456,
  "channel": "alpha",
  "components": ["k2-unlocked-fluidd", "k2-unlocked-config"],
  "platform": false,
  "approved_major_version": "",
  "force_rebuild": false
}
```

Set `request_id` to the calling coordinator's `github.run_id`. Component names
come from `config/projects.toml`. Alpha and beta preparations use `develop`;
stable preparations use `main`. Selecting Platform adds its preparation run.
An approved Platform major must be an exact `X.0.0` version and requires explicit
Platform selection. Initial versions remain source repository migration settings.

Configure the caller's `K2_RELEASE_APP_ID` variable and store
`K2_RELEASE_APP_PRIVATE_KEY` in its `release-orchestration` environment. Restrict
that environment to `main` and leave reviewer approval disabled, so access is
automatic for the trusted coordinator. The optional workflow-call secret remains
available for callers with an existing protected credential setup. The dispatch job requests Actions write only
on selected source repositories. Each wait job requests Actions read only.
The caller also needs contents and Actions read permission for the shared
workflow checkout and its own checkpoint artifacts.

## Resume and wait

The dispatcher compares the complete saved batch selection before resuming.
Removing every selected component cannot bypass that check. It saves each intent before its POST and each accepted run ID
before its first status read. It uploads these files even if observation fails.
Rerunning the coordinator restores checkpoints from earlier attempts of the
same run. Matching receipts resume their original runs; conflicting run IDs or
changed requests fail before another dispatch. A saved intent without a run ID
means acceptance is unknown. Inspect that source workflow before repeating it.

A wait job polls for up to 40 minutes and returns `ready=true` only when every
selected run has completed successfully with the expected workflow identity.
It returns `ready=false` while a build is still running or cannot be observed.
Chain another wait job with the same artifact ID and repository list when the
result is false. Each job mints fresh authentication, so a long preparation does
not depend on one installation token remaining valid for the whole build.
A failed or cancelled source run is reported as an error without starting a
replacement. An observation timeout never means the source build stopped.

These workflows prepare and observe artifacts. They do not create tags,
Releases, integration PRs, or GitHub Pages deployments.
