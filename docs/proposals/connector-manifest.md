# Proposal: the connector manifest, format 0

_Status: proposal, revision 2 (31 Dec 2026), after the first review. No code is built against it until it is accepted._
_Schema: [`schema/connector-manifest.v0.schema.json`](../../schema/connector-manifest.v0.schema.json) (JSON Schema 2020-12)._
_Examples:
- [`fixture`](../../examples/connectors/fixture.connector.yaml): F1's first connector;
- [`playlists`](../../examples/connectors/playlists.connector.yaml): a sketch of F2's admin playlists, with open hosts;
- [`example-radio`](../../examples/connectors/example-radio.connector.yaml): an illustration with hosts, caps and a
  secret;
- [`invalid/`](../../examples/connectors/invalid/): manifests the schema must refuse._

## What it is for

Every connector, built-in or custom, code or definition, carries a manifest. IceTune reads the manifest before it
loads any connector code, and uses it for four things:

1. **Decide whether to load the connector:** the format and connector API versions, and the capabilities it claims.
2. **Show the administrator what they are enabling:** hosts, open hosts, permissions, capabilities, settings,
   licence and terms, on the review screen.
3. **Build the settings form,** and send secret values to the credential vault.
4. **Enforce limits:** the egress gateway allows only what the manifest declares and applies its rate limits and caps.
   The runner applies the resource limits.

A connector never gets more than it declared, and anything that widens its reach is flagged for the administrator.

## Where it lives

- **Code connector:** `connector.yaml` at the root of the Python package, shipped as package data. The package
  registers its class under the `icetune.connectors` entry-point group, with the connector's `id` as the entry-point
  name. IceTune reads the manifest through `importlib.metadata` without importing the module.
- **Definition connector:** the top-level `manifest:` mapping of the definition file. The rest of that file is the
  definition format, which arrives with the 0.4 beta.
- **Built-in connectors** ship in the image as ordinary packages, and load as custom ones do.

**YAML subset:** YAML 1.2 core schema, one document per file, no aliases or anchors, no merge keys, no custom tags,
and no duplicate keys. The YAML and JSON forms therefore mean the same thing.

## Reading order and evolution

The loader reads `manifest` and `api` first, before anything else:

1. If `manifest` is missing or not a supported format: "format N is not supported by this IceTune (supports 0)".
2. If `api` asks for an unsupported connector API version: "needs connector API X.Y; this IceTune serves A.B".
3. Only then is the whole manifest checked against that format's schema. Unknown keys are errors, but `x-…` keys are
   ignored.

A newer connector on an older IceTune is therefore refused with the version it needs, not with "unknown key".
Within a format, later IceTune versions only add optional fields.

## Fields

