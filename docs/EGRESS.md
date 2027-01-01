# The egress gateway

Every request that leaves IceTune goes through one module, [`gateway.py`](../src/icetune/runtime/gateway.py). Connectors have
no network: they ask for a request over their private channel, and IceTune makes it and hands back the answer. This page is
the design, with the points of its security reading of 1 January 2027, and says what the administrator can set.

The [playlists connector](PLAYLISTS.md) uses it, and apps get audio and pictures from addresses through it.

## For the administrator: your home's own public address

Every source on the internet sees your home's public address. A hostile one could point a name or a redirect at it, and
IceTune would then open what your router shows there: its own sign-in page, or a port you forwarded. IceTune can't find out the
address without asking an outside service, so tell it, in the file `.env` beside `compose.yaml`:

```
ICETUNE_OWN_NETWORKS=home.example.org
```

- **What it takes:** IPv4 addresses, networks (`192.0.2.0/24`) and host names, separated by commas. IPv6 is accepted, but has no
  effect yet, because IceTune doesn't use IPv6. A range that holds private addresses and public ones is refused as a typing
  mistake.
- **If your address changes,** use a DynDNS name that leads to it. IceTune looks it up at the start and again every 5 minutes,
  and the address before counts as well. In the minutes after a change, the new one can be reached.
- **While such a name has no address since IceTune started,** and while the setting is wrong, connectors reach nothing. The
  panel says so.
- **If your address changes and has no name,** the hole stays open. Then make sure that your router shows nothing on its
  public address: no remote administration, and no forwarded port for a service without a password.

**Only a public IPv4 address protects your home.** Until IceTune knows one, the panel shows a warning as soon as a connector is
set up that uses the network, and says what is missing. A private range or an IPv6 prefix isn't enough. Neither is a DynDNS
name that your router or Pi-hole answers with a private address, as many do for devices at home; then add the public address,
or a name that your own name server doesn't know.

**The panel shows the address that IceTune takes for your home's,** and when it was looked up. IceTune can't notice a wrong or
old one, so compare it now and then with what your router shows.

**When connectors reach nothing** because of this setting, the panel says so at each connector that uses the network, and apps
hear that the administrator has to look at the panel.

## Who may ask for what

| Request | Asked by | Allowed |
| --- | --- | --- |
| search, browse, read a feed | the connector, with `context.fetch` | the manifest's `hosts` and `setting:` addresses |
| audio and pictures behind a returned `Url` | IceTune, when a client plays or asks | the same, and with `content` any public host within `open_hosts`' schemes and ports |

- **Ports belong to their scheme.** Without `ports`, https means 443 only and http 80 only. An entry of `hosts` with its own
  `ports` has exactly one scheme. In `open_hosts`, 80 in a list never counts for https, nor 443 for http.
- **A `setting:` address counts with scheme, host and port,** so a password for an https address never goes over http.
- **Ports of other services are refused,** the same list as in browsers, such as 22 and 25.
- **`lan`** isn't part of this yet. If a connector's own request leads into the home network, the panel says so at the
  connector. The connector itself hears the same text as for any address that can't be reached: with names of its choice it
  could otherwise find out what is there.

**A connector with `content` can send anything it knows to anybody,** its secrets included: it returns an address that holds
them, and pictures load without anybody playing something. IceTune refuses addresses that hold a secret openly, which catches
carelessness, not intent. The panel says this before such a connector is added, and more prominently when it has secrets.

## From a name to a connection

Each layer refuses on its own, so that a mistake in one isn't enough:

1. **The address as text** (`urls.check`): scheme, port, odd notations, user names, local names, and what the manifest declares.
   No name is looked up before. The request is then built from the parts that were checked.
2. **The name's addresses:** the system's resolver is asked with a final dot, so that it adds no search domain. Addresses that
   must not be reached are dropped, and of the rest at most 3 are kept. aiohttp goes over the list again with one fewer when
   all fail, so one request makes at most 6 connections for each address text.
3. **The socket:** aiohttp calls IceTune with the address just before it connects. This also covers addresses written as
   numbers, which nobody looks up. The connection goes to that address and never asks again.

**Lookups can't be stopped,** so each has a thread of its own, at most 2 for each instance, and its place is free only when it
really ends. A name server that never answers costs only the instance that asked.

**Never reached:** everything that isn't public by Python's table, and a few special ranges that it counts as public
(in `urls.py`), such as the addresses a next router answers to; the networks of IceTune's own interfaces; `ICETUNE_OWN_NETWORKS`; IPv6.

