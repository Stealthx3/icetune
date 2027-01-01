# SPDX-License-Identifier: GPL-3.0-or-later
"""Audio and pictures from addresses through the client API, the real gateway and a made-up internet: what goes to the
source, what comes back to the app, and what happens with a source that misbehaves."""
import asyncio

import pytest
from aiohttp import ClientPayloadError
from test_api import PNG, SHELF, SHELVES, OnShelf, lab  # noqa: F401 - lab is a fixture
from test_gateway import PRIVATE, File, answer, made_up, to
from test_runtime import until

from icetune import manifest as manifests
from icetune import sdk
from icetune.api import server, streams
from icetune.runtime import gateway

OPEN = manifests.check(SHELF.data | {"headers": ["X-Key"], "hosts": [
    {"host": "api.example.org", "schemes": ["http", "https"], "purpose": "P"}], "open_hosts": {
        "from": ["content"], "schemes": ["http", "https"], "ports": "any", "purpose": "P"}})
RADIO = "http://radio.example.com"
SONG = b"ID3" + bytes(range(256)) * 3000
MP3 = "Content-Type: audio/mpeg"


@pytest.fixture
def there(lab, monkeypatch):  # noqa: F811
    """there(test): calls test(lab, world) with one instance, `one`, that may return any public address."""
    def runner(test):
        async def inner(it):
            async with made_up(monkeypatch) as world:
                world.local.add(it.http.server.port)
                it.sup.gateway, SHELVES["one"] = world.gateway, OnShelf("a")
                instance = it.sup.add("one", OPEN)
                await until(lambda: instance.status == "ok")
                try:
                    await test(it, world)
                finally:
                    await it.sup.remove("one")

        lab(inner)

    return runner


async def resolved(it, url=f"{RADIO}/a", format="mp3", headers=None, **about):
    SHELVES["one"].streams["a"] = sdk.Stream(sdk.Url(url, headers or {}), sdk.Format(format), **about)
    return await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST")


async def play(it, url, span=None, **headers):
    headers |= {"Range": span} if span else {}
    return await it.ask(url, token="", headers={k.replace("_", "-"): v for k, v in headers.items()})


# What goes where


def test_what_the_source_and_the_app_learn(there, caplog):
    caplog.set_level("INFO")
    secret = "t0ken-9f8e7d"

    async def test(it, world):
        world.pages[f"/a?token={secret}"] = File(
            SONG, MP3, "ETag: \"x1\"", "Accept-Ranges: bytes", "Set-Cookie: a=b", "X-Powered-By: x", "Refresh: 0",
            "Link: <http://radio.example.com/>", "Access-Control-Allow-Origin: *", "Cache-Control: public")
        stream = await resolved(it, f"{RADIO}/a?token={secret}", headers={"X-Key": "k"}, duration=10)
        status, headers, data = await it.ask(stream["url"], headers={
            "Cookie": "c=d", "Referer": "http://app.example/", "User-Agent": "App", "X-Forwarded-For": "192.0.2.7",
            "Accept-Language": "de", "If-None-Match": '"x1"', "If-Modified-Since": "Thu, 01 Jan 2026 00:00:00 GMT"})
        assert (status, data) == (200, SONG)
        (_, method, _, sent, _), = world.requests
        assert method == "GET" and sent == {
            "host": "radio.example.com", "user-agent": gateway.AGENT, "accept-encoding": "identity", "accept": "*/*"}
        assert headers["Content-Type"] == "audio/mpeg" and headers["Content-Length"] == str(len(SONG))
        assert set(headers) == {
            "Content-Type", "Content-Length", "Accept-Ranges", "Etag", "Referrer-Policy", "X-IceTune-Source-Format",
            "Content-Security-Policy", "X-Content-Type-Options", "Server", "Cache-Control", "Date"}
        assert headers["ETag"] != '"x1"' and headers["Server"] == "IceTune" and headers["Cache-Control"] == "no-store"
        said = f"{stream} {dict(headers)}"
        world.pages[f"/a?token={secret}"] = answer(b"", status="404 Not Found")
        said += str(await play(it, stream["url"]))
        assert secret not in said + caplog.text and "radio.example.com" not in said
        # Only the manifest's own hosts get the connector's headers.
        world.pages["/own"] = answer(SONG, MP3)
        await play(it, (await resolved(it, "http://api.example.org/own", headers={"X-Key": "k"}))["url"])
        assert world.requests[-1][3]["x-key"] == "k"

    there(test)


