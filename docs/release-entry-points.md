# Use the coordinated release entry points

For release maintainers, the root coordinator is the routine entry point for
component, Platform, and full firmware releases. It selects sources, prepares
artifacts, invokes the protected dependency review, and creates the distribution
integration proposal. Finalization publishes the verified selected artifacts
after the applicable integration and promotion checks.

## Deploy before retiring legacy workflows

Deploy the root coordinator and distribution integration/finalization control
workflows on their required branches. Deploy the prepared component publisher
and remove the component repositories' callers of the old shared metadata and
publishing workflows. The owner reviews this migration before applying the
retirement PR.

Configure the App key only as a `release-orchestration` environment secret,
restricted to `main` with no required reviewers. Keep `release-dependencies`
protected by an explicit required reviewer and keep production APK signing in
`package-signing`. This setup does not add a routine approval beyond dependency
review.

## Retained workflows

Use the following entry points:

| Entry point | Purpose |
| --- | --- |
| Root release coordinator | Routine selected component, Platform, and firmware release orchestration |
| Prepare candidate APK feed | Coordinated verified sources, dependency approval, and signed preparation |
| Hand off approved candidate feed | Exact root-bound integration proposal and monitoring |
| Build test APK feed | Isolated diagnostic APKs with a temporary key and test-only marker |
| Package Feed CI | Automated metadata and APK installation checks |

The legacy production `build-feed.yml` route and shared component metadata-PR
and publishing workflows are retired. Tags and release events do not build APKs.
The diagnostic workflow has read permissions, no production key or signing
environment, and no publishing job. Candidate preparation remains nonpublishing;
only validated finalization creates production releases. GitHub Pages stays a
separate manually triggered action.

## Verify diagnostics

Run **Build test APK feed** on `main`, supplying exact published source tags when
needed. Confirm that the `test-apk-feed` artifact is marked `test_only` and uses
the temporary public key. Do not supply this diagnostic bundle for distribution
integration. For routine candidates, follow
[Prepare an approved candidate APK feed](approved-candidate-feed.md).
