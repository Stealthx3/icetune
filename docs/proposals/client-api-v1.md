# IceTune client API v1

_Status: revision 8 (1 Jan 2027). Revision 4 was accepted on 31 Dec 2026 (icetune#4); revision 5 settled what the
connector runtime left open, revisions 6 and 7 what the server's reviews found, and revision 8 the items' fields and ids._
_Description: [`openapi/icetune-api-v1.yaml`](../../openapi/icetune-api-v1.yaml) (OpenAPI 3.1.1), version
`1.0.0-draft.8`._

## Scope

F1 says the client API covers search, resolve, import, metadata, segments, downloads and recordings. It is described
in OpenAPI, versioned in the URL (`/api/v1`), and reports the source format on every stream, with a token per client.
This proposal declares all of that now, so IceTune-Jellyfin and later clients see the shape from the start.
Milestones fill it in:

| Operation | Works from | Before then |
| --- | --- | --- |
| health, version, me, connectors, search, browse, item, resolve, stream | F1 (fixture provider) | n/a |
| metadata | F1 with the connector's own tags; F3 adds MusicBrainz, art and lyrics | n/a |
| imports | F3 | 501 |
| segments, downloads, recordings | F4 | 501 |
| art | F1 with the connector's own images; F3 adds the Cover Art Archive | n/a |
| fallback to the next source | F2 | the first source only |
| an output `format` that one of the item's sources already has | F2 | `original` only; others 422 `format-unavailable` |
| an output `format` that needs conversion | F4 | 422 `format-unavailable` |

`GET /version` lists the features that work, so a client never has to guess from IceTune's version number.

**Not declared yet:** these come as additive v1 proposals in the milestone that builds them.
- the per-user library manifest and its change feed (F2);
- favourites, play events and now playing;
- the per-client holdings list (F4);
- the wanted list (F4).

## Revision 8: the items' fields and ids

The whole picture is in [`docs/ITEMS.md`](../ITEMS.md). What changes, and why now:

- **List entries carry the tags:** `artists`, `album`, `album_artists`, `track_number`, `disc_number`, `year`, `isrcs` and
  `mbid`, all optional. _Why:_ an app that shows 500 tracks must not need 500 requests.
- **Artists are objects in a list,** `[{"name": …, "mbid": …}]`, in the metadata answer too, where they were plain texts.
  `album_artist` becomes `album_artists`, `isrc` becomes `isrcs`. _Why:_ a text can't get an id later without breaking
  apps, and one recording can have several artists and several ISRCs.
- **Missing means not known.** Never null, 0 or an empty list. _Why:_ an app would otherwise clear tags that it has.
- **Each id leads to the item that its own source's entry is in.** Until now a split left every old id with the largest
  part. _Why:_ an app's entry from before a merge is right again after a split, and no table of old ids can be lost. The
  price: after a split, an id can lead to the smaller part.
- **An item can be in a list more than once.** _Why:_ a track can be in two folders, and later come from two sources.

**Left out on purpose;** each can be added later without breaking an app:

| Left out | Why |
| --- | --- |
| IceTune ids of artists and albums on a track, to go from a track to its album | a source often gives names only; the objects and a later `album_id` have room for them |
| How several artists are joined in a credit ("feat.", "&") | `subtitle` has the source's own wording |
| Roles such as composer or conductor | no source in F2 has them; classical music needs its own thinking |
| Full release date, first release's year, number of tracks and discs, kind of release, compilation mark, label, barcode | not needed to sort or match a library; they fit into the metadata answer |
| Sort names | apps make them, and sources rarely have them |
| Show, season and episode number | with the first podcast source |
| Genres in list entries | long, and rarely shown there; the metadata answer has them |
| Which source a tag came from in list entries | the metadata answer has `sources` for that |

The change feed isn't declared yet. Its entries will hold the same `Item`; a merge or split shows as a change of the items
concerned, through `aliases` and `split_into`.

## Revision 7: limits an app can meet

- **32 open audio responses for each client,** on top of 4 for each stream URL. At that limit IceTune ends the one whose
  listener is slowest, if it takes nothing or less than 256 KiB in a minute, and otherwise answers 429. _Why:_ players that
  were left paused would lock the client out for up to a day.
- **Malformed requests** and an unknown `Expect` header get 400 `invalid-request`, as a problem document.

## Revision 6: lists that aren't complete

From the review of the server (icetune#12):

- **`partial` stays.** Once an instance fails, or IceTune refuses every entry on one of its pages, each later page of
  that list says `partial: true` and names the instance in `errors`. An app must not remove anything because a list that
  was `partial` on any page doesn't have it. _Why:_ an app that looks at the last page only would take the gap for a
  removal.
- **A page whose entries are all refused** is such a gap, not a failed request: the source did answer.
- **An instance that can't start** (its connector is missing, or its settings no longer fit) is `failed`, not gone. It is
  named in `errors`, and its items answer 502 `source-failed` instead of 409 `no-source`.
- **`q` with only spaces** is refused; the description says so now.

## Revision 5: what the runtime showed

Revision 4 was written before the connector runtime (icetune#10) existed. Held against it, these points were open, and
the server would have settled them by accident. Each is cheap now and expensive once an app depends on it.

| Was open | Now | Why |
| --- | --- | --- |
| Pages with fewer items than `limit` | allowed, even empty; only `next: null` ends a list | IceTune leaves bad entries out, so a short page is normal. An app that stops there would lose half a library |
| Every connector instance fails | 502 `source-failed`, or 429 when all ask to wait; never an empty list | an app that syncs would take an empty list for "all gone" |
| An item or folder while its source is away | `GET /items/{id}` answers from IceTune's register, without the sources it can't reach. Browsing it or asking for its metadata gets 502, or 409 `no-source` if the source is gone for longer | the same reason; the title is known, its children aren't |
| Cursors | reusable for an hour; after a restart 410 `cursor-expired` | a lost answer can be asked for again. The place in every instance's list doesn't fit into the address, so IceTune keeps it |
| Stream URLs after a restart | 410 `stream-ended`, as for one that ended | IceTune can't tell the two apart, and the app does the same for both: resolve again |
| How long an answer takes | every answer begins within 25 seconds, `resolve` and the first byte of a stream included; apps wait 30. Search and the top level ask all instances at the same time, 10 seconds each. Where sources are asked in order, each gets 10, an only source 20 | limits per source add up: three dead ones in a row would take 30 to 60 seconds. An app needs one number that always holds |
| Unknown parts of the source format | a hyphen: `mp3/-/-`; lower-case letters and digits only | the text comes from a connector and ends up in a header |
| Media type of audio | from IceTune's own list, with `nosniff` | otherwise a connector could make IceTune serve a web page from its own address |
| Art ids | name an image at the source; the `ETag` names its content | IceTune would have to fetch every image to promise "always the same image" |
| `/health` with a failed connector | 200 `degraded`; 503 only while starting or without the runner | one broken source shouldn't make Docker or a monitor restart IceTune |
| Browse one instance | `instance`, as in search | two instances of one connector have folders with the same names |
| Web pages on other addresses | no CORS headers | nobody needs it yet, and adding it later breaks nothing. The test player comes from IceTune's own address |
| `HEAD`, other methods, unknown parameters, 429 anywhere | in the description's list of rules | players send `HEAD`; the rest is what generated clients stumble over |

Also new: tokens begin with `itk_`, so that secret scanners find them. They hold 256 random bits, so there is no lockout
after wrong ones, which behind a reverse proxy would lock out everybody. Fields that are always sent are now marked as
required. New problem type: `method-not-allowed`.

**Left to F2, done in revision 8:** list entries with artist, album and track number of their own.

## Main choices

1. **`/health` and `/version` at the root, everything else under `/api/v1`.** IceSuite's Jellyfin plug-in template
   checks a companion with `GET /health` and `GET /version` (`{"version": "X.Y.Z"}`), sending a Bearer token, so
   IceTune-Jellyfin gets that check without special code.
   - `/version` adds `api`, `connector_api` and `features`; extra fields don't break the template's check.
   - `/health` needs no token, so container health checks work. Without a token it shows only the overall status;
     connector names and per-part checks need a valid token. A failed connector makes it `degraded`, still with 200.
2. **A token per client, with scopes named on every operation.** The scopes are `catalogue`, `stream`, `download`,
   `record` and `import`. Each operation's security requirement names the scope it needs, and a token without it gets
   403 (declared on every operation that takes a token). The administrator creates tokens on the admin panel; each is
   shown once and stored as a hash.
3. **User isolation never fails open.** A token is issued either for one user or for several (`users: multiple` in
   `GET /api/v1/me`). A multiple-user token must name the user in `X-IceTune-User` on every user-scoped request;
   without it the request gets 400 `user-required`, never another user's data. A single-user token that sends the
   header also gets 400 (`user-not-allowed`). The header is reserved now; F2 adds the administrator's mapping of users
   to clients.
   - A user the administrator hasn't mapped to the client gets 403 `user-unknown`, never an empty or shared view.
   - Idempotency keys, cursors, jobs and stream URLs belong to the token **and** the user. User B repeating user A's
     key makes B's own job, and B using A's cursor gets 400 `cursor-invalid`.
4. **Stream URLs are reusable capabilities.**
   - `resolve` returns `/api/v1/streams/{stream}`, holding a random id of at least 128 bits, never the client's token.
   - The URL can be opened any number of times, because seeking sends new range requests.
   - **Idle time:** an open response counts as use, so hours of radio on one connection never run out. Idle time
     starts when the last open response closes. It is the item's duration, and never less than 30 minutes*, so a
     paused podcast survives. A live stream gets 30 minutes*. An item of unknown length has no idle limit, only the
     maximum below.
   - **Maximum:** the URL ends 24 hours* after `resolve` (`ends_at`), however much it is used, and an open response is
     closed then. The client asks for a new URL. A leaked URL therefore never lives longer than a day.
   - **One source per stream:** IceTune may fall back to another source only until the first audio byte is sent. After
     that the stream stays on that source, so a later range never comes from a different file. An `ETag` names the
     file, and `If-Range` works. If the source fails later, the request gets 502 and the client resolves again.
   - **It ends at once** when the token is revoked or loses its `stream` scope, when the user is no longer mapped to
     the client, or when the user may no longer use the connector instance that serves it.
   - Stream responses carry `Cache-Control: no-store` and `Referrer-Policy: no-referrer`, and IceTune redacts the id
     in its logs.
5. **The source format on every stream**, both in the `resolve` response (`source_format` and the delivered
   `format`) and on the audio response (`X-IceTune-Source-Format`, such as `flac/flac/1411`, with a hyphen for what isn't known).
6. **Ids are opaque, URL-safe and permanent.**
   - Ids use `A–Z a–z 0–9 . _ ~ -` only, up to 256 characters.
   - **Merges:** when F2 or F3 merges items, every id ever issued keeps resolving. `GET /items/{other}` answers with the
     joined item, whose `id` is that of the one known for longer and whose `aliases` list the others.
   - **Splits:** each id goes with the source's entry it was made from, and `split_into` lists the parts that left the
     item (revision 8).
   - The F2 change feed will report merges and splits as events.
   - **Rebuilds:** ids and aliases survive a rebuild of IceTune's database. An id is derived from the connector
     instance and the source's own key when the item is first seen, so scanning again gives the same id. What was
     joined, split or removed can't be derived, so that register is kept apart from everything a rebuild throws away,
     and is part of IceTune's backup.
   - **Gone, or without a source for now:** the plug-in deletes entries whose item is gone, so the two must never look
     alike.

     | Answer | Meaning | Client |
     | --- | --- | --- |
     | 200 with empty `sources` | known, but nothing can supply it now | keeps the entry, shows it as unavailable |
     | 410 `item-gone` | removed for good, recorded in the register | may delete the entry |
     | 404 `not-found` | IceTune doesn't know this id | keeps the entry and reports it |
     | 403 `instance-forbidden` | this user may not use any instance that has it | keeps the entry |

     Only 410 allows a deletion. If a register were ever lost, IceTune would answer 404 rather than have every client
     empty its library.
7. **Several sources per item.** An item's `sources` list each connector instance that can supply it (`instance`,
   `connector`, format, playable, downloadable), in the order IceTune would try them for this client.
   `resolve`, downloads and recordings can name a preferred `instance`.
8. **Downloads and recordings relay and keep nothing.** The file endpoint streams the tagged file as it is produced,
   and the job reports `size`, `sha256`, `suggested_path`, `license` and `tags`. The client confirms the save with
   size and SHA-256, which adds the file to its holdings. Items carry a `downloadable` flag.
   - **Caps:** creating the job reserves one download of the source's cap (429 `cap-reached` when none is left).
   - **No way round:** the job counts from the first audio byte it sends, and stays counted when the client cancels,
     never confirms or lets it expire, however much of the file it took. Otherwise a client could take all but the
     last byte, cancel and repeat. A job counts once, however many requests fetch its file, so resuming costs nothing.
   - **Released** only when the job ends without having sent any audio, or when the source failed. A timeout
     caused by the client's own slow reading isn't a source failure.
   - An unconfirmed job expires 24 hours* after it becomes ready. Recordings follow the same rules where a source's
     cap covers them.
9. **Recordings separate stop from cancel.** `POST …/stop` ends the recording and keeps what was recorded, so the file
   completes and can be confirmed. `DELETE` cancels and discards it. A recording can also be
   announced with a future `start`, so IceTune starts identifying the station's songs in time.
10. **Imports match, never fetch.** Entries in an imported file are matched against IceTune's sources, and URLs inside
    the file are never fetched. Limits: 5 MiB per file and 10,000 entries (413 beyond either).
11. **Robust job creation.** Imports, downloads and recordings accept an `Idempotency-Key` (24 hours). Repeating a
    request with the same key and body returns the first job; the same key with another body gets 409
    `idempotency-conflict`. Each also declares 429.
12. **Errors and partial results.**
    - **Problem documents:** errors are RFC 9457 documents, and `type`, `title` and `status` are always present. The
      types are fixed literally (table below); a client branches on `type` only.
    - **Partial search:** a search or browse where some connector instances failed still answers 200, with
      `partial: true` and an `errors` list naming the instances. If none could answer, it fails.
    - **Cursors:** paging uses `limit`, `cursor` and `next`. Cursors expire; an expired cursor gets 410
      `cursor-expired`.
    - **Streams:** `openStream` can answer 429 or 502.
13. **Open enums in responses.** Response enums are declared with `x-extensible-enum`, and clients treat an unknown
    value as "other". Request enums the server checks stay closed. The output format is the one example.
14. **Durations:** `duration: null` means unknown. Live items set `live: true` as well, so "live" and "unknown length"
    are not the same thing.
15. **Listening address.** Inside its container IceTune listens on all interfaces, so a published port works. The
    reference Compose file publishes it on the host's 127.0.0.1 only, and the administrator opens it to a private
    network or a reverse proxy. Listening on loopback inside the container would make the published port unreachable.
16. **Default port 8740.** IANA lists 8734–8749 as unassigned, and no IceSuite service uses it.

17. **Art has its own operation.** Every `art` address is `/api/v1/art/{art}`, with the client's token and the
    `catalogue` scope like the rest of the catalogue. An id stands for one image at the source, and its `ETag` for the
    content, so clients can cache it for a day and then check. Raster images only, never SVG, which can carry scripts. Alternative: public addresses with an unguessable id,
    which any web page could show, but which would outlive a revoked token.

_\* Starting values; the owner can change them._

## Problem types

Each is `urn:icetune:problem:` plus the name. Spelling and meaning never change within v1. New ones may be added, and
a client treats an unknown one by its status. A URN rather than a web address, because an address would change if the
repository or its owner's name did.

| Name | Status | When |
| --- | --- | --- |
| `invalid-request` | 400 | a parameter or body doesn't fit the description |
| `user-required` | 400 | a token for several users didn't name one |
| `user-not-allowed` | 400 | a single-user token named a user |
| `cursor-invalid` | 400 | not a cursor of this token, user and query |
| `token-invalid` | 401 | no token, or it is unknown or revoked |
| `scope-missing` | 403 | the token lacks the operation's scope |
| `user-unknown` | 403 | the user isn't mapped to this client |
| `instance-forbidden` | 403 | the user may use no instance that has the item |
| `not-found` | 404 | IceTune doesn't know the id |
| `no-source` | 409 | the item has no source for now, so it can't be resolved, downloaded or recorded |
| `idempotency-conflict` | 409 | the same key with a different body |
| `job-state` | 409 | the job's state doesn't allow it, such as confirming an unfinished one |
| `confirmation-mismatch` | 409 | size or SHA-256 differs from the file sent |
| `method-not-allowed` | 405 | the path doesn't have this method |
| `item-gone` | 410 | the item was removed for good |
| `cursor-expired` | 410 | start the listing again |
| `stream-ended` | 410 | resolve again; also for an id IceTune doesn't know, as after a restart |
| `job-expired` | 410 | create a new job |
| `too-large` | 413 | an import over 5 MiB or 10,000 entries |
| `range-invalid` | 416 | the range is outside the file |
| `format-unavailable` | 422 | the output format isn't available for this item in this version |
| `rate-limited` | 429 | wait for `Retry-After` |
| `cap-reached` | 429 | the source's cap is used up until its next period |
| `internal-error` | 500 | a fault in IceTune |
| `not-implemented` | 501 | declared, but not built in this version |
| `source-failed` | 502 | the source failed, took too long or its connector isn't running, and no other could serve the request |
| `register-full` | 507 | IceTune has no room for new entries, and nothing else to show; what apps opened before goes on working |

### When an app meets 429

IceTune limits what one token does at once: 8 lists (searches, browsing), 16 single items, and 16 pictures. More requests
wait up to 10 seconds for their turn, and 256 of each kind may wait. So an app meets 429 only if it asks for far more than
its people can look at.

- **Wait for `Retry-After`, then ask again.** Without it, wait longer each time.
- **Never show it as "nothing found",** and never let a sync take it for an empty library. Show what you have, and that the rest
  is still loading.
- In a list, one source that asks to wait is named in `errors`, and the list is `partial`. That is a source's limit, not
  IceTune's.

### Ids that an app keeps

IceTune keeps an id for good once an app has used it: opened the item, asked for its metadata, resolved it or looked into
it. **An entry that was only on a list may leave** when the register needs room, and its id then answers 404 `not-found`.

- **A queue made from a list and never opened can lose entries.** Ask for `/api/v1/items/{id}` for each one that the app stores,
  such as in a saved queue or a library.
- **On 507 `register-full`,** say that the administrator has to look at IceTune's panel. Asking again doesn't help, and nothing
  was removed.

## Versioning and stability

- The API's version is SemVer, separate from IceTune's version and the connector API's.
- **Freeze:** v1 is frozen at **IceTune 1.0**, because IceTune-Jellyfin is written against 1.0 (the coordinator's
  answer to the first review).
- **Until the 0.1 alpha:** the version is `1.0.0-draft.N`, and each proposal revision can change it.
- **From the 0.1 alpha to 1.0:** only additive changes, which need no note: new paths, new optional fields, and new
  values in open enums. Any other change before 1.0 goes through a proposal, like this one.
- **After 1.0:** a breaking change means `/api/v2`, served beside v1 for a deprecation period.

## Answered in review

- v1 freezes at IceTune 1.0, not at the alpha.
- The user header is accepted with point 3.
- `folder` stays as an item kind for browse levels that aren't media.
- Port 8740 stays the default. IANA's
  [service name and port number registry](https://www.iana.org/assignments/service-names-port-numbers/) lists
  8734–8749 as unassigned (checked again 31 Dec 2026).

**Second review:** every point is taken over, and so is everything it called expensive to change later: literal
problem types, "gone" against "without a source for now", ids that survive a rebuild, and caps reserved when the job
is made.

**Third review:**
- An open response counts as use; idle time starts when it closes.
- A download counts from its first audio byte, and is released only if none was sent or the source failed.
- Every operation declares 500 `internal-error`.

## Where I went further than the second review

- **404 never means "gone".** The review had 404 for gone items. 410 `item-gone` says it explicitly, so a lost
  database or a wrong address can't make a client delete its library.
- From the first revision: one type, `format-unavailable`, covers every output format that isn't available yet.

## Checking

CI validates the description with `openapi-spec-validator` (OpenAPI 3.1). F1's server is then tested against it:
every response it sends is checked against the schema.
