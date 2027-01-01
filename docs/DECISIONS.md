# Decision & action log

Decisions and actions on this project, oldest first. Owner decisions are marked **owner**; everything else is a
reversible choice made on a recommendation (owner's rule of 16 Dec 2026: no approval questions), with the owner's veto
open. Add entries with `node ../icesuite-devkit/bin/icesuite.mjs repo-check log <kind> "<text>" --why "<reason>"`.

- **2026-11-28** · decision · **owner** · The suite plan's IceTune decisions hold as written (component page,
  "Decided"): own Python service in Docker, connectors for every source, code connectors isolated in a connector
  runner behind an egress gateway, GPL-3.0, repositories `icetune` and `icetune-jellyfin`, images on GitHub Container
  Registry, client API versioned in the URL, Jellyfin 12.x only — _why:_ IceTune Development Plan, 28 Nov 2026
- **2026-12-30** · decision · **owner** · Start F1 now: its one dependency, the brand kit, is done — _why:_ "Start
  phases that are scheduled for later if they already have their dependencies completed" (relayed by the coordinating
  session)
- **2026-12-31** · action · Repository created locally on `p0/repository`: GPL-3.0, public identity repo-locally,
  devkit 1.3.2 pinned (the current release), standards vendored from the masters (PII Redaction v1.2, Repo Structure
  v1.1, Token Usage v1.4, VM Lab v1.6), devkit shims for the lab and the PII scan — _why:_ F1 brief, step 1
- **2026-12-31** · decision · session (owner may veto) · Builds, tests and containers run only in the lab guest
  `lab-icetune-main` (or in CI once the GitHub repository exists), never on the host; the guest starts only after the
  coordinating session gives it the lab's shared slot — _why:_ F1 brief's rules and the coordinator's lab queue
- **2026-12-31** · decision · session (owner may veto) · No CLAUDE.md in the repository yet; a proposal is in
  `docs/handoff/CLAUDE.md.proposal` for the owner — _why:_ the brief says not to write CLAUDE.md, only propose it
- **2026-12-31** · decision · **owner** · CLAUDE.md approved and in force (icetune#5, relayed by the coordinating
  session); this closes the entry above, and the proposal file is removed — _why:_ owner's approval, 31 Dec 2026
- **2026-12-31** · action · Creating `Stealthx3/icetune` on GitHub is the owner's; asked through the coordinating
  session — _why:_ owner-only step
- **2026-12-31** · action · **owner** · `Stealthx3/icetune` created on GitHub, public ("Create both", relayed by the
  coordinating session); reviewed `main` pushed by the coordinating session — _why:_ owner-only step
- **2026-12-31** · decision · session (owner may veto) · CI: PII scan of the tree and history (devkit installed from
  its release with a checked SHA-256), ruff, pytest, and the contract checks (manifest schema, its examples and
  refused examples, the OpenAPI description) when those files exist; actions pinned by full SHA, read-only token,
  no persisted credentials. Container build and smoke run join with the image in F1 — _why:_ coordinator's CI request;
  CI is an allowed place to build and test (F1 brief)
- **2026-12-31** · decision · session (owner may veto) · Built-in code connectors run in the connector runner, like
  custom ones. IceTune's admin and client APIs must not answer on the `connectors` network, and each connector process
  gets its own user id — _why:_ the spike's rule, fixed before the run: the runner adds 26 µs to a resolve (limit
  1 ms) and relays about 2,500 MB/s (minimum 50), while a hostile connector in IceTune's own container reached the
  vault file, IceTune's secrets and the outside directly. The runner stopped all three but still reached the admin API
  (`spike/connector-runner/README.md`). The way outside was tried by name only, so failed name lookup alone would
  explain that result; F1's isolation test also tries addresses
- **2026-12-31** · decision · coordinating session (owner may veto) · Connector manifest: a new field raises the
  connector API's minor; the connector returns content URLs and IceTune fetches them through the gateway, while the
  connector's process reaches only `hosts` and `setting:` hosts; secrets carry over only through a confirmed Update;
  the gateway's host, address and redirect checks move from F3 to F2 — _why:_ second review of icetune#3: a radio
  connector's secret must not be able to reach any other host directly, and F2's playlists connector needs open hosts
