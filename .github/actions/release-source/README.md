# Verify a release source

Use this action in component release workflows to resolve the source commit
for version calculation, artifact reuse, release notes, and the stable tag.
Give the workflow `contents: read` and `pull-requests: read`. Pin the action
to a reviewed Package Feed commit and pass `channel` as `stable`, `alpha`, or
`beta`.

Alpha and beta workflows must execute on `develop`. Their `source-sha` and
`workflow-sha` outputs both identify the workflow commit.

Stable workflows must execute on `main`. During migration, the action accepts
an exact common head only when authoritative `main` and `develop` references
both equal the workflow SHA and no develop promotion exists to normalize. A valid
promotion always keeps its canonical develop parent. No dummy commit or empty promotion PR is needed.
Equal trees, one matching reference, or a different workflow SHA cannot use
this path.

Otherwise, the action verifies a merged
same-repository `develop` to `main` pull request with exactly two merge
parents. The complete merge tree must match the promoted second parent.
The workflow commit must remain reachable from current `main`, and the
promoted source must remain reachable from current `develop`. Squash,
rebase, fork, rewritten history, and conflict-resolution changes fail this
check.

Use `source-sha` for the canonical stable tag and record `workflow-sha`
separately in provenance. Check out `source-sha` before building, or pass it
as the `source-sha` input to the shared `release-version` action. A stable
tag on the promoted source remains reachable from develop, so subsequent
candidate versions find the stable baseline without a history-sync merge
or a second stable tag. Verify that an existing tag identifies this exact
source before reusing it.

The action verifies source identity. Your publication workflow still needs
to verify the selected artifact digest, successful validation run, approved
version, and applicable environment approvals before publishing.

The consumer SDK offers `stable_source(..., historical_bootstrap=True)` for
previously prepared snapshots. It keeps normal promotion validation first.
When no promotion exists, the exact workflow commit must remain an ancestor
of both authoritative branches. Candidate loading enables this path only for
`source_commit == workflow_commit`, after trusted run and artifact validation.
This does not enable new version allocation from arbitrary historical main
commits or hide invalid promotion parents or trees.
