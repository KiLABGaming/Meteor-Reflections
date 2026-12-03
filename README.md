# Meteor Reflections

<p align="center">
  <a href="https://allminecraft.net/post/5"><picture><source media="(prefers-color-scheme: dark)" srcset="https://allminecraft.net/badge/5/banner.svg?theme=dark&count=site"><source media="(prefers-color-scheme: light)" srcset="https://allminecraft.net/badge/5/banner.svg?theme=light&count=site"><img alt="Download on AllMinecraft" src="https://allminecraft.net/badge/5/banner.svg?theme=dark&count=site" width="420" height="84"></picture></a>
</p>

**Every [Meteor Client](https://github.com/MeteorDevelopment/meteor-client) build, kept after a newer one replaces it.**

[meteorclient.com](https://meteorclient.com) only offers the newest dev build of each Minecraft version. When
**[Meteor Development](https://github.com/MeteorDevelopment)** publishes a new build, the one before it disappears
from their site and their Maven, so if it breaks something there's nothing to go back to. This repo keeps every
build they publish, plus the full releases for Minecraft 1.19.3 to 1.21.3 the site no longer lists, in one safe place.

**If your version has an official download, use that instead.** The table below tells you which to get. Older
builds of every version are on the [Releases](https://github.com/KiLABGaming/Meteor-Reflections/releases) page.

## Which version do I download?

<!-- version-table:start -->
<!-- version-table:end -->

The table updates itself every hour.

## Install

1. Open the release for your Minecraft version.
2. Download the jar: `meteor-client-….jar`. Meteor Client runs on Fabric Loader and doesn't need Fabric API.
3. Put it in your `.minecraft/mods` folder, start the game and press `Right Shift` to open the menu.

Many servers don't allow Meteor Client. Check the rules first.

## Is it safe?

- Every jar is an **exact copy** of Meteor's original. Each one is checked against the SHA-512 on their Maven
  before it's published, and each release lists the SHA-256 so you can check it yourself.
- Nothing is modified or rebuilt.
- Each release's **Source code** download is the exact Meteor Client code it was built from: the commit recorded
  inside the jar, or Meteor's own git tag for full releases. The `source/<branch>` branches hold that code with
  full history.

## Credits

All builds are made by **[Meteor Development](https://github.com/MeteorDevelopment)**
([MeteorDevelopment/meteor-client](https://github.com/MeteorDevelopment/meteor-client)). Meteor Client is made by the
[Meteor Client developers](https://github.com/MeteorDevelopment/meteor-client/graphs/contributors). This repo only
collects Meteor's builds automatically and isn't affiliated with them.

## License

Meteor Client is licensed under the [GNU GPL-3.0](LICENSE).
