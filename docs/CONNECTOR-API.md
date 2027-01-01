# The connector API, version 0.1

What a code connector implements and what IceTune does with it. It is frozen as version 1 at IceTune 1.0; until then a
minor version may change anything. Code: [`src/icetune/sdk`](../src/icetune/sdk) (the connector's side, standard library
only) and [`src/icetune/runtime`](../src/icetune/runtime) (IceTune's). The manifest is described in
[its own document](proposals/connector-manifest.md), the process it runs in [here](RUNNER.md). Example: the
[fixture provider](../src/icetune/connectors/fixture).

## Operations

A connector is a subclass of `icetune.sdk.Connector`, one object per instance. All methods are coroutines, and several
may run at once.

- **Never block.** One blocking call, such as `time.sleep` or a synchronous download, freezes every call of the instance,
  and IceTune then starts it again. Run such code with `await asyncio.to_thread(...)`.
- **The process has no network.** `self.context.fetch(url, method, headers, body)` asks IceTune for a request to one of the
  manifest's `hosts` or `setting:` addresses. Libraries that bring their own HTTP don't work.

| Method | Called when | Answers with |
| --- | --- | --- |
| `start()`, `stop()` | first and last | nothing; an exception in `start` ends the instance. `stop` has 2 seconds, and isn't called when the process is ended at once |
| `item(key)` | always | `Item` |
| `metadata(key)` | always | `Metadata`: the source's own tags |
| `search(query, kinds, limit, cursor)` | `search` | `Page` of items |
| `browse(parent, limit, cursor)` | `browse` | `Page`; the top level when `parent` is `None` |
| `resolve(key)` | `resolve` | `Stream`: where the audio is, and its format |
| `listen(key)` | `live`, after `resolve` answered `Held()` | the audio, as an asynchronous generator |

`download` and `import` get their operations with the milestones that use them (F4 and F3).

- **Keys** are the source's own names for its items. They must stay the same for good, because IceTune's public ids come
  from them.
- **Tags:** `Item` and `Metadata` share `artists`, `album`, `album_artists`, `track_number`, `disc_number`, `year`, `isrcs`
  and `mbid`. Fill them in on list entries as far as the source's own list has them, without extra requests. Leave out what
  the source doesn't say; [`ITEMS.md`](ITEMS.md) has each field's meaning.
- **Where the audio is:** a `File` in the connector's own folder, a `Url`, or `Held()` for a live stream the connector
  keeps open itself. IceTune opens files and fetches URLs; the audio doesn't pass through the connector.
- **Errors:** `NotFound`, `Gone` (only when the source says so: clients may delete the item), `NoSource`, `RateLimited`
  (with seconds to wait) and `ConnectorError`. Callers see the text of these errors. Any other exception counts as a
  fault in the connector and fails that call only; its text goes to IceTune's log, and the caller gets a general one.
- **Context:** `self.context` has the instance's `settings`, `read_file` and `list_files` for its own folder, `fetch`,
  `log`, and `note`: what the administrator sees beside the instance on the panel while it runs, in place of the last one.
  Standard output goes nowhere.

## Requests

`fetch` answers with `status`, `url` (after redirects), `headers` (names in lower case) and `body`. Any status is an answer, 404
and 500 too. It raises `ConnectorError` when there is none; the text is the same whether the address was refused, unknown or
unreachable, and IceTune's log has the reason. [`EGRESS.md`](EGRESS.md) has the rules and limits. The main ones:

- GET, HEAD and POST; at most 256 KiB sent, 2 MiB received and 15 seconds. More than 8 questions at once wait.
- Redirects are followed, but only to the manifest's own hosts. Headers don't go along to another origin.
- `Host`, `User-Agent` and `Accept-Encoding` are IceTune's. Of other headers, common ones are allowed, and the
  `X-…` headers that the manifest names under `headers`.
- `sdk.refusal(url)` says without a request why an address would be refused, as far as its text shows. It spares people
  entries that can never play. IceTune checks again itself.
- There is no cookie store: what a source sets stands in `headers`, and the connector sends it back itself.

## What IceTune checks

Every answer is untrusted:

- **Shape:** types, lengths and ranges; kinds the manifest's `content` doesn't name are refused. Control characters in
  titles become spaces. One bad item in a page is left out. Of an otherwise good item, only artwork that isn't allowed and
  tags that don't fit are left out. The log says so. ISRCs and MusicBrainz ids that aren't well-formed are dropped.
- **Files:** relative paths inside the connector's folder. Links are never followed.
- **URLs:** `http` or `https`, without a user name, on a public host within the manifest's `hosts` or `open_hosts`. Private
  and special addresses are refused in every notation, and so are names that mean the home network. Headers stay only on
  the connector's own hosts. The [egress gateway](EGRESS.md) checks the resolved address and every redirect as well.
  For an item whose artwork is a URL, IceTune asks `item(key)` again each time an app wants the picture.
- **Secrets:** IceTune removes the values of the instance's `secret` settings from log lines and error messages,
  percent-encoded ones too, and refuses a URL that holds one on an open host (only secrets of 6 characters or more). That
  catches carelessness, not intent. A user name and password inside a `url` setting count as one. Values in the query
  (named ones from 3 characters on) and random-looking parts of the path only stay out of log lines and messages: the
  source gave them out itself, and its entries may carry them. But a key from the query of an https address may not go to
  an open host over http. The connector itself gets the whole address. It has to send a user name and password as an
  `Authorization` header, because IceTune refuses returned URLs that hold them.
- **What clients see:** a `Url` may hold a key or headers, so the client API never hands one out; IceTune serves the
  audio itself.

## Limits

| What | Limit |
| --- | --- |
| Time to become ready | 30 seconds |
| Time for one call | 20 seconds |
| Silence on a held stream | 30 seconds |
| Calls at once, for each instance | 32 |
| One answer | 1 MiB |
| A file read through the context | 512 KiB |
| Questions to IceTune at once | 8 |
| Audio sent ahead of the listener | 4 pieces of at most 256 KiB |
| Log lines | 60 a minute |
| Messages read from a connector | 200 and 4 MiB a second; more waits |

A call over its time fails, and the connector keeps running. After three such calls in a row without any message from
the connector it counts as hanging and is started again; calls that waited side by side count once. Breaking the
channel's protocol ends the connector: more audio than was asked for, an empty piece, or an answer that nobody asked for.

When an instance ends, it starts again after 1, 2, 4 seconds and so on, up to 5 minutes; after two minutes of running the
count begins anew. IceTune starts an instance only if its manifest's `memory_mb` still fits into the runner's
memory, less 96 MB for the launcher and the scratch files.

## The channel

Connectors written with the SDK never see this. Frames are a kind, a length and a payload
([`wire.py`](../src/icetune/runner/wire.py)).

| From | Message | Meaning |
| --- | --- | --- |
| IceTune | `{api, instance, settings}` | the start message, first and once |
| connector | `{ready: true}` or `{fatal}` | started, or why not |
| IceTune | `{id, call, args}`, `{cancel: id}` | a call; stop working on it |
| connector | `{id, result}` or `{id, error: {kind, message, retry_after}}` | its answer; the kind `fault` is an exception the connector didn't expect |
| IceTune | `{more: id}` | room for one more piece of a held stream |
| connector | audio frame, end frame | the call's number in 4 bytes, then the audio, at least 1 byte |
| connector | `{ask, what, args}` | a question: `read` or `list` a file, or `fetch` an address |
| IceTune | audio frame | a piece of the body that `fetch` brings: the question's number in 4 bytes, then the data |
| IceTune | `{answer, result}` or `{answer, error}` | its answer, after all pieces |
| connector | `{log}` | a line for IceTune's log |
| connector | `{note}` | a text of at most 1000 characters for the panel, or `null` |