- **2026-12-31** · decision · coordinating session (owner may veto) · In the connector runner, a small launcher starts
  each connector under a user id of its own and then drops every right for good. If the isolation test shows that one
  connector can still reach another's memory, files or port, each connector gets its own container instead — _why:_
  one container per connector asks too much of a home server; the proof comes before anything is built on it
- **2026-12-31** · decision · session (owner may veto) · The runner gets no network (`network_mode: none`) instead of
  an internal one. Connectors reach the gateway through a loopback socket that the launcher hands to IceTune, and
  IceTune commands the launcher over a Unix socket on a shared volume (built and tested in icetune#8) — _why:_ on an
  internal network the admin port and the Docker host's bridge address stay reachable unless each is closed separately
- **2026-12-31** · decision · coordinating session (owner may veto) · A connector is one process: the runner's filter
  refuses a second one, and the launcher ends it by process id as root and waits for the kernel's confirmation. A
  source that needs a program of its own gets a service of IceTune's instead. None of the planned sources does
  (`docs/RUNNER.md`) — _why:_ review of icetune#8: a helper running under the connector's own user id could be killed
  or frozen by it, so a connector could outlive Stop and reach the next one in its slot
- **2026-12-31** · decision · coordinating session (owner may veto) · `start` names the connector's own package
  directory and nothing else is added — _why:_ with every connector's directory on the path, one package could replace
  another's code and get its secrets
- **2026-12-31** · decision · coordinating session (owner may veto) · CPU shares per connector wait until custom
  connectors (0.4) — _why:_ F1 to 0.3 run built-in connectors only
- **2026-12-31** · decision · session (owner may veto) · Connector API 0.1: connectors are Python classes with coroutine
  methods, answer with plain data, and name a file or URL instead of sending the audio. Only a live stream they hold
  open themselves goes through their channel (`docs/CONNECTOR-API.md`) — _why:_ audio that IceTune fetches itself needs
  no copying through a second process, and its address can be checked; it stays changeable until it is frozen at 1.0
- **2026-12-31** · decision · session (owner may veto) · IceTune starts no more connectors than the runner's memory
  holds, less 96 MB for the launcher and scratch files: each counts with its manifest's `memory_mb` — _why:_ when the container runs full, the kernel may end an honest
  connector
- **2026-12-31** · decision · coordinating session (owner may veto) · Accepted as a limit: two connectors that want to
  can pass each other data (`docs/RUNNER.md` lists the ways) — _why:_ hiding processes from each other needs
  `SYS_ADMIN` in the launcher, and would close only some of the ways
- **2026-12-31** · decision · coordinating session (owner may veto) · A connector's unexpected exception reaches the log
  only, never a caller; a hanging connector is started again after three calls in a row; one bad item doesn't cost the
  page — _why:_ the review of icetune#10; exception texts often hold addresses with keys
- **2027-01-01** · decision · coordinating session (owner may veto) · A connector gets at least 32 MB (`memory_mb`) —
  _why:_ an empty one fails to start with 16 MB and works from 20
- **2027-01-01** · decision · coordinating session (owner may veto) · Slow starts under load are settled together with the
  CPU shares (0.4); until then `docs/RUNNER.md` gives the measured times — _why:_ F1 to 0.3 run built-in connectors only
- **2027-01-01** · decision · session (owner may veto) · Client API revision 5 settles what the connector runtime left
  open: short pages, failures that never look like an empty list, cursors and stream URLs after a restart, time limits,
  and no connector text in headers (`docs/proposals/client-api-v1.md`) — _why:_ other apps will depend on it, and the
  server would otherwise settle these points by accident
- **2027-01-01** · decision · session (owner may veto) · The client API's server uses aiohttp — _why:_ the egress gateway
  (F2) needs an HTTP client that connects to an address IceTune has checked, and aiohttp is both in one package
- **2027-01-01** · decision · session (owner may veto) · Two SQLite files on the data volume: `config.db` (clients,
  connector instances) and `register.db` (every item id ever given out) — _why:_ the register can't be derived again, so
  nothing that rebuilds data may touch it
- **2027-01-01** · decision · session (owner may veto) · `python -m icetune client` and `instance` manage clients and
  connector instances until the admin panel does; secret settings are refused there — _why:_ the API needs a first token,
  and a command line ends up in the shell's history
- **2027-01-01** · decision · coordinating session (owner may veto) · A list stays `partial` to its end once an instance
  failed or all entries of one of its pages were refused, and an app must not remove anything because of such a list
  (client API revision 6) — _why:_ an app that syncs would take the gap for a removal
- **2027-01-01** · decision · session (owner may veto) · An instance that can't start stays in every list as failed —
  _why:_ an update that drops a connector would otherwise look as if everything it had were gone
- **2027-01-01** · decision · session (owner may veto) · Both database files carry a version, and IceTune refuses a newer
  one; a client has at most 32 open audio responses; an idle connection ends after 75 seconds — _why:_ the review of
  icetune#12; an older IceTune could damage a newer file, and one client could hold up the others
- **2027-01-01** · decision · session (owner may veto) · The image is one layer, copied from the finished file system —
  _why:_ pip and other removed parts would otherwise still be shipped in a layer below, and the third-party notice
  wouldn't describe everything
- **2027-01-01** · decision · session (owner may veto) · The isolation test runs on the image's own base and with the
  runner settings of `compose.yaml`; a test compares them — _why:_ it should prove something about what ships
- **2027-01-01** · decision · session (owner may veto) · A client at its limit of 32 open audio responses loses the one
  whose listener is slowest, if it takes nothing or less than 256 KiB in a minute — _why:_ players left paused would lock
  it out for up to a day, and a minute spares a player that only has a full buffer
- **2027-01-01** · decision · coordinating session (owner may veto) · Each released image gets the matching source packages
  of its copyleft parts as files beside the release, not only links; IceTune collects all of Debian's (`release-files`
  workflow, which publishes nothing) — _why:_ a link depends on someone else's server, and sorting Debian's packages by
  licence would be one more thing to get wrong