def test_a_head_request_asks_nobody(there):
    async def test(it, world):
        status, headers, _ = await it.ask((await resolved(it))["url"], "HEAD", token="")
        assert status == 200 and headers["Content-Type"] == "audio/mpeg" and not world.connects

    there(test)


# Parts


def test_parts(there):
    async def test(it, world):
        world.pages["/a"] = File(SONG, MP3, 'ETag: "x1"')
        url, size = (await resolved(it))["url"], len(SONG)
        tag = (await play(it, url))[1]["ETag"]
        for span, part in (("bytes=0-", SONG), ("bytes=5-9", SONG[5:10]), ("bytes=-7", SONG[-7:]),
                           (f"bytes={size - 1}-{size + 50}", SONG[-1:]), (f"bytes=-{size * 2}", SONG)):
            for more in ({}, {"If_Range": tag}):
                status, headers, data = await play(it, url, span, **more)
                start = size - len(part) if "=-" in span else int(span[6:].split("-")[0])
                assert (status, data) == (206, part) and headers["ETag"] == tag
                assert headers["Content-Range"] == f"bytes {start}-{start + len(part) - 1}/{size}"
                assert headers["Content-Length"] == str(len(part)) and headers["Accept-Ranges"] == "bytes"
        status, headers, _ = await play(it, url, f"bytes={size}-")
        assert status == 416 and headers["Content-Range"] == f"bytes */{size}"
        for span in ("bytes=9-5", "bytes=-", "bytes=0-1,3-4", "items=0-1", "bytes=a-", "bytes=0-1\tx"):
            assert (await play(it, url, span))[0] == 200 and "range" not in world.requests[-1][3]
        assert (await play(it, url, "bytes=5-9", If_Range='"other"'))[2] == SONG  # the app has an older one

    there(test)


def test_a_file_that_changes(there):
    async def test(it, world):
        world.pages["/a"] = File(SONG, MP3, 'ETag: "x1"')
        url = (await resolved(it))["url"]
        tag = (await play(it, url))[1]["ETag"]
        new = SONG + b"more"
        world.pages["/a"] = File(new, MP3, 'ETag: "x2"')
        assert (await play(it, url, "bytes=5-9", If_Range=tag))[2] == new  # whole, so that nothing is mixed
        world.pages["/a"] = File(SONG, MP3)
        status, _, body = await play(it, url, "bytes=5-9")  # the app didn't ask for the same one, but would mix them
        assert status == 502 and "has changed" in body["detail"]
        world.pages["/a"] = File(new, "Content-Type: audio/flac")
        assert (await play(it, url, "bytes=5-9"))[0] == 502
        status, headers, data = await play(it, url)
        assert (status, data) == (200, new) and "ETag" not in headers  # nothing says which one it is
        assert (await play(it, url, "bytes=5-9", If_Range=tag))[0] == 200

    there(test)


def test_a_source_without_parts(there):
    async def test(it, world):
        world.pages["/a"] = File(SONG, MP3, parts=False)
        url = (await resolved(it))["url"]
        status, headers, data = await play(it, url, "bytes=5-9")
        assert (status, data) == (200, SONG) and "Accept-Ranges" not in headers and "Content-Range" not in headers
        world.pages["/a"] = File(SONG, MP3)
        url = (await resolved(it, live=True))["url"]
        status, headers, _ = await play(it, url, "bytes=5-9")
        assert status == 200 and "range" not in world.requests[-1][3] and "ETag" not in headers

    there(test)


@pytest.mark.parametrize("headers", [
    ["Content-Range: bytes 6-10/1000"], ["Content-Range: bytes 5-10/1000"], ["Content-Range: bytes 5-9/7"], [],
    ["Content-Range: bytes 5-4/1000"], ["Content-Range: x"], ["Content-Range: bytes 5-8/1000"],
    ["Content-Range: bytes 5-9/1000", "Content-Range: bytes 0-4/1000"]])
def test_wrong_parts(there, headers):
    async def test(it, world):
        world.pages["/a"] = answer(b"12345", MP3, *headers, status="206 Partial Content")
        url = (await resolved(it))["url"]
        assert (await play(it, url, "bytes=5-9"))[0] == 502
        assert (await play(it, url))[0] == 502  # nobody asked for a part

    there(test)


