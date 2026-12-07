# K2 Unlocked Package Feed agent instructions

Package Feed is part of K2 Unlocked. Follow the
[main AGENTS.md](https://github.com/carmanspb/k2-unlocked/blob/main/AGENTS.md).
Prefer `../k2-unlocked/AGENTS.md` after verifying that the sibling's Git remote
identifies `carmanspb/k2-unlocked`. Use GitHub if the local file is unavailable.
Report when neither source is accessible.

## Package Feed rules

- Verify that `origin` identifies `carmanspb/k2-unlocked-package-feed`.
  Base standalone changes and their PRs on `main`. Use the dependency branch
  as the base for stacked work.
- Use versioned component release artifacts as inputs to APK builds. Record
  the source release, artifact checksum, and resulting APK version in the
  feed manifest.
- Keep unconditional runtime dependencies in the shared defaults. Resolve
  release-specific requirements from component release metadata and encode
  them in the consuming APK. Keep OpenRC startup order in service definitions.
- When changing APK contents or dependencies, validate installation and
  upgrades against the supported firmware base. Check that routine feed
  updates leave Alpine base packages intact.
- Prepare versioned feed bundles for K2 Unlocked. Follow the distribution's
  approval process for production signing and GitHub Pages publication.
