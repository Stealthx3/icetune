# SPDX-License-Identifier: GPL-3.0-or-later
"""The image as an administrator would run it: compose.yaml with the real connector runner. Lists, resolves and plays
the fixture provider, and looks at what the image holds. Standard library only; run.sh starts it, in CI or the lab guest."""
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

ADDRESS = f"http://127.0.0.1:{os.environ['ICETUNE_PORT']}"
COMPOSE = ["docker", "compose", "-p", "icetune-image-test"]
NOTICE = "/usr/share/licenses/icetune/THIRD-PARTY-NOTICES.txt"
failures = []


def check(name, fine, shown=""):
    print(f"{'ok  ' if fine else 'FAIL'} {name}" + ("" if fine else f": {shown}"), flush=True)
    if not fine:
        failures.append(name)


def run(*command, fine=True) -> bytes:
    done = subprocess.run(command, capture_output=True)
    if fine and done.returncode:
        sys.exit(f"{' '.join(command)}:\n{done.stdout.decode()}{done.stderr.decode()}")
    return done.stdout


def compose(*command, **kwargs) -> bytes:
    return run(*COMPOSE, *command, **kwargs)


def inside(service, code, **kwargs) -> str:
    return compose("exec", "-T", service, "python", "-c", code, **kwargs).decode().strip()


