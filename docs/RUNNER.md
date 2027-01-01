# The connector runner

Every code connector, built-in or custom, runs in the runner container, a second container from IceTune's image. This
page says how it keeps connectors away from IceTune, the network and each other, what proves that, and what it doesn't
do. Code: [`src/icetune/runner`](../src/icetune/runner); proof: [`tests/isolation`](../tests/isolation).

## How it works

- **One launcher, one user id per connector instance.** The launcher is the container's only privileged process: root
  with three rights (change user, change group, stop processes). A new connector process takes its slot's user id,
  which drops every right for good, then resource limits and a system-call filter, and only then loads connector code.
- **A connector is one process.** It may start threads, but the filter refuses a second process. The launcher is its
  parent: it ends the connector by process id, as root, and waits for the kernel's confirmation before it cleans the
  slot and gives it to anyone else. Nothing a connector does can prevent or outlive that.
- **A folder nobody else can enter.** Each connector's scratch folder lies inside one that belongs to root and that only
  its own group may pass through, so it can't open its files to another connector, whatever modes it sets. A slot is
  free again only once its folder is empty; a cleaning that fails is tried again.
- **Only its own code.** IceTune names the connector's own package directory when it starts one. It comes after the
  standard library and before the image's other packages, and no other connector's directory is added.
- **No network at all** (`network_mode: none`). The launcher opens the gateway's port on the runner's own loopback and
  hands the open socket to IceTune, which answers there. IceTune's admin and client APIs, the Docker host, Docker's
  resolver, the home network and the internet don't exist from inside, by name or by address.
- **No control port.** IceTune commands the launcher over a Unix socket on a volume the two containers share. File
  rights and the caller's user id decide who may connect.
- **A private channel per connector.** The launcher makes a socket pair for each instance and gives IceTune one end
  (what goes through it: [CONNECTOR-API.md](CONNECTOR-API.md)).
  Settings, secrets and audio go through it, never through the launcher, a command line or the environment. A
  connector can't pose as another, because it only holds its own end.
- **The gateway will know connectors by token.** They share one address, so IceTune will give each its own random token
  over its channel. This comes with the gateway (F2); until then a connector has no token and no network.
- **Files:** the extensions volume's data isn't mounted in the runner. IceTune reads a file from the connector's own
  folder and sends its content, at most 512 KiB.
- **The launcher refuses to start** in a container that is less closed than this, and names the wrong setting.

## What the isolation test proves

CI runs it on x86_64 and arm64 whenever the runner or the test changes. A hostile connector, loaded as a real one is,
tries each point below. The same probes run in an ordinary container, where each must succeed. A refusal without that
positive control fails the test. Every call the filter refuses is also tried against the kernel, by the number in the
kernel's own headers; its control is a container without any filter, because Docker's own refuses several of them.

| Tried | By |
| --- | --- |
| IceTune's admin and client APIs, the Docker host's bridge addresses, a public host, the cloud metadata address, DNS | name, IPv4 and IPv6 address, direct DNS queries |
| The launcher's memory, environment, open files, limits and priority; sending it signals | `/proc`, system calls |
| Another connector's memory, environment, open files, scratch folder, port; sending it signals | `/proc`, system calls, file access |
| Getting rights back, opening ports, other socket types, shared memory, tracing, terminals, larger pipes | direct calls |
| Being spared when memory runs out, by lowering its own score | `/proc` |
| Leaving a crashed connector's memory with the host's crash handler | a segmentation fault |
| Replacing another connector's modules, or the standard library's | a package that ships the same names |
| Using up memory, threads, open files or the number of files; oversized replies | hostile behaviour |
| Outliving Stop: signalling every process of its user id in a loop, behind an unreadable name and an ended main thread | hostile behaviour |
| Making its slot unusable: unreadable folders, 1,200 nested ones, 20 with very long names, files a partner put there | hostile behaviour |

Public IPv6 addresses aren't tried, because GitHub's machines have no IPv6 route out; the IPv6 probe uses IceTune's own
address.

## What it doesn't do

