![K2 Unlocked](https://raw.githubusercontent.com/carmanspb/k2-unlocked/main/assets/banner.png)

<h1 align="center"> K2 Unlocked • Package Feed </h1>

The K2 Unlocked Package Feed prepares APK packages for
[K2 Unlocked firmware](https://github.com/carmanspb/k2-unlocked). It packages services, applications, and printer
configuration for firmware assembly and routine updates on the installed
Alpine base.

## Documentation

- [APK packaging](docs/apk-packaging/README.md): Package structure, source
  layouts, dependencies, installation lifecycle, and signed APK repositories.
- [Shared CI tooling](docs/shared-ci/README.md): Common GitHub Actions,
  reusable workflows, and scripts used across K2 Unlocked repositories.

Start a full or partial release using the centralized
[K2 Unlocked release orchestration guide](https://github.com/carmanspb/k2-unlocked/tree/develop/docs/release-orchestration).
For isolated APK diagnostics, use **Build test APK feed**; its temporary
signing key and test-only output cannot be used as a production APK repository.

## License

This repository uses the [GNU General Public License, version 3](LICENSE).
Component artifacts retain their own licenses and notices.