- **2027-01-01** · decision · session (owner may veto) · With data it can't use, IceTune names the file, keeps running
  without serving and tries again every 10 seconds — _why:_ ending would make Docker start it over and over
- **2027-01-01** · decision · coordinating session (owner may veto) · The runner refuses the host's process and IPC
  namespaces, and host folders in place of its own `/dev/shm` and `/dev/pts`, before it changes anything — _why:_ it
  closes these places to other users, which would have taken shared memory away from the host's programs (review of
  icetune#14)
- **2027-01-01** · decision · coordinating session (owner may veto) · Files for a release come only from a run of
  `release-files` started by hand on the release commit — _why:_ a pull request's run builds a merge commit that no
  release has
- **2027-01-01** · decision · coordinating session (owner may veto) · The admin panel has no password. A command on the
  server prints a code that works once within 15 minutes and signs a browser in for 30 days since its last use, 90 at
  most. Signing in through IceSSO comes later and needs a fresh code to be linked — _why:_ no default password to
  forget to change and none to leak; whoever can run the command controls IceTune anyway
- **2027-01-01** · decision · coordinating session (owner may veto) · The panel has a port of its own (8741), published on
  127.0.0.1; `ICETUNE_ADMIN_ADDRESS` opens it to the home network — _why:_ a proxy for the client API must not expose the
  panel, and a panel nobody opened on purpose shouldn't be reachable
- **2027-01-01** · decision · session (owner may veto) · The right code is accepted even while wrong ones are limited —
  _why:_ otherwise anybody in the network could lock the administrator out; 80 random bits can't be guessed
- **2027-01-01** · decision · session (owner may veto) · A setting of the panel that can't be right turns only the panel
  off. An address the server doesn't have still keeps Docker from starting the container; `docs/ADMIN.md` warns about it —
  _why:_ the music shouldn't stop for the panel, but one container publishes both ports