| Field | Required | Meaning |
| --- | --- | --- |
| `manifest` | yes | Format version, `0`. Format 1 is frozen with connector API 1 at IceTune 1.0 |
| `id` | yes | Stable lowercase id. Never changes; see "Ids and secrets" |
| `name`, `summary` | name: yes | For the Connectors page |
| `version` | yes | The connector's own SemVer |
| `kind` | yes | `code` or `definition` |
| `entry` | for `code` | `module:attribute` of the connector class |
| `api` | yes | Connector API needed, `MAJOR.MINOR`: same major, at least this minor. While the major is 0, the minor must match exactly |
| `capabilities` | yes | Any of `search`, `browse`, `resolve`, `live`, `download`, `import`. IceTune calls only these. `live` means the connector can hold a live stream open |
| `content` | yes | Item kinds returned: `track`, `album`, `artist`, `playlist`, `station`, `podcast`, `episode`, `folder` (a browse level that isn't media) |
| `instances` | no | `single` (default) or `multiple`, for example one instance per account |
| `auth` | no | Sign-in flow: `none` (default; an API key is just a `secret` setting). `password` and `oauth2` are reserved, and format 0 refuses to enable them |
| `permissions` | no | Extra reach, granted per instance by the administrator. `lan` (the administrator's own network, for Navidrome and other media servers in the 0.4 beta) is reserved now |
| `settings` | no | The settings form for each instance |
| `hosts` | yes | Fixed hosts, each with `schemes` (default `https`), `ports` (default: the schemes' own) and a `purpose`. An empty list with no `open_hosts` means no network at all |
| `open_hosts` | no | Hosts chosen by people or content (see below) |
| `limits` | no | `requests`: token buckets, per host or for all hosts. `caps`: counted allowances |
| `resources` | no, `code` only | `memory_mb` (default 128) and `cpu` (default 0.5). The administrator can lower them; IceTune caps them |
| `license` | yes | SPDX expression |
| `homepage`, `terms`, `author` | no | Shown on the review screen; URLs `https` only |
| `x-…` | no | Extension keys, ignored by IceTune |

**Settings:** each entry has `key`, `type` and `label`, plus optional `help`, `required`, `default`, `choices`,
`minimum` and `maximum`. The types are `string`, `secret`, `integer`, `boolean`, `choice`, `url` and `path`.
- A default must have its setting's type.
- A `secret` value goes to the vault, is never shown again, has no default, and is handed only to this connector's
  process.
- A `path` value is relative to the connector's part of the extensions volume. Absolute paths and `..` are refused.
- A `url` setting does **not** widen the gateway's allow-list on its own. It does so only when `open_hosts.from` names
  it.

## Hosts and the egress gateway

### Fixed hosts

DNS names, lowercase, ASCII; internationalised names are written in punycode, top-level domains included
(`xn--…`). IP addresses are refused. A leading `*.` matches exactly one more label. The loader refuses a wildcard
directly on a public suffix (`*.co.uk`, `*.duckdns.org`), checked against the Public Suffix List that ships with
IceTune.

### Open hosts

Admin playlists (F2's first real source), radio directories and podcast feeds point at hosts that nobody can list in
advance. `open_hosts` declares where such hosts may come from:

- `setting:<key>`: the host of a `url` setting, such as a playlist URL the administrator enters;
- `content`: URLs inside items the source returns, such as a playlist's entries or a feed's enclosures.

It also declares the allowed `schemes` (default `https`) and `ports` (`any`, or a list), with a `purpose`. The review
screen shows open hosts prominently ("reaches hosts this connector does not list"). Open hosts are still public
addresses only, unless `lan` is granted.

### What the gateway guarantees

This is part of the contract, so connector authors and reviewers can rely on it:

1. **IceTune resolves every name itself and pins the address.** The connection goes to the address IceTune checked,
   so a second, different DNS answer can't redirect it (DNS rebinding).
2. **Only public addresses are reachable.** Refused:
   - loopback, private, link-local and carrier-grade NAT ranges;
   - unique-local IPv6, IPv4-mapped forms of all of these, multicast and other special-purpose ranges (RFC 6890's
     registries);
   - cloud metadata names and addresses.

   This holds whatever the name: `router.lan`, `nas.local`, a name under a wildcard DNS service that resolves to a
   private address, or a public name pointed at a home address. Only an instance granted `lan` may reach private
   ranges, and only those on the administrator's own network list.
3. **Every redirect hop is checked again,** for host, scheme, port and address, as if it were the first request.
4. **Scheme and port must match the declaration.** For example, `http` is never allowed where only `https` is
   declared.

## Ids and secrets

- **Built-in ids are reserved.** A custom connector may not use an id that IceTune ships, or one on its reserved list.
- **Vault entries are bound to the id and the package's origin.** The origin is the signing key for signed packages,
  and the installed package's identity (source and the hash of the first installed version) for unsigned ones.
  Another package that reuses the id gets an empty vault and a warning, not the old secrets.
- **Updates that widen reach ask again.** An update that adds hosts, ports, schemes, open hosts, permissions or
  capabilities goes back to the review screen before it runs. Its instances stay on the old version until the
  administrator accepts.

## Limits and caps

- `requests`: token buckets (`requests` per `per_seconds`, optional `burst`), for one declared host or for all of
  them.
- `caps`: a list of `{what, amount, period}`:
  - `what` is `streams`, `downloads`, `requests` or `units`;
  - `period` is `hour`, `day`, `week` or `month`;
  - `rolling` is optional: a sliding window, rather than a reset at the start of each period in UTC;
  - `units` caps need a `cost` per operation (`search`, `resolve` and so on), for sources that charge differently per
    call;
  - `scope` is `instance` by default (each account has its own allowance), or `shared` when all instances use one app
    key.

## Loader checks beyond the schema

The schema can't express everything. The loader also refuses:
- duplicate keys, YAML aliases, anchors, merge keys and custom tags;
- non-ASCII host names that aren't punycode;
- wildcards on public suffixes;
- rate limits that name a host the manifest doesn't declare;
- `setting:` references in `open_hosts` to a setting that doesn't exist or isn't a `url`;
- `minimum`/`maximum` on anything but an `integer`, or a default outside them;
- a `choice` default that isn't one of its choices;
- reserved ids;
- `auth` other than `none`, and the `lan` permission, until the version that enables them.

Every pattern is matched against the whole value (full match), and values with control characters are refused.

## Choices made, with the alternatives

1. **Format number apart from the connector API version.** The manifest describes the connector, while the API is
   what the connector calls. Alternative: one number, which would force a manifest change with every API change.
2. **Fixed hosts are DNS names only; reach beyond them is explicit.** `open_hosts` covers hosts chosen by people or
   content, and `lan` covers the home network. Each is flagged on review. Alternative: CIDR ranges in `hosts`, which
   would hide home-network reach inside an ordinary list.
3. **A small, fixed list of setting types** instead of embedded JSON Schema, so any admin panel or client can render
   it.
4. **`auth` names flows, not credentials.** An API key is a secret setting; `password` and `oauth2` are reserved.
5. **Resource limits can only be lowered,** by the administrator or by IceTune.
6. **No signature inside the manifest.** Signing covers the whole package or definition file (an open question for the
   0.4 beta).

## Answered in review

- `content` is required, and `folder` is added. `live` is a capability, with `station` as its content kind.
- `lan` is reserved now, for media-server connectors such as Navidrome and Subsonic, which the plan puts in the 0.4
  beta.
- Caps count per instance by default; `scope: shared` covers one app key used by every instance.

## Checking

CI checks the schema against the JSON Schema metaschema, and the valid examples against the schema. It also requires
every file in `examples/connectors/invalid/` to be refused. Those include:
- an unknown key, a missing `hosts`, and `entry` on a definition connector (or none on a code connector);
- an IP address as a host, an upper-case host, a port written into the host, and an `ftp` scheme;
- a secret with a default, a wrongly typed default, a `path` default that climbs out of the volume, and an id with a
  trailing newline;
- a `units` cap without costs, `auth: api-key`, an unknown permission, and open hosts without a purpose.

The loader's own checks (above) get unit tests when the loader is written in F1.
