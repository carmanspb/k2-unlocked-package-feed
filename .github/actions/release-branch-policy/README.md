# Check release promotion paths

Use this shared action in the existing required branch-check job; retain its
job name, existing required check context, and repository protection rules.
Give the job read access to contents and pull requests.

Ordinary feature PRs enter develop. Normal main promotions still require
the same repository's develop branch and retain all existing runtime
qualification checks.

An owner-reviewed CI-only main PR uses a same-repository
`repo/ci-only-*` branch based on current main. The action verifies the
exact current base and head SHAs, complete PR file list (including the
old name of any renamed file), and the synthetic merge parents and head
tree. Every changed path must appear in the repository's explicit
`release-source/ci-only-paths.json` list.

The output `ci-only=true` is available only after the exact review scope
passes. Use it for the narrow additional CI-only control qualification,
not to skip ordinary required CI, owner review, or stable release
approval. A runtime file, model input, credential, or unlisted path
never qualifies.

No release or branch-protection setting is changed by this action.

Platform selective compatibility-check promotions additionally require a
`Promotion-Source: <40-character develop commit SHA>` trailer in the PR head
commit. This commit must be an ancestor of current develop with a successful
Develop Build & Verification workflow. Every changed file must match that
source's blob and mode. Only the public launcher, confirmation matrix, setup
tests and the reviewed promotion and host-verification controls qualify; no kernel, rootfs, updater,
installer runtime or other paths qualify.
