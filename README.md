![K2 Unlocked](https://raw.githubusercontent.com/carmanspb/k2-unlocked/main/assets/banner.png)

<h1 align="center"> K2 Unlocked • Package Feed </h1>

The K2 Unlocked Package Feed prepares APK packages for
[K2 Unlocked firmware](https://github.com/carmanspb/k2-unlocked). It packages services, applications, and printer
configuration for firmware assembly and routine updates on the installed
Alpine base.

## Prepare and publish releases

Start routine releases through the root coordinator in `k2-unlocked`. Package
Feed verifies the selected component and Platform artifacts, waits for dependency
approval, and prepares signed candidates for distribution integration. Publishing
uses the validated integration and finalization flow. See
[approved candidate preparation](docs/approved-candidate-feed.md) and
[firmware integration handoff](docs/feed-handoff.md).

**Build test APK feed** remains available for isolated diagnostics. It uses a
temporary signing key, marks the bundle test-only, and never creates a release.
The retired production build/sign/publish and component metadata-PR workflows
cannot bypass the root flow. GitHub Pages publication remains a separate manual
action.

## License

This repository uses the [GNU General Public License, version 3](LICENSE).
Component artifacts retain their own licenses and notices.
