# SPDX-License-Identifier: GPL-3.0-or-later
"""The image as an administrator would run it: compose.yaml with the real connector runner. Lists, resolves and plays
the fixture provider, and looks at what the image holds. Standard library only; run.sh starts it, in CI or the lab
guest."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import browser
import killed

ADDRESS = f"http://127.0.0.1:{os.environ['ICETUNE_PORT']}"
COMPOSE = ["docker", "compose", "-p", "icetune-image-test"]
# What a host, a container panel or an edited Compose file may leave open, and what the runner must say about it.
TOO_OPEN = {
    "a host without system-call filters": (
        'security_opt: !override ["no-new-privileges:true", "seccomp=unconfined"]', "security_opt: leave Docker's"),
    "privileged mode": ("privileged: true", "cap_drop/cap_add"),
    "a right too few": ("cap_add: !override [KILL, SETGID]", "cap_drop/cap_add"),
    "processes that may gain rights": ("security_opt: !override []", "security_opt: add no-new-privileges"),
    "a network": ("network_mode: bridge", "network_mode"),
    "a writable root": ("read_only: false", "read_only"),
    "another writable place": ('tmpfs: ["/tmp"]', "volumes/tmpfs"),
    "a start without root": ('user: "10001:10001"', "user"),
    "the host's shared memory": ("ipc: host", "ipc: must not be host"),
    "the host's processes": ("pid: host", "pid: must not be host"),
    "the host's shared memory as a volume": ('volumes: ["/dev/shm:/dev/shm"]', "ipc/volumes"),
}
NOTICE = "/usr/share/licenses/icetune/THIRD-PARTY-NOTICES.txt"
SORT = """
import sqlite3
db = sqlite3.connect('/data/sort.db')
db.execute('CREATE TABLE t (a)')
db.execute('WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 60000) '
           'INSERT INTO t SELECT hex(randomblob(500)) FROM n')
db.execute('CREATE INDEX i ON t (a)')
db.close()
import os
os.remove('/data/sort.db')
print('fine')
"""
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


def up():
    compose("up", "-d", "--wait", "--wait-timeout", "90", "--no-build")


def setting_up() -> str:
    up()
    until("starts on an empty data folder, with the real runner", "ok")
    check("lets nobody in without a token", get("/api/v1/browse")[0] == 401)
    check("SQLite can sort more than /tmp holds", inside("icetune", SORT, fine=False) == "fine")
    command = ("exec", "-T", "icetune", "python", "-m")
    compose(*command, "icetune.connectors.fixture.library", "/extensions/fixture/fixtures")
    compose("exec", "-T", "icetune", "mkdir", "-p", "/extensions/playlists")  # as in docs/PLAYLISTS.md
    compose("cp", "README.md", "icetune:/extensions/playlists/")
    check("a file can be copied into the folder for playlists",
          "IceTune" in inside("icetune", "print(open('/extensions/playlists/README.md').read())"))
    compose(*command, "icetune", "instance", "add", "fixture", "fixture", "--name", "Test files")
    token = compose(*command, "icetune", "client", "add", "Image test").decode().split()[-1]
    compose("restart", "icetune")
    return token


def panel(own_token):
    """The administrator's way in, and the panel in a real browser where there is one."""
    def admin(action):
        return compose("exec", "-T", "icetune", "python", "-m", "icetune", "admin", action).decode()

    def new_code():
        return admin("code").split("\n\n")[1].strip()

    made = admin("code")
    check("the code command says where the panel is", f"http://127.0.0.1:{os.environ['ICETUNE_ADMIN_PORT']}" in made
          and "ICETUNE_ADMIN_ADDRESS" in made and "isn't running" not in made, made)
    address = f"http://127.0.0.1:{os.environ['ICETUNE_ADMIN_PORT']}"
    with urllib.request.urlopen(address, timeout=10) as response:
        check("the panel is on its published port", b"<title>IceTune" in response.read())
    check("the test player's page is on the client API's port", b"test player" in get("/player")[2])
    check("the panel isn't", get("/")[0] == get("/api/state")[0] == 404)
    if "CHROMEWEBDRIVER" in os.environ:
        browser.test("panel", lambda page: browser.panel(page, address, new_code, check, lambda token: get(
            "/api/v1/me", headers={"Authorization": f"Bearer {token}"})[0]), check)
        until("the connector that the panel changed runs", "ok")
        browser.test("player", lambda page: browser.player(page, ADDRESS, own_token, check), check)
    else:
        print("no browser here: the pages themselves aren't tested")
    if "GECKOWEBDRIVER" in os.environ:
        browser.test("player in Firefox", lambda page: browser.firefox(page, ADDRESS, own_token, check), check,
                     browser.Firefox)


