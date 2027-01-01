# The connector API, version 0.1

What a code connector implements and what IceTune does with it. It is frozen as version 1 at IceTune 1.0; until then a
minor version may change anything. Code: [`src/icetune/sdk`](../src/icetune/sdk) (the connector's side, standard library
only) and [`src/icetune/runtime`](../src/icetune/runtime) (IceTune's). The manifest is described in
[its own document](proposals/connector-manifest.md), the process it runs in [here](RUNNER.md). Example: the
[fixture provider](../src/icetune/connectors/fixture).

## Operations

A connector is a subclass of `icetune.sdk.Connector`, one object per instance. All methods are coroutines, and several
may run at once.

| Method | Called when | Answers with |
| --- | --- | --- |
| `start()`, `stop()` | first and last | nothing; an exception in `start` ends the instance |
| `item(key)` | always | `Item` |
| `metadata(key)` | always | `Metadata`: the source's own tags |
| `search(query, kinds, limit, cursor)` | `search` | `Page` of items |
| `browse(parent, limit, cursor)` | `browse` | `Page`; the top level when `parent` is `None` |
| `resolve(key)` | `resolve` | `Stream`: where the audio is, and its format |
| `listen(key)` | `live`, after `resolve` answered `Held()` | the audio, as an asynchronous generator |

`download` and `import` get their operations with the milestones that use them (F4 and F3).

- **Keys** are the source's own names for its items. They must stay the same for good, because IceTune's public ids come
  from them.
- **Where the audio is:** a `File` in the connector's own folder, a `Url`, or `Held()` for a live stream the connector
  keeps open itself. IceTune opens files and fetches URLs; the audio doesn't pass through the connector.
- **Errors:** `NotFound`, `Gone` (only when the source says so: clients may delete the item), `NoSource`, `RateLimited`
  (with seconds to wait) and `ConnectorError`. Any other exception counts as a fault in the connector and fails that
  call only.
- **Context:** `self.context` has the instance's `settings`, `read_file` and `list_files` for its own folder, and `log`.
  Standard output goes nowhere.

## What IceTune checks

Every answer is untrusted:

- **Shape:** types, lengths and ranges; kinds the manifest's `content` doesn't name are refused. Control characters in
  titles become spaces.
- **Files:** relative paths inside the connector's folder. Links are never followed.
- **URLs:** `http` or `https`, without a user name, on a public host within the manifest's `hosts` or `open_hosts`. Private
  and special addresses are refused in every notation, and so are names that mean the home network. Headers stay only on
  the connector's own hosts. The egress gateway (F2) checks the resolved address and every redirect as well; until it
  exists, IceTune fetches no URL.
- **Secrets:** IceTune removes the instance's secrets from log lines and error messages, and refuses a URL that holds one
  on an open host. That catches carelessness, not intent.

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

A call over its time fails, and the connector keeps running. Breaking the channel's protocol ends the connector.

When an instance ends, it starts again after 1, 2, 4 seconds and so on, up to 5 minutes; after two minutes of running the
count begins anew. IceTune starts no more instances than the runner's memory holds.

## The channel

Connectors written with the SDK never see this. Frames are a kind, a length and a payload
([`wire.py`](../src/icetune/runner/wire.py)).

| From | Message | Meaning |
| --- | --- | --- |
| IceTune | `{api, instance, settings}` | the start message, first and once |
| connector | `{ready: true}` or `{fatal}` | started, or why not |
| IceTune | `{id, call, args}`, `{cancel: id}` | a call; stop working on it |
| connector | `{id, result}` or `{id, error: {kind, message, retry_after}}` | its answer |
| IceTune | `{more: id}` | room for one more piece of a held stream |
| connector | audio frame, end frame | the call's number in 4 bytes, then the audio |
| connector | `{ask, what, args}` | a question: `read` or `list` a file |
| IceTune | `{answer, result}` or `{answer, error}` | its answer |
| connector | `{log}` | a line for IceTune's log |
