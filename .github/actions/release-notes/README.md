# Generate categorized release notes

Check out the component repository with its full history and tags before
running this action. Set `version` to the intended release tag and
`source-sha` to the exact source recorded in the prepared artifact manifest.
The default source is the workflow commit for existing callers.

The action writes `release-notes.md` using the shared categorized template.
It includes merged pull requests whose merge commits belong to the selected
source range and classifies their Conventional Commit titles, independent of
PR labels. Use
`starting-tag` to choose a published baseline explicitly; otherwise it selects
the most recently published stable release with a compatible baseline.

## PR titles and categories

| Conventional header | Release notes section |
| --- | --- |
| `feat:` or `feat(scope):` | New Features |
| `perf:` or `perf(scope):` | Improvements |
| `fix:` or `fix(scope):` | Bug Fixes |
| Header with `!` or `BREAKING CHANGE:` footer | Breaking Changes |

Other headers, including `ci:`, `docs:`, `test:`, `chore:`, and unclassified
titles, are omitted. The generated entry omits the conventional prefix.
Keep PR titles and merged commit headers consistent: semantic version
calculation reads the actual Git commits. Keep the breaking-change footer in
both the PR description and the merged commit body when applicable.
Existing release drafts and published notes are not rewritten. Earlier PRs
without a conventional title or breaking footer are not classified automatically.

An ordinary baseline must be an ancestor of the source. A legacy release tag
on a separate main promotion merge is also accepted when its single common
ancestor with the source has exactly the same full Git tree as the release.
This recognizes already released develop content without merging main back
into develop. Ambiguous merge bases, unrelated histories, and different trees
are rejected as baselines.

Dependency collection uses the same rule. It verifies prior metadata against
the original release commit and collects subsequent requirements from the
equivalent ancestor on develop. Existing dependency requirements remain in
the next release metadata.