def secret_settings():
    """The panel's form for secrets, with a connector that only the tests have, mounted beside the built-in ones."""
    if "CHROMEWEBDRIVER" not in os.environ:
        return
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "connectors", "lab_feed")
    mount = f"{here}:/usr/local/lib/python3.13/site-packages/icetune/connectors/lab_feed:ro"

    def update():
        inside("icetune", """
from pathlib import Path
from icetune.api.store import Config
config = Config(Path("/data"))
it, = [i for i in config.instances() if i.id == "lab-feed"]
config.change_instance(it.id, it.name, it.settings | {"former": "f0rmer-value"})""")

    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as file:
        file.write("services:\n" + "".join(f"  {name}:\n    volumes: [{json.dumps(mount)}]\n"
                                           for name in ("icetune", "runner")))
        file.flush()
        run(*COMPOSE, "-f", "compose.yaml", "-f", file.name, "up", "-d", "--wait", "--wait-timeout", "90", "--no-build")
    code = compose("exec", "-T", "icetune", "python", "-m", "icetune", "admin", "code").decode().split("\n\n")[1]
    address = f"http://127.0.0.1:{os.environ['ICETUNE_ADMIN_PORT']}"
    browser.test("form for secrets", lambda page: browser.secret_settings(page, address, code.strip(), check, update),
                 check)
    log = compose("logs", "--no-color").decode()
    check("no secret is in the containers' logs", not any(s in log for s in ("hunter2x", "k3y-value", "t0ken-value")))
    up()
    until("without the test connector everything is back", "ok")


def opened():
    """ICETUNE_ADMIN_ADDRESS with this computer's own address, and with one that it doesn't have."""
    port = os.environ["ICETUNE_ADMIN_PORT"]
    own = run("hostname", "-I").decode().split()[0]

    def start(address):
        os.environ["ICETUNE_ADMIN_ADDRESS"] = address
        return subprocess.run([*COMPOSE, "up", "-d", "--wait", "--wait-timeout", "90", "--no-build"],
                              capture_output=True, text=True)

    try:
        start(own)
        with urllib.request.urlopen(f"http://{own}:{port}", timeout=10) as response:
            check("opened to the network, the panel answers there", b"<title>IceTune" in response.read())
        said = compose("exec", "-T", "icetune", "python", "-m", "icetune", "admin", "code").decode()
        check("  and the code command says so", f"http://{own}:{port}" in said and "only" not in said, said)
        failed = start("192.0.2.9")
        # docs/ADMIN.md warns about this. If it ever changes, so must that.
        check("with an address that this server doesn't have, Docker starts nothing and says why",
              failed.returncode and "192.0.2.9" in failed.stderr and get("/health")[0] == 0, failed.stderr)
    finally:
        del os.environ["ICETUNE_ADMIN_ADDRESS"]
    up()
    until("without the setting everything is back", "ok")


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
        added = sorted(right.removeprefix("CAP_") for right in host["CapAdd"] or [])
        check(f"{service}: rights {added or 'none'}", added == (["KILL", "SETGID", "SETUID"] if user == "0:0" else []))
        mounts = {m["Destination"]: m["Type"] for m in found["Mounts"]}
        check(f"{service}: nothing of the host's", not host["Privileged"] and not host["Devices"]
              and set(mounts.values()) == {"volume"} and "host" not in (host["PidMode"], host["IpcMode"],
                                                                         host["NetworkMode"]), mounts)
        wrote = inside(service, """
import errno
try:
    open('/usr/local/x', 'w')
except OSError as err:
    print(errno.errorcode[err.errno])""")
        check(f"{service}: can't write to its own programs", wrote == "EROFS", wrote)
    check("the image's own user has no rights", run(
        "docker", "image", "inspect", "-f", "{{.Config.User}}", os.environ["ICETUNE_IMAGE"]).strip() == b"10001:10001")
    processes = """
import json, pathlib
print(json.dumps([dict(l.split(":\\t", 1) for l in p.read_text().splitlines() if ":\\t" in l)
                  for p in pathlib.Path("/proc").glob("[0-9]*/status")]))"""
    connectors = [p for p in json.loads(inside("runner", processes)) if p["Uid"].split()[0] not in ("0",)]
    check("the connector runs under a user id of its own", [p["Uid"].split() for p in connectors] == [["20000"] * 4])
    ours = [p for p in json.loads(inside("icetune", processes)) if p["Pid"] == "1"]
    for name, found in (("the connector", connectors), ("IceTune", ours)):
        check(f"{name} has no rights, can't get any and is filtered", found and all(
            int(p["CapEff"], 16) == int(p["CapPrm"], 16) == int(p["CapAmb"], 16) == 0
            and p["NoNewPrivs"] == "1" and p["Seccomp"] == "2" for p in found), found)