def get(path, method="GET", headers=None, most=None):
    """Status, headers and body."""
    request = urllib.request.Request(ADDRESS + path, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.headers, response.read(most)
    except urllib.error.HTTPError as err:
        return err.code, err.headers, err.read()
    except OSError as err:  # not listening yet, or not any more
        return 0, {}, str(err).encode()


def until(name, wanted, seconds=40):
    """Wait for the health status."""
    end, body = time.monotonic() + seconds, b""
    while time.monotonic() < end:
        body = get("/health")[2]
        if f'"{wanted}"'.encode() in body:
            break
        time.sleep(0.25)
    check(name, f'"{wanted}"'.encode() in body, body)


def setting_up() -> str:
    once = ("run", "--rm", "-T", "--no-deps", "icetune", "python", "-m")
    compose(*once, "icetune.connectors.fixture.library", "/extensions/fixture/fixtures")
    compose(*once, "icetune", "instance", "add", "fixture", "fixture", "--name", "Test files")
    token = compose(*once, "icetune", "client", "add", "Image test").decode().split()[-1]
    compose("up", "-d", "--wait", "--wait-timeout", "90", "--no-build")
    return token


def playing(token) -> list[str]:
    """Lists, resolves and plays everything the fixture provider has. Returns the items' ids."""
    def ask(path, method="GET"):
        status, _, body = get(path, method, {"Authorization": f"Bearer {token}"})
        if status != 200:
            sys.exit(f"{method} {path}: {status} {body.decode()}")
        return json.loads(body)

    top = {i["title"]: i["id"] for i in ask("/api/v1/browse")["items"]}
    check("lists the fixture's folders", list(top) == ["Albums", "Artists", "Stations"], top)
    albums = ask(f"/api/v1/browse?parent={top['Albums']}")["items"]
    tracks = [t for a in albums for t in ask(f"/api/v1/browse?parent={a['id']}")["items"]]
    check("lists its tracks", len(tracks) == 7 and all(t["playable"] for t in tracks), tracks)
    files = json.loads(inside("icetune", """
import hashlib, json, pathlib
root = pathlib.Path("/extensions/fixture/fixtures")
tracks = json.loads((root / "library.json").read_text())["tracks"]
print(json.dumps({t["title"]: hashlib.sha256((root / t["file"]).read_bytes()).hexdigest() for t in tracks}))"""))
    for track in tracks:
        stream = ask(f"/api/v1/items/{track['id']}/resolve", "POST")
        status, headers, audio = get(stream["url"])  # as a player does it: without the token
        check(f"plays {track['title']}", status == 200 and hashlib.sha256(audio).hexdigest() == files[track["title"]]
              and headers["Content-Type"] == "audio/wav" and headers["X-IceTune-Source-Format"] == "pcm/wav/256",
              (status, len(audio), dict(headers)))
    status, _, part = get(stream["url"], headers={"Range": "bytes=1000-1999"})
    check("seeks", status == 206 and part == audio[1000:2000], (status, len(part)))
    station = ask(f"/api/v1/browse?parent={top['Stations']}")["items"][0]
    stream = ask(f"/api/v1/items/{station['id']}/resolve", "POST")
    status, _, audio = get(stream["url"], most=100_000)
    check("plays the station, through the runner", status == 200 and stream["live"] and audio[:4] == b"RIFF"
          and len(audio) == 100_000 and any(audio[50_000:]), (status, len(audio)))
    return [t["id"] for t in tracks]


def closed():
    """What the two containers may do."""
    for service, user in (("icetune", "10001:10001"), ("runner", "0:0")):
        found = json.loads(run("docker", "inspect", compose("ps", "-q", service).decode().strip()))[0]
        host = found["HostConfig"]
        check(f"{service}: runs as {user}", found["Config"]["User"] == user, found["Config"]["User"])
        check(f"{service}: read-only, no rights by default", host["ReadonlyRootfs"] and host["CapDrop"] == ["ALL"])
        wrote = inside(service, """
import errno
try:
    open('/usr/local/x', 'w')
except OSError as err:
    print(errno.errorcode[err.errno])""")
        check(f"{service}: can't write to its own programs", wrote == "EROFS", wrote)
    check("the image's own user has no rights", run(
        "docker", "image", "inspect", "-f", "{{.Config.User}}", os.environ["ICETUNE_IMAGE"]).strip() == b"10001:10001")
    users = inside("runner", """
import pathlib
for p in pathlib.Path("/proc").glob("[0-9]*/status"):
    print(next(l.split()[1] for l in p.read_text().splitlines() if l.startswith("Uid:")))""").split()
    check("the connector runs under a user id of its own", "20000" in users, users)


def content():
    """What the image holds, against its notice."""
    found = json.loads(inside("icetune", f"""
import importlib.metadata as m, json, os, platform, shutil, subprocess
packages = subprocess.run(["dpkg-query", "-W", "-f", "${{Package}} ${{Version}}\\n"], capture_output=True, text=True)
rights = [os.path.join(d, f) for d, _, fs in os.walk("/usr") for f in fs
          if os.lstat(os.path.join(d, f)).st_mode & 0o6000]
print(json.dumps({{
    "debian": packages.stdout.splitlines(), "python": [f"{{d.name}} {{d.version}}" for d in m.distributions()],
    "version": "Python " + platform.python_version(), "rights": rights, "pip": shutil.which("pip"),
    "tmp": os.listdir("/tmp"), "notice": open("{NOTICE}").read(),
    "own": os.path.getsize("/usr/share/licenses/icetune/LICENSE")}}))"""))
    notice = found["notice"]
    listed = set(notice.split("=" * 100)[0].splitlines())
    parts = [*found["debian"], *found["python"], found["version"]]
    missing = [p for p in parts if not any(line == f"  {p}" or line.startswith(f"  {p} (") for line in listed)]
    check(f"the notice names all {len(parts)} packages", len(parts) > 80 and not missing, missing)
    for name in ("libyaml", "pyo3", "Rust's standard library"):
        check(f"the notice names {name}, which is compiled in", any(line.startswith(f"  {name}") for line in listed))
    for text in ("Mozilla Public License Version 2.0", "GNU GENERAL PUBLIC LICENSE",
                 "GNU LESSER GENERAL PUBLIC LICENSE", "Apache License", "PYTHON SOFTWARE FOUNDATION LICENSE",
                 "Permission is hereby granted, free of charge"):
        check(f"the notice holds the text: {text}", text in notice)
    check("IceTune's own licence is there", found["own"] > 30_000)
    check("no program runs with another user's rights", not found["rights"], found["rights"])
    check("no pip, and nothing left from building", not found["pip"] and not found["tmp"], found["tmp"])
    print(f"notice: {len(notice) // 1024} KiB, {len(listed)} lines of list")


def main():
    token = setting_up()
    until("starts, with the real runner", "ok")
    ids = playing(token)
    closed()
    content()

    compose("stop", "runner")
    until("says so when the runner is gone", "failed")
    check("answers 503 then", get("/health")[0] == 503)
    compose("start", "runner")
    until("recovers when it is back", "ok")
    began = time.monotonic()
    compose("down", "-t", "10")  # the volumes stay
    check("stops when asked", time.monotonic() - began < 9, time.monotonic() - began)
    compose("up", "-d", "--wait", "--wait-timeout", "90", "--no-build")
    until("starts again from its volumes", "ok")
    check("the token and every id are the same after that", playing(token) == ids)
    print(f"{len(failures)} failed")
    sys.exit(bool(failures))


if __name__ == "__main__":
    main()
