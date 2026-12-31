# Proposal: IceTune client API v1

_Status: proposal for review (31 Dec 2026). No code is built against it until it is accepted._
_Description: [`openapi/icetune-api-v1.yaml`](../../openapi/icetune-api-v1.yaml) (OpenAPI 3.1.1), version
`1.0.0-draft.1`._

## Scope

F1 says the client API covers search, resolve, import, metadata, segments, downloads and recordings. It is described
in OpenAPI, versioned in the URL (`/api/v1`), and reports the source format on every stream, with a token per client.
This proposal declares all of v1 now, so IceTune-Jellyfin and later clients see the whole shape from the start.
Milestones fill it in:

| Operation | Works from | Before then |
| --- | --- | --- |
| health, version, me, connectors, search, browse, item, resolve, stream | F1 (fixture provider) | n/a |
| metadata | F1 with the connector's own tags; F3 adds MusicBrainz, art and lyrics | n/a |
| segments, downloads, recordings | F4 | 501 |
| imports | F3 | 501 |
| requested output `format`, fallback to the next source | F2 | `original` only |

`GET /version` lists the features that work, so a client never has to guess from IceTune's version number.

## Main choices

1. **`/health` and `/version` at the root, everything else under `/api/v1`.** IceSuite's Jellyfin plug-in template
   checks a companion with `GET /health` (2xx when ready) and `GET /version` (`{"version": "X.Y.Z"}`), sending a
   Bearer token. IceTune-Jellyfin gets that check without special code. `/version` adds `api`, `connector_api` and
   `features`; extra fields don't break the template's check. `/health` needs no token, so container health checks
   work.
2. **A token per client, sent as `Authorization: Bearer`.** The administrator creates tokens on the admin panel. Each
   token is shown once and IceTune stores only a hash. Each token has scopes: `catalogue`, `stream`, `download`,
   `record`, `import`. Creating and revoking tokens is admin-panel work, not part of the client API.
3. **Streams through short-lived capability URLs.** `resolve` returns `/api/v1/streams/{stream}`: a random
   single-purpose id (at least 128 bits) that expires, typically after a few minutes. A media player opens it without
   a header, and the client's long-lived token never appears in a URL. This answers part of the plan's open question
   about players following a URL with a token in it: the token isn't in the URL, only a capability that expires.
4. **The source format on every stream, in two places.** The `resolve` response carries `source_format` and the
   delivered `format`. The audio response carries `X-IceTune-Source-Format` (such as `flac/flac/1411`) beside its
   `Content-Type`.
5. **Opaque item ids.** In F1 an id is connector-scoped. From F2, canonical clusters (ISRC and MBID) get their own
   ids. Clients store ids and never parse them, so that change needs no new API version.
6. **One error shape:** RFC 9457 problem documents, with an optional `connector` field. `429` carries `Retry-After`
   whether the limit is the client's or the source's.
7. **Cursor paging** (`limit`, `cursor`, `next`), because connector results don't have stable offsets.
8. **Downloads and recordings relay and keep nothing.** The file endpoint streams the tagged file as it is produced.
   The client then confirms the save with its size and SHA-256, and only the confirmation counts against the source's
   cap and adds the file to the client's holdings list. This is the plan's F4 exit check, as an API.
9. **Recordings can be announced.** A recording request can carry a future `start`, so IceTune starts identifying the
   station's songs in time. Clients keep the schedule, as the plan decided.
10. **Listening address.** The server entry is a placeholder. By default IceTune listens on 127.0.0.1 only (one of
    IceSignal's lessons). The administrator opens it to a private Docker network or a reverse proxy.

## Versioning and stability

- The API's version is SemVer, separate from IceTune's version and the connector API. Within v1, changes only add
  things: new paths, new optional fields and new enum values. Clients must ignore fields and enum values they don't
  know. A breaking change means `/api/v2`, served beside v1 for a deprecation period.
- **Until the 0.1 alpha gate, v1 is a draft** (`1.0.0-draft.N`) and may still change after review. I propose freezing
  it as `1.0.0` at the platform gate, when all four exit checks have exercised it.

## Open questions for the reviewer

1. **Freeze point:** v1 frozen at the 0.1 alpha (proposed), or kept as a draft until IceTune-Jellyfin's first
   release, so the plug-in's needs can still change it?
2. **Per-user libraries (F2) and the change feed:** a client token belongs to one client (one Jellyfin server), but
   F2 adds per-user library manifests. I propose an optional `X-IceTune-User` header with a user id that the
   administrator maps for that client in F2, rather than one token per Jellyfin user. To be settled in an F2 proposal,
   not here.
3. **Default port.** `8740` is a placeholder pick. It has no IANA registration and doesn't clash with any IceSuite
   service I know of.
4. **Item kind `folder`** for browse levels that aren't media (a connector's top level, a genre). Is it fine as a
   kind, or should browse levels be a separate type?

## Checking

The description is checked in the lab with an OpenAPI 3.1 validator on the next visit. F1's server is then tested
against it: every response it sends is checked against the schema.
