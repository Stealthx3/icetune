# IceTune: plan

From the suite's IceTune Development Plan (component page, 28 Nov 2026), Foundation section. Readiness gates decide
when each milestone starts; there are no dates. The platform gate after F4 needs all four exit checks to pass on the
reference sources (the fixture provider and admin playlists), and marks the 0.1 alpha. Sources by difficulty (1.0,
2.0, 3.0) and IceTune-Jellyfin follow after the gate and get their own sections then.

## P0 Repository
- [x] Local repository: GPL-3.0, public identity repo-locally, standards vendored, devkit 1.3.2 pinned
- [x] `Stealthx3/icetune` on GitHub (owner, 31 Dec)
- [x] CI there (PII scan, lint, tests, contract checks; the container build joins with F1)

## F1 Skeleton and contract
- [x] Spike: built-in code connectors run in the connector runner (31 Dec, `spike/connector-runner/README.md`)
- [x] Connector launcher and its isolation test: a user id per connector, no network, only the gateway in reach, and
      a positive control for every refusal (`docs/RUNNER.md`, `tests/isolation`)
- [x] IceTune Docker image (`docs/IMAGE.md`): Python, read-only root filesystem; a third-party notice, with the licence text of the
      Public Suffix List package (MPL-2.0) and where its source is. Each release raises that package
- [x] Client API, OpenAPI, versioned in the URL (`/api/v1`): search, resolve, import, metadata, segments, downloads and
      recordings; the source format on every stream. Import, segments, downloads and recordings answer 501 until F3 and
      F4, as the contract says
- [x] A token per client
- [x] Connector runtime, manifest format and SDK, with capability flags (search, browse, resolve, live, download,
      import; the last two get their operations in F4 and F3)
- [x] Fixture provider as the first connector (local test files with known tags)
- [x] Minimal admin panel: apps' tokens, connector instances and their state
- [x] Test player
- [ ] CI that builds the image; test builds to the IceSuite test repository, release images to GitHub Container
      Registry (needs the GitHub repository). The release step itself refuses an image whose notice says `unknown`, and
      takes files only from a `release-files` run started by hand on the release commit (rules from `docs/IMAGE.md`)
- [x] Exit check: the container starts from its image, and the test player connects with its token and lists fixture
      items (1 Jan, `docs/EXIT-CHECKS.md`)

## F2 Library and playback
- [x] Item schema (`docs/ITEMS.md`): artists, album, track number and more as optional fields of list entries; a register
      of each source's entries that can join them into one item and split them again with stable ids
