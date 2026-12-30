# Verify the channel-selected release source

Release preparation workflows execute on `main` and receive the explicit
`channel` workflow-dispatch input. Use the shared release-source action
from the resolved Package Feed main revision. Alpha and beta select the
current develop commit; stable selects the exact main workflow commit.

The action records the source identity once per run:

- `source-sha`: actual checked-out host source selected by the channel.
- `release-sha`: canonical release version and tag source. This equals the
  selected source for alpha and beta. Stable retains the verified develop
  parent of its reviewed promotion, keeping existing stable tags reachable
  from develop without a second tag or history rewrite.
- `source-branch`, `workflow-sha`, `workflow-ref`: selected branch and
  independent main workflow identity.
- `source-receipt`: exact `release-source.json` file to include in the
  candidate artifact. The action restores its verified run checkpoint on
  retries rather than selecting a new branch head.

Stable verifies the same-repository two-parent develop-to-main promotion
and exact matching full trees. A selected main commit following that
promotion is accepted only through reviewed same-repository main PRs
whose complete changed-path set is explicitly approved in
`ci-only-paths.json`. Renames include both paths. Existing common-head
bootstrap rules are unchanged. A runtime change cannot use this exception.

Use the canonical release SHA for version calculation, dependency
metadata, and release tags. Build from the actual selected checkout.
Current stable CI-only changes cannot modify payload inputs independently
of the canonical release identity. Existing historical receipts retain
their original validation rules; no published source, tag or signed
artifact is rewritten.

Publication still requires the approved version, exact artifact digest,
successful trusted run and applicable environment approval.