- **2027-01-01** · decision · session (owner may veto) · The panel refuses public addresses and 0.0.0.0 as
  `ICETUNE_ADMIN_ADDRESS`, and answers only to host names in its settings — _why:_ it is meant for the home network, and
  a foreign web page could otherwise reach it through the administrator's browser (DNS rebinding)
- **2027-01-01** · decision · coordinating session (owner may veto) · A panel session needs its cookie and a second key
  that the page keeps in localStorage — _why:_ cookies ignore ports, so over plain HTTP every other service on the same
  server gets them (review of icetune#15)
- **2027-01-01** · decision · session (owner may veto) · The test player is a page on the client API's own port, `/player`,
  and keeps its token only in memory — _why:_ from the same origin it needs no cross-origin rules in the API, and it uses
  nothing that another app couldn't
- **2027-01-01** · decision · session (owner may veto) · An item id always leads to the item that its own source's entry is
  in. After a split it no longer stays with the largest part — _why:_ entries an app made before a merge are right again,
  and old ids need no table that could be lost
- **2027-01-01** · decision · session (owner may veto) · A tag that isn't known is missing, never null, 0 or empty; artists
  are a list of objects — _why:_ apps must not clear tags they have, and a plain text can't get an id later
- **2027-01-01** · decision · session (owner may veto) · The connector API stays at 0.1 although `Metadata` changed —
  _why:_ nobody has written a connector for it yet, and IceTune itself isn't released
- **2027-01-01** · decision · session (owner may veto) · When any address in a connector's settings changes, even only its
  path, all its stored secrets have to be entered again — _why:_ one host can have pages of many people, and nothing says
  which secret goes to which address
- **2027-01-01** · decision · session (owner may veto) · In a `url` setting, the user name and password, every value in the
  query and random-looking parts of the path are hidden. Only certain secrets among them make IceTune refuse an address that a
  connector returns — _why:_ nobody can tell a key from a word for sure; hiding too much is harmless, refusing too much
  would stop songs
- **2027-01-01** · decision · coordinating session (owner may veto) · A hidden address that is entered again asks for the
  secrets even if it is the same, and a shortened one with “…” is refused — _why:_ the answer would otherwise tell whether a
  guess was right, and a copied “Set now” would replace the real password
- **2027-01-01** · decision · coordinating session (owner may veto) · A value in an address's query makes IceTune refuse a
  returned address only if its name and its look say that it is a secret — _why:_ `sort_key=artist` would stop songs
- **2027-01-01** · decision · coordinating session (owner may veto) · Connectors get no proxy port. They ask over their
  channel, IceTune makes the request, and the system-call filter refuses every socket. This changes the accepted plan, which
  had a port on the runner's loopback and a token for each connector — _why:_ the channel already says who asks, IceTune can
  check redirects, headers and sizes, and nothing is left to reach. The price: libraries with their own HTTP don't work
- **2027-01-01** · decision · coordinating session (owner may veto) · The gateway runs inside IceTune's process for the built-in
  connectors, and in one of its own before custom ones (0.4) — _why:_ hostile answers would otherwise be read beside tokens
- **2027-01-01** · decision · coordinating session (owner may veto) · The home's public address comes from
  `ICETUNE_OWN_NETWORKS`, also as a DynDNS name, with a warning on the panel until it is set — _why:_ IceTune asks no outside
  service. IPv6 stays out of the gateway for now
- **2027-01-01** · decision · session (owner may veto) · While the home's name has never had an address, or the setting is wrong,
  connectors reach nothing. The warning shows only once a connector uses the network — _why:_ a typing mistake mustn't open
  the home; and a warning that doesn't apply teaches people to ignore warnings
- **2027-01-01** · decision · session (owner may veto) · Connectors may send only known headers and `X-…` ones — _why:_ the
  security reading asks for a list of what is allowed; a source that needs another gets it added
- **2027-01-01** · decision · coordinating session (owner may veto) · A manifest names the `X-…` headers its connector sends, and
  any other is refused. Replaces "known headers and `X-…` ones" — _why:_ there is no end to the names that mislead a server
  behind a proxy, and a short list of what is needed can be read before adding a connector
- **2027-01-01** · decision · session (owner may veto) · One instance gets at most 16 of the 32 connections to one address and 2 of
  the 4 places for pictures — _why:_ it can't stop the others, and has still twice as many as questions at once
- **2027-01-01** · decision · coordinating session (owner may veto) · Values from the query of an address in the settings never
  make IceTune refuse a returned address, except a key of an https address on an http one. Replaces "only if its name and its
  look say that it is a secret" — _why:_ the source gave out that token itself, and its entries carry it
- **2027-01-01** · decision · coordinating session (owner may veto) · While the disk doesn't answer, open streams go on for 30
  seconds with the last answer about their client. One removed on the panel ends at once — _why:_ sound that stops because of
  a busy disk is worse for everybody than half a minute for a client that the terminal has removed
- **2027-01-01** · decision · session (owner may veto) · Each database has one thread, and what belongs together is one job on it.
  At the end IceTune waits about 7 seconds in all, then breaks the running job off — _why:_ Docker kills after 10 seconds,
  and SQLite undoes what wasn't finished
- **2027-01-01** · decision · session (owner may veto) · One client gets 8 lists, 16 single items and 16 pictures at once, and more
  wait up to 10 seconds. The plan had 4, 8 and 8 with 5 seconds — _why:_ an app's server asks for a whole household: three
  home pages at once with a source that takes a second would have met those
- **2027-01-01** · decision · coordinating session (owner may veto) · The register holds 1,000,000 entries or 2 GB. What no app has
  opened makes room, the longest unseen first — _why:_ a connector could otherwise fill the disk; an id that an app may have
  stored must keep working
- **2027-01-01** · decision · coordinating session (owner may veto) · The same instance id with the same connector brings its old
  item ids back; the panel asks first and offers a new id — _why:_ restoring a source is the usual reason, but IceTune can't
  tell another server under the same connector
- **2027-01-01** · decision · coordinating session (owner may veto) · Before a file's tables change, IceTune keeps a copy of it
  beside it, such as `register.db.version-2`. Without room for that it changes nothing and says so — _why:_ an older IceTune
  can't read the new tables, and the register can't be derived again
- **2027-01-01** · decision · session (owner may veto) · SQLite's temporary files go into the data folder, and the health check
  gives a start 10 minutes — _why:_ with 1,000,000 entries the change to tables version 3 never succeeded in the 16 MB of
  `/tmp`, and it takes one to three minutes. The price: a start that fails for good shows as "unhealthy" only after 10 minutes,
  but the log says why at once
- **2027-01-01** · decision · session (owner may veto) · What apps use may take 95 % of the register. Above that new entries are
  refused, and a list with nothing else to show answers the new 507 `register-full` — _why:_ they would be removed again at
  once, and apps would hold ids that lead nowhere; an empty list would look like "nothing found"
- **2027-01-01** · decision · coordinating session (owner may veto) · Entries of a playlist reach public addresses only, or files
  inside the playlist's folder. The home network has no exception in 0.1 and comes as the `lan` permission in 0.4. What is left
  out is counted on the panel with its reason — _why:_ playlists are strangers' files, and an entry could otherwise open what
  only the home can reach
- **2027-01-01** · decision · session (owner may veto) · An entry's id comes from its address without the parts that are tokens for
  certain. If nothing else tells two entries apart, those parts count after all. An address that has such parts belongs to its
  playlist — _why:_ favourites should survive a new order and a new token, but different entries must never become one, and
  nobody may play with somebody else's token
- **2027-01-01** · decision · session (owner may veto) · A connector can tell the administrator something on the panel (`note`) —
  _why:_ only it knows what it left out; the log alone would hardly be read
- **2027-01-01** · decision · session (owner may veto) · In a list of all instances, one whose new entries find no room in the
  register is left out of the rest of that list and named in it — _why:_ it hid everything that came after it