# What counts as audio


@pytest.mark.parametrize("said, format, data, shown", [
    ("audio/mpeg; charset=x", "other", b"x", "audio/mpeg"), ("Audio/AACP", "other", b"x", "audio/aac"),
    ("application/ogg", "other", b"x", "audio/ogg"), ("audio/x-flac", "mp3", b"x", "audio/flac"),
    ("application/octet-stream", "mp3", b"x", "audio/mpeg"), (None, "flac", b"x", "audio/flac"),
    (None, "other", b"ID3\4", "audio/mpeg"), (None, "other", b"\xff\xfb\x90", "audio/mpeg"),
    (None, "other", b"\xff\xf1\x50", "audio/aac"), (None, "other", b"OggS", "audio/ogg"),
    (None, "other", b"fLaC", "audio/flac"), (None, "other", b"RIFF1234WAVE", "audio/wav"),
    (None, "other", b"1234ftypM4A ", "audio/mp4"), (None, "other", b"\x1a\x45\xdf\xa3", "audio/webm"),
    (None, "other", b"what", None), (None, "mp3", b" <!DOCTYPE html>", None), (None, "mp3", b"", None),
    ("text/html", "mp3", b"ID3", None), ("image/svg+xml", "mp3", b"ID3", None), ("text/plain", "mp3", b"ID3", None),
    ("audio/x-mpegurl", "mp3", b"#EXTM3U", None), ("multipart/byteranges", "mp3", b"ID3", None),
    ("audio/html", "mp3", b"ID3", None),
])
def test_only_audio_is_passed_on(there, said, format, data, shown):
    async def test(it, world):
        world.pages["/a"] = answer(data, *([f"Content-Type: {said}"] if said else []))
        status, headers, _ = await play(it, (await resolved(it, format=format))["url"])
        kind = headers["Content-Type"].partition(";")[0]
        assert (status, kind) == ((200, shown) if shown else (502, "application/problem+json"))

    there(test)


def test_a_part_keeps_the_kind_of_the_whole(there):
    """The middle of a file says nothing about its kind."""
    async def test(it, world):
        world.pages["/a"] = File(SONG)
        url = (await resolved(it, format="other"))["url"]
        assert (await play(it, url, "bytes=5-9"))[0] == 502
        assert (await play(it, url))[0] == 200
        status, headers, _ = await play(it, url, "bytes=5-9")
        assert status == 206 and headers["Content-Type"] == "audio/mpeg"

    there(test)


# Sources that fail or misbehave


def test_answers_that_are_no_audio(there):
    async def test(it, world):
        url = (await resolved(it))["url"]
        for status in ("401 Unauthorized", "404 Not Found", "500 Internal Server Error", "204 No Content"):
            world.pages["/a"] = answer(b"", MP3, status=status)
            code, _, body = await play(it, url)
            assert code == 502 and status[:3] in body["detail"]
        world.names["radio.example.com"] = OSError("no such name")
        assert "can't be reached" in (await play(it, url))[2]["detail"]

    there(test)


def test_redirects(there, caplog):
    caplog.set_level("INFO")

    async def test(it, world):
        world.pages["/b"] = File(SONG, MP3)
        world.pages["/a"] = to("http://two.example.org/b")
        url = (await resolved(it))["url"]
        assert (await play(it, url, "bytes=5-9"))[2] == SONG[5:10]
        assert world.requests[-1][3]["range"] == "bytes=5-9"
        seen = len(world.connects)
        for place in (f"http://{PRIVATE}/b", "http://nas.local/b", "http://two.example.org:22/b",
                      "ftp://two.example.org/"):
            world.pages["/a"] = to(place)
            status, _, body = await play(it, url)
            assert status == 502 and body["detail"] == gateway.UNREACHABLE
        assert all(at[0] != PRIVATE for at in world.connects[seen:])
        assert "must not point at a private" in caplog.text  # the log says why

    there(test)


