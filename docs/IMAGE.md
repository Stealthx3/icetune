# The container image

One image for both containers: IceTune itself and the [connector runner](RUNNER.md). [`compose.yaml`](../compose.yaml)
is the reference set-up. No image is published yet.

## Try it

```bash
docker compose build
```

Write the fixture provider's test files, add it, and make a token, which is shown once:

```bash
docker compose run --rm --no-deps icetune python -m icetune.connectors.fixture.library /extensions/fixture/fixtures
```

```bash
docker compose run --rm --no-deps icetune python -m icetune instance add fixture fixture
```

```bash
docker compose run --rm --no-deps icetune python -m icetune client add Player
```

```bash
docker compose up -d --wait
```

IceTune then answers on port 8740 of this computer only. Before opening it to other devices, put a reverse proxy with
HTTPS before it: tokens and stream addresses would otherwise cross the network in the clear.

## What is in it

- **Base:** Python's image on Debian 13, fixed by digest for all architectures. IceTune is tested on x86_64 and arm64.
- **Packages:** those in `requirements.txt`, each with its hash. pip is removed, because nothing is installed later.
- **Users:** IceTune runs as user 10001 without any rights. The runner starts as root with three rights, and its
  connectors have none. No program in the image runs with another user's rights (setuid).
- **Read-only:** nothing in the image changes while it runs. What IceTune keeps is in the volumes `data` (clients,
  connector instances, every item id; back this one up) and `extensions` (files for connectors).
- **One layer,** so that nothing that was removed is still shipped in a layer below.

## What it needs from the host

Docker on Linux with its default system-call filter (seccomp), on x86_64 or arm64, and Compose 2. No privileged mode, no
Docker socket, no device and no folder of the host's.

| Container | Rights | Why |
| --- | --- | --- |
| IceTune | none | |
| Runner | `SETUID`, `SETGID` | each connector gets a user id of its own, and loses every right with that step |
| | `KILL` | stopping a process that runs as another user |

Docker gives these three to every ordinary container, along with eleven more that the runner drops. Connectors have
none. The ways without them are in [RUNNER.md](RUNNER.md#alternatives).

**If the host doesn't allow this, no connector runs.** The runner checks its container before it does anything: user,
rights, `no-new-privileges`, system-call filter, read-only root, no network, scratch folder. If one is wrong, it ends
and names it in its log (`wrong setting: ...`). `/health` then says `failed` with 503, and lists answer 502. There is no
switch to run connectors without protection.

**One thing isn't checked:** a kernel that can't limit a container's memory, as on some Raspberry Pi systems until
`cgroup_enable=memory` is set at boot. Each connector then still has its own limits, but nothing bounds all of them
together; `docker info` warns about it.

A folder of your own instead of the volume `data` must belong to user 10001. IceTune refuses one it can't write to, and
data that a newer IceTune wrote.

## Third-party notice

`/usr/share/licenses/icetune/THIRD-PARTY-NOTICES.txt` lists every Debian package, Python, every Python package and what is
compiled into those, with versions, licence texts and where the source is. `scripts/notices.py` makes it while the image
is built, from what is installed. The build fails if a part has no licence text. To read it:

```bash
docker compose run --rm --no-deps icetune cat /usr/share/licenses/icetune/THIRD-PARTY-NOTICES.txt
```

Two things the script can't see: code that a package compiled in without saying so, and whether the links to the source
are enough for the licences that ask for it. Look at both before the first image is published.

## With each release

1. Raise the base image's version and digest and the address and hash of Python's licence text (`Dockerfile`).
2. Raise `publicsuffixlist` and the other packages (`requirements.txt`).
3. Add the licence texts the build then asks for (`licenses/README.md`).

## Test

`tests/image/run.sh` builds the image, starts `compose.yaml`, lists, resolves and plays the fixture provider through the
real runner, compares the notice with the packages, stops and starts the runner, opens its container in seven ways that it
has to refuse, and starts everything again from its volumes. CI runs it on both architectures; nothing is pushed.
