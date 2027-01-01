# The container image

One image for both containers: IceTune itself and the [connector runner](RUNNER.md). [`compose.yaml`](../compose.yaml)
is the reference set-up. No image is published yet.

## Try it

```bash
docker compose build
```

Write the fixture provider's test files, add it, and make a token, which is shown once. The last two also work on the
[admin panel](ADMIN.md):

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

IceTune then answers on port 8740 of this computer only. To look and listen, open the test player at
<http://127.0.0.1:8740/player> and enter the token. It uses the client API as any app does, shows each answer, and forgets
the token when the page is closed or reloaded.

Playlists are the first real source: [`PLAYLISTS.md`](PLAYLISTS.md).

Before opening it to other devices, put a reverse proxy with HTTPS before it: tokens and stream addresses would otherwise
cross the network in the clear.

## What is in it

- **Base:** Python's image on Debian 13, fixed by digest for all architectures. IceTune is tested on x86_64 and arm64.
- **Packages:** those in `requirements.txt`, each with its hash. pip and apt are removed, because nothing
  is installed later.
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

**If the host doesn't allow this, no connector runs.** The runner checks its container before it changes anything: not
the host's processes or shared memory (`pid: host`, `ipc: host`), user, rights, `no-new-privileges`, system-call filter,
read-only root, no network, scratch folder, no other writable place. If one is wrong, it ends and names it in its log
(`wrong setting: ...`). `/health` then says `failed` with 503, and lists answer 502. There is no switch to run
connectors without protection.

**What isn't checked,** so leave it as `compose.yaml` has it:

- **Namespaces shared with another container,** such as `pid: "container:..."` or `ipc: "container:..."`. Connectors then
  see that container's processes, or the runner closes its shared memory to other users.
- **Further volumes that are read-only.** The runner refuses any other writable place, but connectors can read what you
  mount.
- **The number of processes** (`pids_limit`). Each connector still has its own limit of 32 threads.
- **A system-call filter of your own.** The runner sees that there is one, not what it lets through.
- **Memory on a kernel that can't limit it,** as on some Raspberry Pi systems until `cgroup_enable=memory` is set at
  boot. Each connector then still has its own limits, but nothing bounds all of them together; `docker info` warns.

Rootless Docker and Podman are untested. Connectors of your own can't be added yet; that comes with the 0.4 beta.

A folder of your own instead of the volume `data` must belong to user 10001, with every file in it. If IceTune can't use
it, or a newer IceTune wrote it, the log names the file, `/health` doesn't answer, and IceTune tries again every 10
seconds.

## Third-party notice

`/usr/share/licenses/icetune/THIRD-PARTY-NOTICES.txt` lists every Debian package, Python, every Python package and what is
compiled into those, with versions, licence texts and where the source is. `scripts/notices.py` makes it while the image
is built, from what is installed. The build fails if a part has no licence text. To read it:

```bash
docker compose run --rm --no-deps icetune cat /usr/share/licenses/icetune/THIRD-PARTY-NOTICES.txt
```

It reads what Debian's packages say was compiled into them (`Built-Using`, `Static-Built-Using`), too. It can't see code
that a package compiled in without saying so. The notice and the image's labels name IceTune's version and exact commit;
`unknown` means that the image was built without naming one.

## Sources for a release

Each released image gets the source packages of what is in it as files beside the release, not only as links. The
workflow `release-files` collects them, for both architectures, with IceTune's own source, the commit and checksums. It
publishes nothing: the result is an artifact of its run, kept for three days. Python packages and Rust crates are
included if their licence is copyleft or isn't named.

**For the owner to decide before the first release:**

- whether to publish images at all, and where (planned: GitHub Container Registry);
- where the source files lie. Beside the release on GitHub, they stay as long as the release does. They must stay at
  least as long as the image can be downloaded;
- whether the notice and these files are enough. This is a careful reading of the licences, not legal advice;
- whether test images, which others could download as well, get the same files.

## With each release

1. Raise the base image's version and digest and the address and hash of Python's licence text (`Dockerfile`).
2. Raise `publicsuffixlist` and the other packages (`requirements.txt`).
3. Add the licence texts the build then asks for (`licenses/README.md`).
4. Raise the version in the `Dockerfile` and in `src/icetune/__init__.py`; the build fails if they differ.
5. Build with `ICETUNE_COMMIT` set to the release commit. Never publish an image whose notice says `unknown`.
6. Start `release-files` by hand on the same commit, and take only its artifact `release-files-COMMIT`. `COMMIT` and the
   image's notice must name the same one. `trial-files` comes from a pull request and is never for a release.

## Test

`tests/image/run.sh` builds the image, starts `compose.yaml`, lists, resolves and plays the fixture provider through the
real runner, and uses the admin panel and the test player in Chrome (on x86_64, with pictures kept as the artifact `panel`). It compares the
notice with the packages, stops and starts the runner, opens its container in eleven ways that it has to refuse, and
starts everything again from its volumes. CI runs it on both architectures; nothing is pushed.
