# Select a release channel version

Call this action after **Calculate release version** with a full-history
checkout of the component repository. It selects a version and release state
for central release preparation. It performs read operations against Git and
the GitHub Releases API.

Pass the calculated `base-version`, its `previous-version`, and `channel`
(`alpha`, `beta`, or `stable`). During migration, supply the owner's explicit
`initial-version` when the stable baseline is absent. An initial version
cannot override an established stable baseline.

Alpha and beta numbers start at 1 for each base version and channel. Existing
Git tags and GitHub Releases, including drafts, reserve their numbers. A draft
`v1.4.0-alpha.3` therefore makes the next alpha `v1.4.0-alpha.4`, while the
first beta is `v1.4.0-beta.1`. Stable selects `v1.4.0`. For an independently
versioned service, pass `namespace`; the suffix produces a tag such as
`v1.4.0-alpha.1-k2-network` and a separate counter for that service.

Set `platform` to `true` for Platform. When the calculated major version
exceeds the previous stable major, pass the owner's
`manual-platform-version`. Automatic minor and patch selection proceeds
without this input.

The outputs include `version`, `tag`, `base-version`, `draft`, `prerelease`,
and `exists`. The release coordinator uses `draft=true` for alpha/beta and
`draft=false` for stable. Check `exists` before attempting another stable
release. Use the returned tag and source provenance consistently in build
artifacts, notes, APK preparation, and release publication.

The default token uses the caller job's permissions. Run channel allocation
in a separate job with `contents: write` so GitHub includes draft releases.
A read-only workflow token returned an empty release listing and HTTP 403 for
a known draft during the
[draft visibility check](https://github.com/carmanspb/k2-unlocked/actions/runs/47931893709).
Keep artifact build jobs at read permissions. Pass `repository` and a token
with equivalent access when calculating against another repository. The local
checkout must contain that repository's tags. Pin this shared action to a
reviewed commit. See
[GitHub's release listing permissions](https://docs.github.com/en/rest/releases/releases#list-releases).

The release coordinator must serialize preparations for a repository and
channel through workflow concurrency. Selection does not reserve the tag.
A failed candidate that should keep its number reserved needs a retained
draft or tag. Rebuilding a candidate uses its previously recorded version
instead of allocating another number.

Run the focused checks from Package Feed.

```sh
python3 -B -m unittest discover -s tests -p test_release_channel.py -v
```

## Fork tag ownership

Set `tag-prefix: k2-v` for forks whose upstream owns `v` tags. The returned
`version` stays numeric, for example `1.0.0-alpha.4`; `tag` includes the prefix.
The first K2 version still requires `initial-version`. Existing legacy `v`
Releases in this repository reserve prerelease sequence numbers during migration;
unowned upstream Git tags do not reserve those legacy counters. Future stable
calculations use only the configured prefix. The default prefix and independently
versioned service namespaces remain unchanged.
