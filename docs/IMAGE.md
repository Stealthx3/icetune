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
real runner, compares the notice with the packages, stops and starts the runner, and starts everything again from its
volumes. CI runs it on both architectures; nothing is pushed.