**What a connector hears** is one text for "refused", "no such name" and "can't be reached". The reason is in IceTune's log,
with the host and the kind of error, but never the whole address: it may hold a token that the connector got when it signed in.
How long it took can still tell refused from unreachable. That may reveal which networks are yours, but not which devices
exist. And a lookup itself carries a name out: little for declared hosts, more for `content`.

## Redirects

IceTune follows at most 5, and each is checked like a new request.

- The connector's headers stay with the first origin. Once dropped they don't come back.
- From https to http: never for `fetch`; for content only if `open_hosts` names http.
- After a 303, and after a 301 or 302 to a POST, the next request is a GET without a body. 307 and 308 keep the body at the
  same origin and fail otherwise.

## What an app and a source learn

Audio (`/streams/{id}`) and pictures (`/art/{id}`) from an address pass through IceTune. Neither side sees the other:

- **To the source** go IceTune's own headers, those that the connector returned (only to the manifest's own hosts), and for
  audio one range of bytes, written anew. Nothing else of the app's request does: no cookie, no address, no player's name.
- **To the app** go the audio, its size, the range, and a type and an `ETag` of IceTune's own. No other header of the source
  does, and no answer or problem names the address. The log names the host at most.
- **Only audio is passed on.** The source's type must be one that IceTune knows. If the source doesn't say one, the first bytes
  decide, then the connector's format. Web pages, playlists and HLS are refused. So is every picture but JPEG, PNG and WebP,
  by its first bytes, whatever the source calls it.
- **Ranges:** an answer must be the part that was asked for. If its size, type or version isn't that of the file which the app
  began with, the request fails, and the app resolves again: parts of two files are never put together. With `If-Range` the
  app gets the whole new file instead. Live audio has no ranges.
- **Each listener has one connection to the source,** read only as fast as the listener takes it. It ends with the listener.
  Bytes beyond the announced size aren't passed on, and a body that is too short is cut off, so that a player can tell.
- **The register keeps no address of a picture.** IceTune asks the connector for the item again each time.

## Limits

| | `fetch` | Audio | Pictures |
| --- | --- | --- | --- |
| Time | 15 seconds in all | 25 to the answer, then 30 of silence | 20 in all |
| Slowest | | 500 bytes a second, over 30 seconds of waiting | |
| At once | 8 for each instance, 64 for IceTune | 64 for each instance, 256 for IceTune | 2 for each instance, 4 for IceTune |
| Sent | 256 KiB | nothing | nothing |
| Received | 2 MiB, counted unpacked | no limit | 10 MB |

- **Connections to one address:** 32 at once from all instances together, and 16 from one.
- **Audio for apps:** 4 responses for one stream address, 32 for one app. Each one from a server is a connection of its own.
- **Pictures in memory:** 64 MB of those that are on their way to apps; more are asked to come again.
- **Memory:** the answer to `fetch` goes on to the connector in pieces of at most 256 KiB as it arrives. IceTune never holds the
  whole.
- **Packed answers** are unpacked for `fetch` in small steps. For audio and pictures IceTune asks for unpacked data and refuses
  anything else.
- **Methods:** GET, HEAD and POST. **Headers from the connector:** a list of common ones, and the `X-…` headers that the
  manifest names under `headers`. It can't name those that could mislead a server behind a proxy. At most 20 and 8 KiB. **Of an answer:** at most 100 and 32 KiB.
- **IceTune's own:** `Host`, `User-Agent` (`IceTune` and the project's address, without version or any id), `Accept-Encoding`
  and everything about the connection.
- **Connections are kept** for one instance only and for 15 seconds, and are closed after an answer that wasn't read to its end.
  No cookies, no proxy from the environment, no `.netrc`, TLS 1.2 or later.

## What comes later

- **Before custom connectors (0.4):** the gateway moves into a process of its own without the data volume. Today hostile answers
  are read in the process that also holds tokens and secrets. For the connectors that come with IceTune that is enough.
- **F3:** limits per source, `Retry-After`, backoff and circuit breakers. Their place is this module.
- **IPv6** would need: the home's own prefix, which changes, kept current without an outside service; a decision for providers'
  own NAT64 prefixes, which carry private IPv4 addresses and look like any other; the same tests again.

## What the tests show

- [`tests/test_gateway.py`](../tests/test_gateway.py): a made-up internet on one machine. Each layer refuses while the others let
  everything through; redirects, sizes, slow and broken answers; two instances on one origin; a name server that never answers
  beside a healthy instance.
- [`tests/egress`](../tests/egress): the real thing in containers whose only cable leads to a made-up world with a name server,
  TLS and private addresses that do answer. It counts every packet that arrives and every name asked for, and an audit hook
  records what Python connects to.
- [`tests/conftest.py`](../tests/conftest.py): no unit test connects to anything but its own machine, whichever library tries.