def refusing(token):
    """The runner never runs connectors in a container more open than it should be, and changes nothing there."""
    def shared():
        return {path: oct(os.stat(path).st_mode) for path in ("/dev/shm", "/dev/mqueue", "/dev/pts", "/dev/ptmx")
                if os.path.exists(path)}

    before = shared()
    for name, (setting, said) in TOO_OPEN.items():
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as file:
            file.write(f"services:\n  runner:\n    {setting}\n")
            file.flush()
            run(*COMPOSE, "-f", "compose.yaml", "-f", file.name, "up", "-d", "--no-build", "--no-deps",
                "--force-recreate", "runner")
        end = time.monotonic() + 20
        while "wrong setting" not in (log := compose("logs", "--no-color", "runner").decode()):
            if time.monotonic() > end:
                break
            time.sleep(0.25)
        check(f"with {name}, the runner refuses and says why",
              f"wrong setting: {said}" in log and "ready" not in log, log)
        until("  IceTune says that it failed", "failed")
        status, _, body = get("/api/v1/browse", headers={"Authorization": f"Bearer {token}"})
        check("  and no connector runs", status == 502, (status, body))
    check("the host's own shared places are as they were", shared() == before and before["/dev/shm"] == "0o41777",
          (before, shared()))
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as file:
        file.write("services:\n  runner:\n    tty: true\n")
        file.flush()
        run(*COMPOSE, "-f", "compose.yaml", "-f", file.name, "up", "-d", "--no-build", "--no-deps",
            "--force-recreate", "runner")
    until("with a terminal it starts", "ok")
    compose("up", "-d", "--no-build", "--no-deps", "--force-recreate", "runner")
    until("with the right settings it starts again", "ok")


