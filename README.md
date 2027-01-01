# IceTune

IceTune is IceSuite's self-hosted audio streaming aggregator, run as a Docker container. It gathers music, radio and
podcasts from open archives, your own media servers, streaming services and your playlists into one matched library
that any client can stream from through one versioned API. Its first client is IceTune-Jellyfin, a Jellyfin 12.x
plug-in in its own repository. Sources plug in as connectors, so adding a source never touches the library, matching
or playback code.

**Status:** early development, foundation milestone F1 (skeleton and contract). Nothing is released.

## Goals

- One container and one client API (`/api/v1`, described in OpenAPI) that any client can use, with a token per client.
- Every source is a connector with a manifest; built-in and custom connectors load the same way, and code connectors
  run isolated, reaching the internet only through IceTune's egress gateway.
- Every shared feature is proved on reference sources (a fixture provider and admin playlists) before any outside
  service is added. Done for 0.1 alpha when the four foundation exit checks pass on them.

## Screenshots

![Mockup: IceTune's test player listing fixture items with their source formats](docs/images/test-player-mockup.svg)

*Mockup*

## Features

Planned for F1:

- IceTune image with a read-only root filesystem
- Client API for search, resolve, import, metadata, segments, downloads and recordings, reporting the source format on
  every stream
- Connector runtime, manifest format and SDK, with capability flags; a fixture provider as the first connector
- Test player and a minimal admin panel

## Documentation

- [Container image](docs/IMAGE.md): build it, start it, try it in the test player, what is in it
- [Items](docs/ITEMS.md): their fields, sources and ids, for apps and connectors
- [Admin panel](docs/ADMIN.md): sign in, open it to your home network
- [Playlists](docs/PLAYLISTS.md): from an address or files, which entries work, what to do with the others
- [Plan](docs/PLAN.md)
- [Decision & action log](docs/DECISIONS.md)
- [Changelog](docs/CHANGELOG.md)
- [Lab](docs/LAB.md) and [usage plan](docs/USAGE-PLAN.md)

## Licence

GPL-3.0-or-later; see [LICENSE](LICENSE).
