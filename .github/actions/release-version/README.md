# Calculate a release version

Use this action in a component build workflow to calculate its next base
version. It executes Git Semantic Version v6.0.7 at a fixed commit. Check out
the component repository with `fetch-depth: 0` and
`persist-credentials: false` before invoking the action. Run it from the
repository root with read access to its contents.

Pin the reference to this shared action to a reviewed Package Feed commit.
Pass `change-path` with all shipped source, packaging, shared libraries, and
build recipe paths that affect the payload. Use `namespace` for an independently
versioned service. Its stable baseline tags have the form
`v1.2.3-network` for namespace `network`. A repository-wide baseline uses
`v1.2.3`. Alternatively, pass a separate `tag-prefix` for each independently
released package. Print Watch uses `bed-debris-v` and `failed-print-v` with
their own payload paths. The owner chooses each initial version when that tag
family has no baseline. Existing tags and verified drafts supply subsequent
baselines for that package.

## Version rules

Conventional Commit messages determine the highest bump since the latest reachable release in the same tag family, including prereleases. `feat:` selects minor. A `!` after the type or scope, or a
`BREAKING CHANGE:` footer, selects major. Other included commits select patch.
The default change paths exclude root Markdown files, `docs/`, and `.agents/`.
Nested Markdown remains a release input because applications can ship prompts
and templates in those files. Build
recipe changes remain eligible for a patch regardless of their commit prefix.
When you supply explicit change paths, include every relevant shared input
and exclude documentation paths that do not affect the payload.

The action examines commit bodies and includes version signals from merge
commits that change the selected payload relative to their first parent.
Configure squash merges to retain the Conventional Commit title and relevant
description.
Promotion merges must preserve the original commits in the release branch.
Use the [release source action](../release-source/README.md) to verify stable
promotions. Pass its `source-sha` output to this action to calculate from
the byte-identical promoted source while the workflow runs on main. The
optional `source-sha` input accepts `HEAD` (the default) or a full lowercase
40-character commit SHA. Create the canonical stable tag on that source.
Changes outside `change-path` do not change an independent service version.
Include shared paths for every service that depends on them.

## Outputs and release integration

The action metadata lists all outputs. Use `version` as the base numeric
version and `tag` as its stable tag. Inspect `changed` and `is-tagged` before
requesting another release. Record `source-sha`, `previous-sha`, and
`previous-version` with the build provenance.

A newer alpha or beta supersedes an older stable release. When alpha and beta
share a numeric version, the latest source on a single line of history
supplies the baseline. An unchanged promotion keeps its numeric version. A
stable tag supersedes prereleases of the same version. Enable
`include-drafts: true` in trusted preparation jobs with contents write
permission to include untagged prerelease drafts. The action calculates the
highest bump since that source and removes its temporary local baseline tag.

Allocate channel suffixes independently for each numeric version. The upstream
`increment` output counts commits. Platform publication requires explicit
owner selection when `change` is `major`.

## Verify the integration

The **Verify shared version calculation** workflow executes the pinned
calculator against real Git histories covering patch, minor, major, ignored
documentation, independent service paths, and alpha/beta baseline selection.
To run those tests locally, check out the pinned upstream commit and install
Node.js 24 and PyYAML 6.0.3. Set `K2_SEMANTIC_VERSION_SOURCE` to that checkout
and run the following command from Package Feed.

```sh
python3 -B -m unittest discover -s tests -p test_release_version_action.py -v
```

All integration tests must pass. The ordinary unit suite skips these
external-calculator tests when the environment variable is absent.

## Fork tag ownership

Pass `tag-prefix: k2-v` for a fork that retains upstream `v` tags. The pinned
native calculator then uses only `k2-v` stable tags as its baseline. Upstream
tags stay visible and cannot silently select the first K2 version. An absent release
baseline is exposed as an empty `previous-version`, even though the native
calculator reports its internal `0.0.0` sentinel. A real tagged `0.0.0` remains
a baseline. Set the owner-selected initial version in the channel allocator.
