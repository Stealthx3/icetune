# SPDX-License-Identifier: GPL-3.0-or-later
"""IceTune's supervisor against the real runner: the fixture provider works, and a connector that misbehaves is ended
and started again on its own."""
import asyncio
import logging
import sys
from pathlib import Path

from icetune import manifest as manifests
from icetune.connectors.fixture import library
from icetune.runtime.channel import CallError
from icetune.runtime.gateway import Gateway
from icetune.runtime.supervisor import Supervisor, built_in

failed = []
SIZE = 2 * 1024 * 1024


class Canned:
    """A way out that answers by itself; tests/egress has the real one."""

    at_home = content_at_home = False

    async def fetch(self, _args, piece):
        for _ in range(8):
            await piece(b"x" * (SIZE // 8))
        return {"status": 200, "url": "https://api.example.org/a", "headers": {"x-a": "b"}}

    async def close(self):
        pass



def check(name, ok, detail=""):
    print(f"{'ok  ' if ok else 'FAIL'} runtime: {name}{f' ({detail})' if detail else ''}", flush=True)
    if not ok:
        failed.append(name)


async def until(condition, seconds=30):
    try:
        async with asyncio.timeout(seconds):
            while not condition():
                await asyncio.sleep(0.05)
    except TimeoutError:
        return False
    return True


async def main():
    known = library.write(Path("/extensions/fixture/fixtures"))
    odd = manifests.check({
        "manifest": 0, "id": "odd", "name": "Odd", "version": "1.0.0", "kind": "code",
        "entry": "lab_sdk_connectors:Odd", "api": "0.1", "capabilities": ["search"],
        "content": ["track"], "license": "MIT", "hosts": [{"host": "api.example.org", "purpose": "P"}],
        "resources": {"memory_mb": 64}})
    gateway = Gateway()
    gateway.line = lambda *_: Canned()
    async with Supervisor("/extensions", gateway=gateway) as supervisor:
        fixture = supervisor.add("fixture", built_in()["fixture"])
        check("the fixture provider starts", await until(lambda: fixture.status == "ok"), fixture.problem or "ok")
        check("the runner says how much memory it has", supervisor.launcher.memory_mb == 512)
        albums = await fixture.browse("folder:albums", 50)
        titles = []
        for album in albums.items:
            titles += [t.title for t in (await fixture.browse(album.key, 50)).items]
        check("it lists every fixture track", titles == [t["title"] for t in known["tracks"]], f"{len(titles)} tracks")
        found = (await fixture.search(titles[0], ["track"], 5)).items[0]
        stream = await fixture.resolve(found.key)
        with open(fixture.folder.open(stream.source.path), "rb") as f:
            check("IceTune opens the file it names", f.read(4) == b"RIFF", stream.source.path)
        folder = Path("/extensions/playlists")
        folder.mkdir()
        (folder / "a.xspf").write_text("<playlist><title>Evening</title><trackList><track><location>a.mp3</location>"
                                       "</track><track><location>http://nas.local/b</location></track></trackList>"
                                       "</playlist>")
        lists = supervisor.add("playlists", built_in()["playlists"])
        check("the playlists connector starts", await until(lambda: lists.status == "ok"), lists.problem or "ok")
        shown, = (await lists.browse(None, 50)).items
        entry, = (await lists.browse(shown.key, 50)).items
        path = (await lists.resolve(entry.key)).source.path
        check("it reads a playlist", (shown.title, path) == ("Evening", "a.mp3"), f"{shown.title}, {path}")
        check("  and says what it left out", "1 in your home network" in lists.note, lists.note)
        await supervisor.remove("playlists")
        station = (await fixture.search("loop", ["station"], 5)).items[0]
        audio = fixture.listen(station.key)
        size = sum([len(await anext(audio)) for _ in range(5)])
        await audio.aclose()
        check("a station it holds open can be heard", size == 44 + 4 * 16000, f"{size} bytes")

        bad = supervisor.add("odd", odd, package="/work/tests")
        check("a second connector starts from its own package", await until(lambda: bad.status == "ok"))
        answer = (await bad.search("fetch", [], 5)).items[0].title
        check("it gets an answer that IceTune fetched", answer == f"200 b {SIZE}", answer)
        try:
            await bad.search("crash", [], 5)
            check("a crash fails the call", False)
        except CallError as err:
            check("a crash fails the call", err.kind == "unavailable", str(err))
        await until(lambda: bad.status == "failed")
        check("the reason is known", bad.problem == "it crashed", bad.problem)
        check("it starts again by itself", await until(lambda: bad.status == "ok") and bad.starts == 2)
        check("it works again", len((await bad.search("fine", [], 5)).items) == 1)
        check("the fixture provider never noticed", fixture.starts == 1 and bool((await fixture.browse(None, 5)).items))
    print(f"\n{len(failed)} failed")


logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
asyncio.run(main())
sys.exit(1 if failed else 0)
