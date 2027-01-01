# SPDX-License-Identifier: GPL-3.0-or-later
"""How much one client may ask at once. Ordinary use must never meet a limit, and whoever meets one is told so."""
import asyncio
import re
import socket
import time

import pytest
from test_api import PNG, lab, until  # noqa: F401
from test_databases import stuck

from icetune import sdk
from icetune.api import limits, server
from icetune.runtime import channel


async def pictures(it, count):
    shelf = await it.shelf("covers")
    folder = it.folder / "extensions/shelf"
    for n in range(count):
        (folder / f"{n}.png").write_bytes(PNG + bytes(300_000))
    shelf.items = {f"{n}.png": sdk.Item(f"{n}.png", "track", f"{n}", art=sdk.File(f"{n}.png")) for n in range(count)}
    return [i["art"] for i in (await it.good(f"/api/v1/search?q=x&limit={count}"))["items"]]


@pytest.mark.parametrize("people", [1, 3])
def test_a_household_meets_no_limit(lab, people):  # noqa: F811
    """Home pages with 12 lists and 60 pictures, all at once, from one client: an app such as Jellyfin's server asks for
    everybody. Every source takes a second for its answer."""
    async def test(it):
        art = await pictures(it, 60)
        slow = await it.shelf("slow", "a", "b")
        slow.acts = {"search": 1, "browse": 1}
        lists = [f"/api/v1/search?q=list{n}&instance=slow" for n in range(8)] + ["/api/v1/browse?instance=slow"] * 4
        answers = await asyncio.gather(*(it.ask(path) for path in (lists + art) * people))
        assert {status for status, _, _ in answers} == {200}
        pages = [body for _, _, body in answers if isinstance(body, dict)]
        assert len(pages) == 12 * people and all(len(p["items"]) == 2 and not p["partial"] for p in pages)
        assert all(body == PNG + bytes(300_000) for _, _, body in answers if isinstance(body, bytes))

    lab(test)


def test_who_meets_a_limit_is_told(lab, monkeypatch):  # noqa: F811
    """Never an empty list, which an app would take for "nothing found"."""
    for name, value in (("WAIT", 0.3), ("LISTS", 2)):
        monkeypatch.setattr(limits, name, value)

    async def test(it):
        shelf = await it.shelf("one", "a")
        shelf.acts = {"search": 1}
        _, other = it.config.add_client("Other", ["catalogue"])
        mine = [asyncio.create_task(it.ask("/api/v1/search?q=x")) for _ in range(4)]
        await asyncio.sleep(0.05)
        theirs = await it.ask("/api/v1/search?q=x", token=other)
        assert theirs[0] == 200 and theirs[2]["items"]  # another client has places of its own
        answers = sorted(await asyncio.gather(*mine), key=lambda a: a[0])
        assert [status for status, _, _ in answers] == [200, 200, 429, 429]
        for _, headers, body in answers[2:]:
            assert body["type"].endswith("rate-limited") and "items" not in body
            assert re.fullmatch("[1-9][0-9]*", headers["Retry-After"])
        shelf.acts = {}
        assert (await it.ask("/api/v1/search?q=x"))[0] == 200  # the places are free again
        assert not it.api.lists.of_client

    lab(test)


def test_too_many_waiting(lab, monkeypatch):  # noqa: F811
    for name, value in (("LISTS", 1), ("WAITING", 2)):
        monkeypatch.setattr(limits, name, value)

    async def test(it):
        shelf = await it.shelf("one", "a")
        shelf.acts = {"search": 0.5}
        asked = [asyncio.create_task(it.ask("/api/v1/search?q=x")) for _ in range(5)]
        answers = await asyncio.gather(*asked)
        assert sorted(a[0] for a in answers) == [200] * 3 + [429] * 2

    lab(test)


def test_places_are_given_back(monkeypatch):
    monkeypatch.setattr(limits, "WAIT", 0.05)

    async def test():
        places = limits.Places(each=2, total=3)
        gate = asyncio.Event()

        async def hold(client):
            async with places.of(client):
                await gate.wait()

        holding = [asyncio.create_task(hold(c)) for c in "aab"]
        await asyncio.sleep(0.01)
        for client in "abc":  # a has both of its own, and all three are taken
            with pytest.raises(server.Problem) as caught:
                await hold(client)
            assert caught.value.name == "rate-limited"
        holding[0].cancel()
        await asyncio.sleep(0.01)
        gate.set()
        await asyncio.gather(*holding, return_exceptions=True)
        for _ in range(5):
            await asyncio.gather(*(hold(c) for c in "abc"))
        assert not places.of_client

    asyncio.run(test())


def test_unknown_tokens(lab, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "STRANGERS", 3)

    async def test(it):
        await it.good("/api/v1/me")
        async with stuck(it.config):
            strangers = [asyncio.create_task(it.ask("/api/v1/me", token=f"itk_{n:043}")) for n in range(3)]
            await asyncio.sleep(0.1)
            assert await it.problem("/api/v1/me", token=f"itk_{9:043}") == "rate-limited"
            known = asyncio.create_task(it.ask("/api/v1/me"))  # a known one waits its turn
            await asyncio.sleep(0.1)
            assert not known.done()
        assert (await known)[0] == 200 and {(await s)[0] for s in strangers} == {401}
        assert await it.problem("/api/v1/me", token=f"itk_{9:043}") == "token-invalid"

    lab(test)


def test_playing_gets_past_slow_lists(lab, monkeypatch):  # noqa: F811
    async def test(it):
        shelf = await it.shelf("one", "a")
        shelf.streams["a"] = sdk.Stream(sdk.Held(), sdk.Format("mp3"), live=True)
        id = await it.first()
        shelf.acts = {"search": 2}
        tokens = [it.config.add_client(f"c{n}", ["catalogue"])[1] for n in range(6)]
        lists = [asyncio.create_task(it.ask(f"/api/v1/search?q={n}", token=token)) for token in tokens
                 for n in range(8)]
        await until(lambda: shelf.asked.count("search") >= channel.MAX_LISTS + 1)
        began = time.monotonic()
        await it.good(f"/api/v1/items/{id}/resolve", "POST")
        assert time.monotonic() - began < 1
        for task in lists:
            task.cancel()
        await asyncio.gather(*lists, return_exceptions=True)

    lab(test)


def test_a_picture_that_nobody_takes(lab, monkeypatch):  # noqa: F811
    """It is sent in pieces, and its place is free again after a while."""
    monkeypatch.setattr(server, "ART_TIME", 0.5)

    async def test(it):
        art, = await pictures(it, 1)
        (it.folder / "extensions/shelf/0.png").write_bytes(PNG + bytes(9_000_000))
        narrow = socket.socket()
        narrow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        narrow.connect((it.http.host, it.http.port))
        _, writer = await asyncio.open_connection(sock=narrow)
        writer.write(f"GET {art} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {it.token}\r\n\r\n".encode())
        await writer.drain()
        await until(lambda: it.api.pictures.of_client)
        await until(lambda: not it.api.pictures.of_client, 5)
        writer.close()
        status, headers, data = await it.ask(art)  # control: who takes it gets it whole
        assert status == 200 and len(data) == len(PNG) + 9_000_000 == int(headers["Content-Length"])
        status, headers, data = await it.ask(art, "HEAD")
        assert status == 200 and not data
        (it.folder / "extensions/shelf/0.png").write_bytes(PNG + bytes(server.MAX_ART))
        assert await it.problem(art) == "source-failed"

    lab(test)
