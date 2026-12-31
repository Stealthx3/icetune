# Proposal: the connector manifest, format 0

_Status: proposal for review (31 Dec 2026). No code is built against it until it is accepted._
_Schema: [`schema/connector-manifest.v0.schema.json`](../../schema/connector-manifest.v0.schema.json) (JSON Schema 2020-12)._
_Examples: [`fixture`](../../examples/connectors/fixture.connector.yaml) (the first connector) and
[`example-radio`](../../examples/connectors/example-radio.connector.yaml) (an illustration with hosts, limits and secrets)._

## What it is for

Every connector, built-in or custom, code or definition, carries a manifest. IceTune reads the manifest before it
loads any connector code, and uses it for four things:

1. **Decide whether to load the connector:** the format and connector API versions, and the capabilities it claims.
2. **Show the administrator what they are enabling:** hosts, capabilities, settings, licence and terms, on the review
   screen before the connector is enabled.
3. **Build the settings form,** and send secret values to the credential vault.
4. **Enforce limits:** the egress gateway allows only the declared hosts and applies the declared rate limits. The
   runner applies the resource limits.

The manifest is a promise the connector makes. IceTune checks it, and a connector never gets more than it declared.

## Where it lives

- **Code connector:** `connector.yaml` at the root of the Python package, shipped as package data. The package also
  registers the connector's class under the `icetune.connectors` entry-point group, with the connector's `id` as the
  entry-point name. IceTune reads the manifest through `importlib.metadata` without importing the module.
- **Definition connector:** the top-level `manifest:` mapping of the definition file. The rest of that file is the
  definition format, which arrives with the 0.4 beta and is not part of this proposal.
- **Built-in connectors** ship in the image as ordinary packages on the same path. Per the plan, they load exactly as
  custom ones do.

YAML for people to write, JSON Schema for checking. IceTune accepts only the YAML 1.2 core schema (no anchors across
documents, no custom tags), so the YAML and JSON forms mean the same thing.

## Fields

| Field | Required | Meaning |
| --- | --- | --- |
| `manifest` | yes | Format version, `0` for this proposal. Format 1 is frozen with connector API 1 at IceTune 1.0 |
| `id` | yes | Stable lowercase id, such as `fixture` or `internet-archive`. Never changes: settings, vault entries and item mappings are keyed by it |
| `name`, `summary` | name: yes | For the Connectors page |
| `version` | yes | The connector's own SemVer |
| `kind` | yes | `code` or `definition` |
| `entry` | for `code` | `module:attribute` of the connector class |
| `api` | yes | Connector API version needed, `MAJOR.MINOR`. It means "same major, at least this minor"; while the major is 0, the minor must match exactly |
| `capabilities` | yes | Any of `search`, `browse`, `resolve`, `live`, `download`, `import`. IceTune calls only these |
| `content` | yes | Item kinds returned: `track`, `album`, `artist`, `playlist`, `station`, `podcast`, `episode` |
| `instances` | no | `single` (default) or `multiple`, for example one instance per account |
| `auth` | no | `none` (default). `api-key`, `password` and `oauth2` are reserved; their sign-in flows come with later API versions |
| `settings` | no | The settings form for each instance (see below) |
| `hosts` | yes | Every host contacted, each with ports (default 443) and a purpose. An empty list means no network at all |
| `limits` | no | `requests` token buckets, per host or for all hosts, and `daily` caps (streams, downloads, requests) |
| `resources` | no, `code` only | `memory_mb` (default 128) and `cpu` (default 0.5). The administrator can lower them; IceTune caps them |
| `license` | yes | SPDX expression |
| `homepage`, `terms`, `author` | no | Shown on the review screen. URLs must be `https` |
| `x-…` | no | Extension keys, ignored by IceTune. Any other unknown key is an error |

**Settings:** each entry has `key`, `type` and `label`, plus optional `help`, `required`, `default`, `choices`,
`minimum` and `maximum`. The types are `string`, `secret`, `integer`, `boolean`, `choice`, `url` and `path`.
- A `secret` value goes to the vault, is never shown again, and is handed only to this connector's process. A secret
  can't have a default.
- A `path` value is relative to the connector's part of the extensions volume. It can't point outside it.

## Choices made, with the alternatives

1. **Format number apart from the connector API version.** The manifest describes the connector, while the API is
   what the connector calls. They change at different times. Alternative: one number for both, which would force a
   manifest bump with every API change.
2. **Hosts as DNS names only, with one-label wildcards, and no IP addresses.** This keeps the gateway's allow-list
   reviewable, and it can't be used to reach the administrator's own network by address. Alternative: CIDR ranges,
   which media-server connectors would want. They can be added later as a separate field, `lan`, which the review
   screen flags as reaching the home network.
3. **A small, fixed list of setting types instead of embedding JSON Schema.** The admin panel and every later client
   can render the list without a general schema-to-form engine. Alternative: JSON Schema for settings, which is more
   expressive and much harder to render and review.
4. **`auth` is declared now but only `none` works in format 0.** The review screen can still say which sign-in a
   connector will need. The flows come with F4's vault and later API versions.
5. **Resource limits are requests the administrator and IceTune can only lower.** A connector can't ask for more
   than IceTune allows.
6. **No signature inside the manifest.** Signing covers the whole package or definition file (an open question for
   the 0.4 beta), so a manifest can't vouch for itself.

## Open questions for the reviewer

1. Should `content` be required, or derived from what the connector returns? I propose required, because clients
   decide what to show from it.
2. Is `live` a capability or a content kind? I propose a capability (the connector can hold a live stream open), with
   `station` as the content kind.
3. Media-server connectors (Navidrome, Jellyfin, Subsonic) need hosts on the administrator's own network. Should that
   be `lan` in format 0 already, or wait until those connectors (IceTune 1.0)? I propose waiting.
4. Should daily caps count per instance (per account) or per connector? I propose per instance, matching how
   services count.

## Checking

CI checks the schema against the JSON Schema metaschema, both examples against the schema, and requires every file in
`examples/connectors/invalid/` to be refused: an unknown key, an IP address as a host, a secret with a default, `entry`
on a definition connector, a code connector without `entry`, and a missing `hosts`. These checks start once the CI pull
request is merged into `main` and this branch picks it up.