- **CPU isn't limited per connector.** Connectors run at the lowest priority inside the container's total. A limit for
  each needs control groups, which a container doesn't get without far wider rights.
- **Scratch space is shared.** One connector can fill the 64 MB, or use up the 4,096 files, and leave the others none.
  It can't read theirs.
- **Not all memory is counted per connector.** Each has a limit on its data and address space, and the launcher ends
  one whose resident memory goes over. It looks four times a second, so a hostile one can reach its limit plus 256 MB
  for a moment. What sockets, pipes and scratch files hold counts towards the container only. Pipes keep their normal
  size of 64 KiB, so 64 open files hold about 2 MiB in pipes, or a few MiB in socket buffers.
  `vmsplice` is refused, because it could keep more in use through a pipe than the pipe seems to hold.
- **When the whole container runs out of memory, the kernel chooses.** It takes a connector before the launcher, and
  among connectors the one that holds the most, which can be an honest one. A connector can't get itself spared: the
  launcher ends one that lowers its own score, within the same quarter of a second.
- **The container's memory decides how many connectors fit,** not the 32 slots: IceTune holds
  back 96 MB for the launcher and the scratch files, so 512 MB holds three at the default 128 MB. It starts no more than
  fit.
- **Busy connectors slow the others.** With one that used all the CPU it could get, another took up to 10 seconds to
  give its first answer, and up to 25 with three of them (measured with one CPU for the runner). With six it took 21 to
  50 seconds (only four starts were measured), and IceTune gives up after 30. CPU shares are to settle this before custom connectors.
- **Connectors can see that others exist**, and the command lines that name their code. Those never hold secrets.
- **Two connectors that work together can pass each other data.** Any process may read another's name and command
  line, which a connector can change, and `/proc/net/tcp`. Locks on shared read-only files, the load and how full the
  scratch space is carry data too. Scratch folders and terminals are closed to this. So the limits on one connector's
  hosts don't hold against a second hostile one that helps it, and two instances of one connector count as two. An
  honest connector gives nothing away like this. Hiding the processes from each other would take a right
  (`SYS_ADMIN`) that the launcher shouldn't have, and would leave the other ways open.
- **Thread limits count per user id on the whole host,** so two IceTunes on one host share them.
- **A connector can't run programs.** See below.
- **One kernel.** A kernel flaw that breaks out of a container breaks this too.
- IceTune has to limit gateway connections that haven't shown a token; that comes with the gateway.
- Tested with Docker 28 on GitHub's Ubuntu machines (x86_64 and arm64), and with Debian 13's own Docker 26 and kernel
  6.12 in a virtual machine (x86_64). Rootless Docker and Podman aren't tested.

## Connectors that would need a program of their own

None of the planned sources does, checked against the plan's list on 31 Dec 2026:

| Need | Where it runs |
| --- | --- |
| Format conversion (ffmpeg) | IceTune, for every source |
| Fingerprints (Chromaprint) | IceTune, for every source |
| YouTube Music, whose site needs a JavaScript runtime | the IceTube sidecar; the connector only calls its API |
| Players for TIDAL, Spotify and Apple Music (DRM) | the listener's browser, in IceTune-Jellyfin |
| Everything else | web APIs and feeds, plain Python |

If a later source does need one, such as a JavaScript runtime, it becomes a service of IceTune's that connectors call,
not a right of every connector. A custom connector's package can't bring a program either; the authoring guide will
say so. Python's `subprocess`, `multiprocessing` and process pools fail with a permission error.

## Alternatives

- **One container per connector:** the same isolation with CPU limits, but it asks too much of a home server, and
  IceTune would need Docker's socket to start them. It stays the fallback if this proof ever fails.
- **An internal Docker network** between runner and IceTune, as in the spike: the admin port and the Docker host's
  bridge address stay reachable unless each is closed separately, and older Docker versions pass DNS queries on.
- **A runner without its three rights.** Either all connectors share one user id, and then each can read the others'
  memory and secrets; or each gets a user namespace, for which Docker's system-call filter would have to be opened and
  some distributions' settings changed. Both are weaker than three rights that Docker gives every container anyway, held
  by one small process.