def test_a_source_that_breaks_off(there):
    async def test(it, world):
        async def half(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\nContent-Type: audio/mpeg\r\n\r\nhalf")
            await writer.drain()

        async def part(writer):
            writer.write(b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 5-9/1000\r\nConnection: close\r\n"
                         b"Content-Type: audio/mpeg\r\n\r\n123")
            await writer.drain()

        async def more(writer):
            writer.write(b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes 5-9/1000\r\nConnection: close\r\n"
                         b"Content-Type: audio/mpeg\r\n\r\n123456789")
            await writer.drain()

        for page in (half, part, more):
            world.pages["/a"] = page
            url = (await resolved(it))["url"]
            if page is more:
                assert (await play(it, url, "bytes=5-9"))[2] == b"12345"
            else:
                with pytest.raises(ClientPayloadError):  # cut off, so that a player can tell
                    await play(it, url, None if page is half else "bytes=5-9")
        await until(lambda: not any(e.open for e in it.api.streams.entries.values()))
        await until(lambda: not any(s.fileno() >= 0 for _, _, s in world.gateway.sockets))

    there(test)


def test_a_source_that_goes_silent(there, monkeypatch):
    monkeypatch.setattr(gateway, "SILENCE", 0.2)
    monkeypatch.setattr(streams, "FIRST_BYTE", 0.5)

    async def test(it, world):
        async def silent(writer):
            await asyncio.sleep(3600)

        async def head_only(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n\r\n")
            await asyncio.sleep(3600)

        async def begins(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n\r\nbegin")
            await asyncio.sleep(3600)

        url = (await resolved(it, live=True))["url"]
        for page in (silent, head_only):
            world.pages["/a"] = page
            assert (await play(it, url))[0] == 502
        world.pages["/a"] = begins
        with pytest.raises(ClientPayloadError):
            await play(it, url)

    there(test)


def test_a_source_without_an_end(there):
    """It is read only as fast as somebody listens, and ends with the listener."""
    sent = [0]

    async def test(it, world):
        async def endless(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n\r\n")
            try:
                while True:
                    writer.write(b"x" * 65536)
                    await writer.drain()
                    sent[0] += 65536
            except ConnectionError:
                sent.append("over")

        world.pages["/a"] = endless
        url = (await resolved(it))["url"]
        async with it.http.get(url) as response:
            await response.content.readexactly(100_000)
            await asyncio.sleep(0.5)
            before = sent[0]
            await asyncio.sleep(0.5)
            assert sent[0] == before < 30_000_000  # what the buffers on the way hold
        await until(lambda: sent[-1] == "over")
        await until(lambda: not any(e.open for e in it.api.streams.entries.values()))

    there(test)


def test_connections_of_one_app_and_one_instance(there, monkeypatch):
    monkeypatch.setattr(gateway, "SHARE", 6)

    async def test(it, world):
        async def station(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n\r\nx")
            await asyncio.sleep(3600)

        world.pages["/a"] = station
        opened, urls = [], [(await resolved(it, live=True))["url"] for _ in range(2)]
        for _ in range(streams.MAX_OPEN):
            opened.append(await it.http.get(urls[0]))
        assert (await play(it, urls[0]))[0] == 429
        for _ in range(2):
            opened.append(await it.http.get(urls[1]))
        assert [r.status for r in opened] == [200] * 6
        assert (await play(it, urls[1]))[0] == 502  # one instance's share of a server's connections
        for response in opened:
            response.close()

    there(test)


def test_audio_from_addresses_has_a_limit_of_its_own(there, monkeypatch):
    async def test(it, world):
        async def station(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n\r\nx")
            await asyncio.sleep(3600)

        world.pages["/a"] = station
        url = (await resolved(it, live=True))["url"]
        for limit in ("MAX_OPEN_INSTANCE", "MAX_OPEN_OUTSIDE"):
            with monkeypatch.context() as patch:
                patch.setattr(streams, limit, 2)
                opened = [await it.http.get(url) for _ in range(2)]
                assert (await play(it, url))[0] == 429
                for response in opened:
                    response.close()
                await until(lambda: not it.api.streams.outside, 20)

    there(test)


def test_an_address_at_home(there):
    """The app and the connector learn nothing, and the administrator does."""
    async def test(it, world):
        world.names["radio.example.com"] = [PRIVATE]
        body = (await play(it, (await resolved(it))["url"]))[2]
        assert body["detail"] == gateway.UNREACHABLE and not world.connects
        assert "home network" in it.sup.instances["one"].refusal
        world.names["radio.example.com"] = ["11.0.0.10"]  # pii-scan: allow (made up)
        world.pages["/a"] = File(SONG, MP3)
        assert (await play(it, (await resolved(it))["url"]))[0] == 200 and not it.sup.instances["one"].refusal

    there(test)


def test_removing_the_instance_ends_its_audio(there, monkeypatch):
    monkeypatch.setattr(streams, "CHECK", 0.05)

    async def test(it, world):
        async def station(writer):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: audio/mpeg\r\n\r\nx")
            await asyncio.sleep(3600)

        world.pages["/a"] = station
        async with it.http.get((await resolved(it, live=True))["url"]) as response:
            await it.sup.remove("one")
            with pytest.raises(ClientPayloadError):
                await response.read()
        it.sup.add("one", OPEN)

    there(test)


# Pictures


async def pictured(it, art=None):
    SHELVES["one"].items = {"a": sdk.Item("a", "track", "a", art=art or sdk.Url(f"{RADIO}/p?token=t0ken-9f8e7d"))}
    item, = (await it.good("/api/v1/search?q=x"))["items"]
    return item["art"]


def test_a_picture(there, caplog):
    caplog.set_level("INFO")

    async def test(it, world):
        world.pages["/p?token=t0ken-9f8e7d"] = answer(PNG, "Content-Type: text/html", "Set-Cookie: a=b")
        art = await pictured(it)
        status, headers, data = await it.ask(art, headers={"Cookie": "c=d", "Range": "bytes=0-1"})
        assert (status, data, headers["Content-Type"]) == (200, PNG, "image/png") and "Set-Cookie" not in headers
        assert not {"cookie", "range", "authorization"} & world.requests[-1][3].keys()
        assert headers["Cache-Control"] == "private, max-age=86400"
        assert (await it.ask(art, headers={"If-None-Match": headers["ETag"]}))[0] == 304
        world.pages["/p?token=t0ken-9f8e7d"] = answer(PNG + b"new")
        assert (await it.ask(art, headers={"If-None-Match": headers["ETag"]}))[0] == 200
        assert (await it.ask(art, "HEAD"))[1]["Content-Length"] == str(len(PNG) + 3)
        # The register keeps no address, so a new token needs nothing but the next question.
        assert not any("t0ken" in str(row) or "example.com" in str(row)
                       for table in ("items", "art") for row in it.register.db.execute(f"SELECT * FROM {table}"))
        world.pages["/q"] = answer(PNG + b"q")
        assert await pictured(it, sdk.Url(f"{RADIO}/q")) == art
        assert (await it.ask(art))[2] == PNG + b"q"
        (it.folder / "extensions/shelf/a.png").write_bytes(PNG)
        SHELVES["one"].items["a"].art = sdk.File("a.png")  # it may become a file
        assert (await it.ask(art))[2] == PNG
        assert "t0ken" not in caplog.text

    there(test)


def test_pictures_that_are_none(there, caplog):
    caplog.set_level("INFO")

    async def test(it, world):
        art = await pictured(it, sdk.Url(f"{RADIO}/p"))
        for page in (answer(b"<svg/>", "Content-Type: image/svg+xml"), answer(b"<html>", "Content-Type: image/png"),
                     answer(b"GIF89a", "Content-Type: image/gif"), answer(b""), answer(PNG, status="404 Not Found"),
                     answer(PNG + bytes(gateway.MAX_PICTURE)), to(f"http://{PRIVATE}/p")):
            world.pages["/p"] = page
            assert await it.problem(art) == "source-failed", page[:100]
        assert "must not point at a private" in caplog.text
        SHELVES["one"].items["a"].art = None
        assert await it.problem(art) == "not-found"
        SHELVES["one"].items = {}
        assert await it.problem(art) == "not-found"
        SHELVES["one"].acts = {"item": sdk.ConnectorError("no")}
        assert await it.problem(art) == "source-failed"

    there(test)


def test_pictures_take_a_limited_memory(there, monkeypatch):
    monkeypatch.setattr(server, "PICTURE_MEMORY", len(PNG) + 10)

    async def test(it, world):
        world.pages["/p"] = answer(PNG)
        art = await pictured(it, sdk.Url(f"{RADIO}/p"))
        for _ in range(3):  # each gives its room back
            assert (await it.ask(art))[0] == 200
        assert (await it.ask(art, "HEAD"))[0] == 200 and it.api.holding == 0
        it.api.holding = 50
        assert await it.problem(art) == "rate-limited"

    there(test)
