# Proposal: IceTune client API v1

_Status: proposal, revision 2 (31 Dec 2026), after the first review. No code is built against it until it is accepted._
_Description: [`openapi/icetune-api-v1.yaml`](../../openapi/icetune-api-v1.yaml) (OpenAPI 3.1.1), version
`1.0.0-draft.2`._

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
| requested output `format`, fallback to the next source | F2 (formats with F4's conversion) | `original` only; others 422 `format-unavailable` |

`GET /version` lists the features that work, so a client never has to guess from IceTune's version number.

**Not declared yet:** these come as additive v1 proposals in the milestone that builds them.
- the per-user library manifest and its change feed (F2);
- favourites, play events and now playing;
- the per-client holdings list (F4);
- the wanted list (F4).

## Main choices

1. **`/health` and `/version` at the root, everything else under `/api/v1`.** IceSuite's Jellyfin plug-in template
   checks a companion with `GET /health` and `GET /version` (`{"version": "X.Y.Z"}`), sending a Bearer token, so
   IceTune-Jellyfin gets that check without special code.
   - `/version` adds `api`, `connector_api` and `features`; extra fields don't break the template's check.
   - `/health` needs no token, so container health checks work. Without a token it shows only the overall status;
     connector names and per-part checks need a valid token.
2. **A token per client, with scopes named on every operation.** The scopes are `catalogue`, `stream`, `download`,
   `record` and `import`. Each operation's security requirement names the scope it needs, and a token without it gets
   403 (declared on every operation that takes a token). The administrator creates tokens on the admin panel; each is
   shown once and stored as a hash.
3. **User isolation never fails open.** A token is issued either for one user or for several (`users: multiple` in
   `GET /api/v1/me`). A multiple-user token must name the user in `X-IceTune-User` on every user-scoped request;
   without it the request gets 400 `user-required`, never another user's data. A single-user token that sends the
   header also gets 400. The header is reserved now; F2 adds the administrator's mapping of users to clients.
4. **Stream URLs are reusable capabilities.**
   - `resolve` returns `/api/v1/streams/{stream}`, holding a random id of at least 128 bits, never the client's token.
   - The URL can be opened any number of times, because seeking sends new range requests.
   - Each request extends its expiry while the stream is in use; unused, it expires after a few minutes.
   - Revoking the token, or removing its `stream` scope, ends every stream URL it created at once.
   - Stream responses carry `Cache-Control: no-store` and `Referrer-Policy: no-referrer`, and IceTune redacts the id
     in its logs.
5. **The source format on every stream**, both in the `resolve` response (`source_format` and the delivered
   `format`) and on the audio response (`X-IceTune-Source-Format`, such as `flac/flac/1411`).
6. **Ids are opaque, URL-safe and permanent.**
   - Ids use `A–Z a–z 0–9 . _ ~ -` only, up to 256 characters.
   - **Merges:** when F2 or F3 merges items, every id ever issued keeps resolving. `GET /items/{old}` answers with the
     surviving item, whose `id` is the new one and whose `aliases` list the old ones.
   - **Splits:** the requested id stays with the part that keeps most of its sources, and `split_into` lists the parts
     that took the rest.
   - The F2 change feed will report merges and splits as events.
7. **Several sources per item.** An item's `sources` list each connector instance that can supply it (`instance`,
   `connector`, format, playable, downloadable), in the order IceTune would try them for this client.
   `resolve`, downloads and recordings can name a preferred `instance`.
8. **Downloads and recordings relay and keep nothing.** The file endpoint streams the tagged file as it is produced,
   and the job reports `size`, `sha256`, `suggested_path`, `license` and `tags`. The client confirms the save with
   size and SHA-256; only the confirmation counts against the source's cap and adds the file to the client's holdings.
   Items carry a `downloadable` flag.
9. **Recordings separate stop from cancel.** `POST …/stop` ends the recording and keeps what was recorded, so the file
   completes and can be confirmed. `DELETE` cancels and discards it; nothing is counted. A recording can also be
   announced with a future `start`, so IceTune starts identifying the station's songs in time.
10. **Imports match, never fetch.** Entries in an imported file are matched against IceTune's sources, and URLs inside
    the file are never fetched. Limits: 5 MiB per file and 10,000 entries (413 beyond either).
11. **Robust job creation.** Imports, downloads and recordings accept an `Idempotency-Key` (24 hours). Repeating a
    request with the same key returns the first job. Each also declares 429.
12. **Errors and partial results.**
    - **Problem documents:** errors are RFC 9457 documents. The types IceTune uses include `user-required`,
      `cursor-expired`, `format-unavailable`, `source-failed` and `not-implemented`.
    - **Partial search:** a search or browse where some connector instances failed still answers 200, with
      `partial: true` and an `errors` list naming the instances.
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
- Port 8740: IANA shows it unassigned (8734–8749). It stays the default.

## Where I differ from the review

Nothing substantive. One detail: the review asked for an error for `opus` in F1. I used one problem type,
`format-unavailable` (422), for every output format that isn't available yet, rather than a special case for Opus.

## Checking

CI validates the description with `openapi-spec-validator` (OpenAPI 3.1). F1's server is then tested against it:
every response it sends is checked against the schema.