def data_folders():
    """IceTune names data it can't use and leaves it alone. It doesn't end, which would only make Docker start it again,
    and goes on by itself when that is put right."""
    image, name, volume = os.environ["ICETUNE_IMAGE"], "icetune-image-test-data", "icetune-image-test_odd"
    with_volume = ["--rm", "-v", f"{volume}:/data"]

    def says(what, options, wanted):
        run("docker", "run", "-d", "--name", name, "--restart", "unless-stopped", *options, image)
        end, log = time.monotonic() + 15, ""
        while wanted not in log and time.monotonic() < end:
            time.sleep(0.25)
            log = subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr
        restarts = run("docker", "inspect", "-f", "{{.State.Running}} {{.RestartCount}}", name).decode().strip()
        check(what, wanted in log and "Traceback" not in log and restarts == "true 0", (restarts, log))

    try:
        with tempfile.TemporaryDirectory() as folder:
            says("names a data folder that isn't its own", ["-v", f"{folder}:/data"],
                 "the data folder /data must exist")
            check("and leaves it alone", not os.listdir(folder))
            run("docker", "rm", "-f", name)
        run("docker", "run", *with_volume, image, "python", "-c",
            "import sqlite3; sqlite3.connect('/data/config.db').execute('PRAGMA user_version = 99')")
        says("leaves the data of a newer version alone", with_volume[1:], "newer version")
        run("docker", "rm", "-f", name)
        run("docker", "volume", "rm", volume)
        run("docker", "run", "--user", "0:0", *with_volume, image, "python", "-c",
            "import sqlite3; sqlite3.connect('/data/config.db').execute('PRAGMA user_version = 1')")
        says("names a data file that isn't its own", with_volume[1:], "/data/config.db must belong to user 10001")
        run("docker", "run", "--user", "0:0", *with_volume, image, "chown", "10001:10001", "/data/config.db")
        end = time.monotonic() + 30
        while b"serving on port" not in (log := subprocess.run(
                ["docker", "logs", name], capture_output=True).stderr) and time.monotonic() < end:
            time.sleep(0.5)
        check("and goes on once it is", b"serving on port" in log, log)
    finally:
        run("docker", "rm", "-f", name, fine=False)
        run("docker", "volume", "rm", volume, fine=False)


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
    check(f"the notice names all {len(parts)} packages", len(parts) > 70 and not missing, missing)
    for name in ("libyaml", "pyo3", "Rust's standard library"):
        check(f"the notice names {name}, which is compiled in", any(line.startswith(f"  {name}") for line in listed))
    for text in ("Mozilla Public License Version 2.0", "GNU GENERAL PUBLIC LICENSE",
                 "GNU LESSER GENERAL PUBLIC LICENSE", "Apache License", "PYTHON SOFTWARE FOUNDATION LICENSE",
                 "Permission is hereby granted, free of charge"):
        check(f"the notice holds the text: {text}", text in notice)
    labels = json.loads(run("docker", "image", "inspect", "-f", "{{json .Config.Labels}}", os.environ["ICETUNE_IMAGE"]))
    version, commit = (labels[f"org.opencontainers.image.{name}"] for name in ("version", "revision"))
    check("the notice and the labels name the version and the commit", commit == os.environ["ICETUNE_COMMIT"]
          and f"Version: {version}\nCommit:  {commit}\n" in notice, labels)
    sources = inside("icetune", "print(open('/usr/share/licenses/icetune/SOURCES.txt').read())").splitlines()
    check(f"{len(sources)} source packages are listed for a release", len(sources) > 30 and all(
        any(s.startswith(start) for s in sources) for start in ("debian glibc ", "pypi publicsuffixlist ")), sources)
    check("no apt, and nothing that only it needs", not {"apt", "sqv"} & {p.split()[0] for p in found["debian"]})
    check("IceTune's own licence is there", found["own"] > 30_000)
    check("no program runs with another user's rights", not found["rights"], found["rights"])
    check("no pip, and nothing left from building", not found["pip"] and not found["tmp"], found["tmp"])
    print(f"::group::the notice's list ({len(notice) // 1024} KiB with the texts)")
    print(notice.split("=" * 100)[0], "::endgroup::", sep="\n")


def main():
    token = setting_up()
    until("starts with a connector", "ok")
    ids = playing(token)
    closed()
    panel(token)
    secret_settings()
    opened()
    content()

    compose("stop", "runner")
    until("says so when the runner is gone", "failed")
    check("answers 503 then", get("/health")[0] == 503)
    compose("start", "runner")
    until("recovers when it is back", "ok")
    refusing(token)
    data_folders()
    killed.test(run, check)
    began = time.monotonic()
    compose("down", "-t", "10")  # the volumes stay
    check("stops when asked", time.monotonic() - began < 9, time.monotonic() - began)
    up()
    until("starts again on its existing data folder", "ok")
    check("the token and every id are the same after that", playing(token) == ids)
    print(f"{len(failures)} failed")
    sys.exit(bool(failures))


if __name__ == "__main__":
    main()