- [ ] Joining entries by exact ids (ISRC and MBID clusters). An ISRC alone isn't enough: the release has to fit as well.
      Comes with the choice of source. Before the first join (review of icetune#20): take `mbid` together key by key, with
      `release`, `track` and `release_group` from the same source as the album; and let sources that are still there
      decide title, tags and picture, not one that is gone
- [ ] Per-user library manifest with a change feed clients sync from
- [ ] Tokened stream endpoint (F1 has it for files and held streams; addresses need the gateway): reports the source format, accepts a requested output format
- [ ] Play-time source selection with runtime fallback to the next source
- [ ] Radio tuner: M3U and XMLTV radio lists in, one shared upstream connection per station, one M3U playlist out with
      a built-in XMLTV guide
- [ ] Artwork behind an address: the register must not keep one that holds a key
- [x] Egress gateway, first part (`docs/EGRESS.md`): declared and open hosts, address checks with pinning, and every
      redirect checked again. Connectors ask over their channel; the runner's port is gone
- [x] Before any connector gets network access: the admin panel asks for a stored secret again when the address it goes
      to changes. Otherwise a stolen session could have it sent elsewhere (review of icetune#15)
- [x] A password or key inside a `url` setting is a secret
- [x] **Gate** before the first connector that uses the network, and before the client API plays or shows anything from an
      address (review of icetune#22): the warning about the home's address ends only with a public one; no instance can
      use up what all share; no address in the log; audio and pictures survive a redirect to nonsense
- [x] Before the playlists connector (review of icetune#21): a playlist's entries on other hosts may carry its own token,
      except over http when its address is https
- [ ] With the panel's Update step for connectors: it drops a stored value whose setting changes from secret to another type,
      which would otherwise be shown (review of icetune#21)
- [ ] Before the first connector with a wildcard host: the manifest says which setting goes into the host name. Until then
      any changed text, choice or number asks for the stored secrets
- [x] Admin M3U, PLS and XSPF playlists as the first real source (`docs/PLAYLISTS.md`), from an address or a folder of files.
      Playing their addresses comes with the stream endpoint
- [ ] Before 0.4 (review of icetune#27): a limit on how many notes of a connector are taken in, as for log lines; and 200
      playlist files with long texts can exceed the connector's 128 MB
- [ ] Later for playlists: upload on the panel; search; playlists within playlists; HLS; the home network with the `lan`
      permission (0.4)
- [x] Before audio is served to several people: read and write the databases outside the event loop, so that a slow disk
      or a lock doesn't stall the sound
- [x] Request limits for each client, with artwork and searches at once, and a limit on the register's size. An id that a
      list still holds and the register no longer does makes that list `partial`. Limits over time come in F3
- [x] An instance id that is used again for another connector must not make old item ids point to that one
- [ ] An audio file that hangs on the extensions volume mustn't hold up IceTune's end until Docker kills it (review of
      icetune#25; harmless for now, since it only reads)
- [ ] Before 0.4 or the first large source (review of icetune#26): a share of the kept entries for each client, and a way on the
      panel to let go of a removed connector's entries. Until then one client can fill the register for good
- [ ] Before 0.4 or the first large source (review of icetune#26): the panel asks also when an instance gets another server's
      address, because its old item ids would lead there; and two tokens together mustn't hold all places for pictures
- [ ] Before 0.4 (second review of icetune#26): entries that apps have opened may still grow, and the register doesn't measure
      them then, so a few thousand large ones fill it for everybody; the panel's text on a full register offers no remedy; the
      terminal shows no progress while it copies the databases
- [ ] When a connector's channel closes while it answers, the SDK prints "Task exception was never retrieved"
      (`ConnectionResetError`). Harmless, but connector authors would look for a fault of their own (review of icetune#26)
- [ ] Exit check: fixture and playlist items play from the stream endpoint in the test player and a standalone media
      player; a failing source falls back to the next

## F3 Identity, metadata and limits
- [ ] Matching ladder (ISRC, MBID, AcoustID, fuzzy)
- [ ] MusicBrainz, Cover Art Archive and LRCLIB clients
- [ ] Chromaprint fingerprinting, including rolling identification of live radio, with a metadata lookup after each
      match
- [ ] Background enrichment queue; review queue with merge and split
- [ ] Egress gateway, the rest: per-connector token buckets, request coalescing, Retry-After,
      exponential backoff with jitter, circuit breakers
- [ ] Metadata caches tiered by volatility (no audio)
- [ ] Playlist-file import (M3U, XSPF, CSV exports)
- [ ] Exit check: fixture tracks gain MBIDs, art and lyrics with no lookups on the playback path; an imported playlist
      file resolves and its match rate is recorded

## F4 Users, downloads and segments
- [ ] Per-user credential vault and connector permissions
- [ ] Admin connector order with per-user override
- [ ] Download and recording jobs: flags, licence and caps checked, tags written in transit, format conversion in
      memory, confirmed saves recorded in a per-client holdings list
- [ ] Segment storage and API
- [ ] Wanted list with purchase links
- [ ] Health and quota status
- [ ] Full admin panel: users, Connectors page with settings forms generated from each manifest, health, match review
- [ ] Review screen and Connectors page show a connector's id next to its name: names may look alike, ids are unique
- [ ] Exit check: a download job relays a tagged file, resumes after an interruption where the source allows, leaves
      nothing on IceTune's disk, converts FLAC to Opus with tags intact, reserves the source's cap when it is made,
      counts from the first audio byte sent and releases it only if none was; a test ad segment is returned with its item; a second user sees only the
      connectors they're allowed

## Before custom connectors (0.4)
- [ ] **Gate:** the egress gateway runs in a process of its own without the data volume, so that hostile answers aren't
      read beside tokens and secrets (security reading of 1 Jan 2027)
- [ ] The review screen says of a connector with `content` that it can send anything it knows to anybody, its secrets
      included, as the panel's form does now
- [ ] The `X-…` headers a manifest may name: a list of what is allowed instead of one of what isn't (review of icetune#23)
- [ ] A connector that brings the runner down is slowed like one that crashes: today the delays start anew when the
      runner itself dies
- [ ] CPU shares per connector (ruling of 31 Dec), and with them slow starts under load: with six busy connectors a
      first answer took 21 to 50 seconds, and IceTune gives up after 30
- [ ] A channel with more than a fixed amount of unsent data ends: today one log line every 20 seconds keeps a connector
      "ok" while it reads nothing
- [ ] The rate limit counts small audio pieces and the size of file answers too, not only JSON messages
- [ ] Guest tests for these: 1-byte pieces; 200 file questions a second; a connector that logs but never reads, under
      steady calls

## Platform gate (owner)
- [ ] All four exit checks pass on the reference sources: the 0.1 alpha
