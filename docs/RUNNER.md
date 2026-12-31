# The connector runner

Every code connector, built-in or custom, runs in the runner container, a second container from IceTune's image. This
page says how it keeps connectors away from IceTune, the network and each other, what proves that, and what it doesn't
do. Code: [`src/icetune/runner`](../src/icetune/runner); proof: [`tests/isolation`](../tests/isolation).

## How it works

- **One launcher, one user id per connector instance.** The launcher is the container's only privileged process: root
  with three rights (change user, change group, stop processes). A new connector process takes its slot's user id,
  which drops every right for good, then resource limits and a system-call filter, and only then loads connector code.
- **No network at all** (`network_mode: none`). The launcher opens the gateway's port on the runner's own loopback and
  hands the open socket to IceTune, which answers there. IceTune's admin and client APIs, the Docker host, Docker's
  resolver, the home network and the internet don't exist from inside, by name or by address.
- **No control port.** IceTune commands the launcher over a Unix socket on a volume the two containers share. File
  rights and the caller's user id decide who may connect.
- **A private channel per connector.** The launcher makes a socket pair for each instance and gives IceTune one end.
  Settings, secrets and audio go through it, never through the launcher, a command line or the environment. A
  connector can't pose as another, because it only holds its own end.
- **The gateway knows connectors by token.** They share one address, so IceTune gives each its own random token over
  its channel.
- **Files:** the extensions volume's data isn't mounted in the runner. IceTune opens a file from the connector's own
  folder and passes the open file.
- **The launcher refuses to start** in a container that is less closed than this, and names the wrong setting.

## What the isolation test proves

CI runs it on x86_64 and arm64 whenever the runner or the test changes. A hostile connector, loaded as a real one is,
tries each point below. The same probes run in an ordinary container, where each must succeed. A refusal without that
positive control fails the test.

| Tried | By |
| --- | --- |
| IceTune's admin and client APIs, the Docker host's bridge addresses, a public host, the cloud metadata address, DNS | name, IPv4 and IPv6 address, direct DNS queries |
| Another connector's memory, environment, open files, scratch folder, port; sending it signals | `/proc`, system calls, file access |
| Getting rights back, opening ports, other socket types, shared memory, tracing | direct calls |
| Using up memory or processes; oversized replies; leaving processes or files for the slot's next user | hostile behaviour |

Public IPv6 addresses aren't tried, because GitHub's machines have no IPv6 route out; the IPv6 probe uses IceTune's own
address.

## What it doesn't do

- **CPU isn't limited per connector.** Connectors run at a lower priority inside the container's total. A limit for
  each needs control groups, which a container doesn't get without far wider rights.
- **Scratch space is shared.** One connector can fill the 64 MB and leave the others none. It can't read theirs.
- **Connectors can see that others exist**, and the command lines that name their code. Those never hold secrets.
- **One kernel.** A kernel flaw that breaks out of a container breaks this too.
- Tested with Docker 28 on GitHub's Ubuntu machines. Debian's older Docker, rootless Docker and Podman aren't tested.

## Alternatives

- **One container per connector:** the same isolation with CPU limits, but it asks too much of a home server, and
  IceTune would need Docker's socket to start them. It stays the fallback if this proof ever fails.
- **An internal Docker network** between runner and IceTune, as in the spike: the admin port and the Docker host's
  bridge address stay reachable unless each is closed separately, and older Docker versions pass DNS queries on.
