# Keep fork release tags separate from upstream

Fluidd, Mainsail, Klipper, and Moonraker retain upstream `v` tags. Their
`config/projects.toml` entries select `tag_prefix = "k2-v"` for new K2 tags.
Other projects keep the default `v` prefix; service namespaces are unchanged.

Package versions remain numeric, such as `1.0.0-alpha.4`. Exact release tags,
such as `k2-v1.0.0-alpha.4`, remain separate provenance fields. The shared
`release_tags.version_from_tag(tag, project)` parser validates this relationship
for candidate and durable inputs. It accepts existing legacy `v` Releases when
reading history. Pass `allow_legacy=False` when validating a new assignment.

The four forks currently have no published K2 stable Release. Their reachable
upstream stable tags are not K2 baselines. Before the first K2 release, the owner sets `K2_INITIAL_VERSION` or the preparation's `initial-version` input. The first reachable K2 prerelease then supplies the semantic baseline until the first stable release. Existing K2 prerelease names reserve their sequence numbers.
No tags need renaming or deleting.

Fetch upstream branches with `git fetch --no-tags upstream`. For a persistent
local upstream remote, set `git config remote.upstream.tagopt --no-tags`.
Keep origin's K2 tag history available for version calculation. Do not force
fetch upstream tags into K2 refs or force-push release tags. Review upstream
changes on their preserved development branch before K2 promotion.
