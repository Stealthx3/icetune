# SPDX-License-Identifier: GPL-3.0-or-later
"""The egress gateway with a made-up internet: a name server that is a dictionary, and connections that all end at one
local server, which answers as each test says. tests/egress runs it with real names, TLS and a packet count."""
import asyncio
import base64
import contextlib
import gzip
import ipaddress
import re
import socket
import threading
import time
import tracemalloc
from pathlib import Path

import pytest
from test_runtime import odd, quick, run, until  # noqa: F401 - quick and run are fixtures

from icetune import manifest as manifests
from icetune.runtime import gateway, urls
from icetune.runtime.channel import CallError
from icetune.runtime.gateway import UNREACHABLE, Gateway, GatewayError, Own

WEB = "11.0.0.10"  # pii-scan: allow (made up; nothing leaves this machine)
WEB2 = "11.0.0.11"  # pii-scan: allow (made up)
HOME = "11.0.0.99"  # pii-scan: allow (made up)
NEAR = "11.0.9.0/24"  # pii-scan: allow (made up)
PRIVATE = "10.0.0.5"  # pii-scan: allow (a private address that must be refused)
BOTH = ["https", "http"]
MANIFEST = manifests.check({
    "manifest": 0, "id": "odd", "name": "Odd", "version": "1.0.0", "kind": "code", "entry": "a:B", "api": "0.1",
    "capabilities": ["search", "resolve"], "content": ["track"], "license": "MIT", "headers": ["X-Key", "X-A"],
    "hosts": [{"host": h, "schemes": BOTH, "purpose": "P"} for h in ("api.example.org", "two.example.org")],
    "settings": [{"key": "feed", "type": "url", "label": "F"}],
    "open_hosts": {"from": ["content", "setting:feed"], "schemes": BOTH, "ports": "any", "purpose": "P"}})
ONLY_HTTPS = manifests.check(MANIFEST.data | {"open_hosts": {"from": ["content"], "purpose": "P"}})
API = "http://api.example.org"


def answer(body=b"", *headers, status="200 OK"):
    lines = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *headers]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


def to(place, status="302 Found"):
    return answer(b"", f"Location: {place}", status=status)


class File:
    """One that is served in parts, as usual servers do."""

    def __init__(self, data, *headers, parts=True):
        self.data, self.headers, self.parts = data, headers, parts

    def answer(self, asked):
        size, span = len(self.data), asked.get("range")
        if not self.parts or not span:
            return answer(self.data, *self.headers)
        first, last = span.removeprefix("bytes=").split("-")
        start = int(first) if first else max(0, size - int(last))
        end = min(size, int(last) + 1) if first and last else size
        if start >= end:
            return answer(b"", f"Content-Range: bytes */{size}", status="416 Range Not Satisfiable")
        return answer(self.data[start:end], f"Content-Range: bytes {start}-{end - 1}/{size}", *self.headers,
                      status="206 Partial Content")


class World:
    def __init__(self, gate, names):
        self.gateway, self.names, self.asked = gate, names, []
        self.pages = {"/": answer(b"hello", "X-A: 1", "x-a: 2")}
        self.connects, self.dead, self.requests, self.served = [], set(), [], 0
        self.lines = []
        self.local = set()  # ports on this machine that the test itself talks to

    def line(self, manifest=MANIFEST, secrets=(), **settings):
        self.lines.append(self.gateway.line(manifest, settings, list(secrets)))
        return self.lines[-1]

    async def serve(self, reader, writer):
        self.served += 1
        number = self.served
        with contextlib.suppress(asyncio.IncompleteReadError, ConnectionError):
            while True:
                head = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
                method, path, _ = head[0].split()
                headers = {k.lower(): v for k, _, v in (line.partition(": ") for line in head[1:] if line)}
                body = await reader.readexactly(int(headers.get("content-length", 0)))
                self.requests.append((number, method, path, headers, body))
                page = self.pages[path]
                if isinstance(page, File):
                    page = page.answer(headers)
                if callable(page):
                    await page(writer)
                    break
                writer.write(page[: page.index(b"\r\n\r\n") + 4] if method == "HEAD" else page)
                await writer.drain()
        writer.close()

    async def fetch(self, url=API + "/", method="GET", line=None, headers=None, body=None):
        pieces = []

        async def piece(data):
            pieces.append(bytes(data))

        args = {"method": method, "url": url, "headers": headers or {}}
        if body is not None:
            args["body"] = base64.b64encode(body).decode()
        said = await (line or self.lines[0]).fetch(args, piece)
        return said, b"".join(pieces)

    async def refused(self, *args, match="", text=UNREACHABLE, **more):
        with pytest.raises(GatewayError) as caught:
            await self.fetch(*args, **more)
        assert re.search(match, caught.value.reason), caught.value.reason
        assert text is None or str(caught.value) == text
        return caught.value


@contextlib.asynccontextmanager
async def made_up(monkeypatch, own=None):
    """The made-up internet, as a World, while it lasts."""
    def ask(name):
        it.asked.append(name)
        found = it.names[name]
        if isinstance(found, Exception):
            raise found
        return found() if callable(found) else list(found)

    it = World(None, {"api.example.org": [WEB], "two.example.org": [WEB2], "radio.example.com": [WEB]})
    real = asyncio.selector_events.BaseSelectorEventLoop.sock_connect

    async def sock_connect(loop, sock, address):
        if sock.family == socket.AF_INET and address[1] not in it.local:
            it.connects.append(address)
            if address[0] in it.dead:
                raise ConnectionRefusedError("nobody there")
            address = ("127.0.0.1", it.port)
        await real(loop, sock, address)

    with monkeypatch.context() as patch:
        patch.setattr(asyncio.selector_events.BaseSelectorEventLoop, "sock_connect", sock_connect)
        near = ipaddress.ip_network(NEAR)
        it.gateway = Gateway(own or Own([ipaddress.ip_network(HOME)], ask=ask, connected=lambda: [near]), ask)
        server = await asyncio.start_server(it.serve, "127.0.0.1", 0)
        it.port = server.sockets[0].getsockname()[1]
        it.line()
        try:
            yield it
        finally:
            for line in it.lines:
                await line.close()
            server.close()


@pytest.fixture
def world(monkeypatch):
    def runner(test, own=None):
        async def main():
            async with made_up(monkeypatch, own) as it, asyncio.timeout(25):
                await test(it)

        asyncio.run(main())

    return runner


# Who may ask for what


def test_a_request_and_its_answer(world):
    async def test(it):
        said, body = await it.fetch(headers={"X-Key": "k"})
        assert body == b"hello"
        assert said == {"status": 200, "url": API + "/", "headers": {"content-length": "5", "x-a": "1, 2"}}
        it.pages["/a%2Fb/../c?q=%20x&y"] = answer(b"", status="404 Not Found")
        said, _ = await it.fetch(API + "/a%2Fb/../c?q=%20x&y#part", "POST", body=b"\0body")
        assert said["status"] == 404
        (_, method, _, headers, _), (_, method2, path2, _, body2) = it.requests
        assert method == "GET" and headers["host"] == "api.example.org" and headers["x-key"] == "k"
        assert headers["user-agent"] == gateway.AGENT and headers["accept-encoding"] == "gzip, deflate"
        assert (method2, path2, body2) == ("POST", "/a%2Fb/../c?q=%20x&y", b"\0body")  # as it was checked
        assert it.connects == [(WEB, 80)]  # one connection for both
        said, body = await it.fetch(method="HEAD")
        assert said["status"] == 200 and body == b""

    world(test)


@pytest.mark.parametrize("wish", [
    {"url": "http://radio.example.com/"}, {"url": "https://api.example.org:8443/"}, {"url": "http://localhost/"},
    {"url": "file:///etc/passwd"}, {"url": None}, {"url": f"http://{PRIVATE}/"}, {"method": "PUT"}, {"method": "get"},
    {"method": None}, {"method": "CONNECT"}, {"body": b"x"}, {"headers": {"Host": "x"}},
    {"headers": {"X-A": "a\r\nB: c"}},
    {"headers": {"Content-Length": "3"}}, {"method": "POST", "body": b"x" * (gateway.MAX_SENT + 1)},
])
def test_what_a_connector_may_not_ask(world, wish):
    async def test(it):
        err = await it.refused(**wish, text=None)
        assert str(err) == err.reason  # its own mistake, so it is told
        assert not it.asked and not it.connects

    world(test)


def test_a_setting_s_address_is_reached_on_its_own_scheme_and_port_only(world):
    async def test(it):
        line = it.line(feed="http://radio.example.com:8000/list")
        assert (await it.fetch("http://radio.example.com:8000/", line=line))[1] == b"hello"
        assert it.connects == [(WEB, 8000)] and it.requests[0][3]["host"] == "radio.example.com:8000"
        for url in ("http://radio.example.com/", "https://radio.example.com:8000/"):
            await it.refused(url, line=line, match="not on one of", text=None)

    world(test)


# Where a name leads

SPECIAL = [PRIVATE, HOME, "11.0.9.7",  # pii-scan: allow (made up)
           "127.0.0.1", "169.254.169.254", "100.64.0.1", "192.0.0.9",  # pii-scan: allow (must be refused)
           "168.63.129.16", "0.0.0.0", "224.0.0.1", "192.88.99.1",  # pii-scan: allow (must be refused)
           "2606:4700:4700::1111", "::1", "nonsense"]  # pii-scan: allow (IPv6 is off)


@pytest.mark.parametrize("address", SPECIAL)
def test_a_name_that_leads_to_a_refused_address(world, address):
    async def test(it):
        it.names["api.example.org"] = [address]
        await it.refused(match="must not be reached")
        assert not it.connects
        it.names["api.example.org"] = [address, WEB, address]  # the good one is used, and only that
        assert (await it.fetch())[1] == b"hello" and it.connects == [(WEB, 80)]

    world(test)


@pytest.mark.parametrize("address", SPECIAL)
def test_the_lookup_refuses_alone(world, address):
    async def test(it):
        it.names["api.example.org"] = [address]
        it.gateway.socket = lambda info, line: socket.socket(*info[:3])
        await it.refused(match="must not be reached")
        assert not it.connects

    world(test)


@pytest.mark.parametrize("address", SPECIAL[:-3])
def test_the_socket_refuses_alone(world, address):
    async def test(it):
        it.names["api.example.org"] = [address]
        it.gateway.passing = lambda addresses, port: addresses
        await it.refused(match="must not be reached")
        line = it.line()
        line._check = lambda url, content: (urls.split(url), True)  # and one written as numbers, which nobody looks up
        asked = len(it.asked)
        await it.refused(f"http://{address}/", line=line, match="must not be reached")
        assert not it.connects and len(it.asked) == asked
        it.names["api.example.org"] = [WEB]  # control
        assert (await it.fetch())[1] == b"hello"

    world(test)


def test_the_text_refuses_alone(world):
    async def test(it):
        it.gateway.permitted = lambda address, port: True
        for url in (f"http://{PRIVATE}/", "http://nas.local/", "http://radio.example.com:25/"):
            with pytest.raises(GatewayError):
                await it.lines[0].content(url, {})
        assert not it.connects and not it.asked
        (await it.lines[0].content(f"http://{WEB}/", {})).close()  # control

    world(test)


def test_ipv6_written_as_numbers_is_refused(world):
    async def test(it):
        with pytest.raises(GatewayError) as caught:
            await it.lines[0].content("http://[2606:4700:4700::1111]/", {})  # pii-scan: allow (a public resolver)
        assert "must not be reached" in caught.value.reason and not it.connects

    world(test)


def test_an_answer_that_changes_afterwards(world):
    async def test(it):
        answers = iter([[WEB], [PRIVATE]])
        it.names["api.example.org"] = lambda: next(answers)
        assert (await it.fetch())[1] == b"hello" and len(it.asked) == 1  # not asked again before the connection
        assert (await it.fetch())[1] == b"hello" and len(it.asked) == 1  # the connection stays where it is
        await it.lines[0].close()
        it.lines[0].client = None
        await it.refused(match="must not be reached")
        assert it.connects == [(WEB, 80)]

    world(test)


def test_the_connector_can_t_tell_why(world):
    async def test(it):
        said = set()
        for found in ([PRIVATE], [HOME], [], OSError("no such name"), [WEB2]):
            it.names["api.example.org"] = found
            it.dead = {WEB2}
            said.add(str(await it.refused()))
        assert said == {UNREACHABLE}

    world(test)


def test_a_name_with_many_addresses_isn_t_a_weapon(world):
    async def test(it):
        many = [f"11.0.1.{n}" for n in range(30)]  # pii-scan: allow (made up)
        it.names["api.example.org"], it.dead = many, set(many)
        await it.refused()
        assert len(it.connects) == 6 and {a for a, _ in it.connects} == set(many[:3])

    world(test)


def test_a_name_server_that_never_answers_stops_only_who_asked(world, monkeypatch):
    monkeypatch.setattr(gateway, "LOOKUP", 0.3)

    async def test(it):
        go = threading.Event()
        it.names["api.example.org"] = lambda: go.wait(20) and [WEB]
        stuck, healthy = it.lines[0], it.line()
        tries = [asyncio.create_task(it.refused(line=stuck, match="no answer about")) for _ in range(6)]
        for _ in range(5):
            assert (await it.fetch("http://two.example.org/", line=healthy))[1] == b"hello"
            await asyncio.sleep(0.1)
        await asyncio.gather(*tries)
        assert sum(t.name == "lookup" for t in threading.enumerate()) == gateway.LOOKUPS  # never more, for one instance
        assert it.asked.count("api.example.org") == gateway.LOOKUPS
        await it.refused("http://two.example.org/", line=stuck, match="no answer about")  # its places are still taken
        go.set()
        await until(lambda: not any(t.name == "lookup" for t in threading.enumerate()))
        assert (await it.fetch("http://two.example.org/", line=stuck))[1] == b"hello"

    world(test)


# Redirects


@pytest.mark.parametrize("place", [
    f"http://{PRIVATE}/", "http://nas.local/", "//two.example.org:22/", "http://radio.example.com/",
    "file:///etc/passwd",
    "https://user@api.example.org/",  # pii-scan: allow (not an email address)
    "http://[::1]/", "http://two.example.org\\@x.org/", "http://2130706433/",
    "gopher://api.example.org/", "http://two.example.org:99999/",
])
def test_refused_redirects(world, place):
    async def test(it):
        it.pages["/r"] = to(place)
        await it.refused(API + "/r")
        assert it.connects == [(WEB, 80)]

    world(test)


def test_a_redirect_is_looked_up_and_checked_like_a_new_request(world):
    async def test(it):
        it.pages["/r"] = to("http://two.example.org/")
        said, body = await it.fetch(API + "/r")
        assert body == b"hello" and said["url"] == "http://two.example.org/"
        it.lines.append(line := it.line())
        it.names["two.example.org"] = [PRIVATE]
        await it.refused(API + "/r", line=line, match="must not be reached")
        assert {a for a, _ in it.connects} == {WEB, WEB2}

    world(test)


def test_headers_stay_with_their_origin(world):
    async def test(it):
        it.pages |= {"/a": to("/b"), "/b": to("http://two.example.org/c"), "/c": to(API + "/")}
        await it.fetch(API + "/a", headers={"Authorization": "k", "X-Key": "k"})
        seen = {path: "authorization" in h or "x-key" in h for _, _, path, h, _ in it.requests}
        assert seen == {"/a": True, "/b": True, "/c": False, "/": False}  # and they don't come back

    world(test)


@pytest.mark.parametrize("status, place, outcome", [
    (301, "/", "GET"), (302, "/", "GET"), (303, "/", "GET"), (307, "/", "POST"), (308, "/", "POST"),
    (302, "http://two.example.org/", "GET"), (303, "http://two.example.org/", "GET"),
    (307, "http://two.example.org/", None), (308, "http://two.example.org/", None),
])
def test_the_body_after_a_redirect(world, status, place, outcome):
    async def test(it):
        it.pages["/r"] = to(place, f"{status} X")
        ask = {"method": "POST", "body": b"secret", "headers": {"Content-Type": "text/plain"}}
        if not outcome:
            await it.refused(API + "/r", **ask, match="body to another place")
            assert len(it.requests) == 1
            return
        await it.fetch(API + "/r", **ask)
        _, method, _, headers, body = it.requests[1]
        assert method == outcome and body == (b"secret" if outcome == "POST" else b"")
        assert ("content-type" in headers) == (outcome == "POST")

    world(test)


def test_redirects_have_an_end(world):
    async def test(it):
        it.pages["/r"] = to("/r")
        await it.refused(API + "/r", match="more than 5")
        assert len(it.requests) == 6

    world(test)


def test_from_https_to_http(world):
    """TLS itself is tested in tests/egress; here the first answer is made up."""
    async def test(it):
        async def send(method, at, *_):
            if at.scheme == "https":
                return type("R", (), {"status": 302, "headers": {"Location": f"http://{at.host}/"},
                                      "close": lambda self: None})()
            return await real(method, at, *_)

        line, closed = it.lines[0], it.line(ONLY_HTTPS)
        for one in (line, closed):
            real, one._send = one._send, send
        await it.refused("https://api.example.org/", match="from https to http")
        with pytest.raises(GatewayError):
            await closed.content("https://api.example.org/", {})
        assert not it.connects
        found = await line.content("https://radio.example.com/", {})  # open_hosts names http
        found.close()
        assert it.connects == [(WEB, 80)]

    world(test)


# Limits


def test_an_answer_is_cut_at_its_limit(world):
    async def test(it):
        size = gateway.MAX_FETCHED
        it.pages["/fits"], it.pages["/over"] = answer(b"x" * size), answer(b"x" * (size * 2))
        assert len((await it.fetch(API + "/fits"))[1]) == size
        before = it.served
        await it.refused(API + "/over", match="over 2 MiB", text="the answer is over 2 MiB")
        await it.fetch()
        assert it.served == before + 1  # the connection with the rest in it isn't used again
        it.pages["/over"] = answer(b"x" * (size + 1))
        await it.refused(API + "/over", text="the answer is over 2 MiB")

    world(test)


def test_a_packed_answer_that_grows(world):
    async def test(it):
        it.pages["/small"] = answer(gzip.compress(b"tiny"), "Content-Encoding: gzip")
        assert (await it.fetch(API + "/small"))[1] == b"tiny"
        it.pages["/bomb"] = answer(gzip.compress(b"\0" * 200_000_000), "Content-Encoding: gzip")
        tracemalloc.start()
        try:
            await it.refused(API + "/bomb", match="over 2 MiB", text=None)
            assert tracemalloc.get_traced_memory()[1] < 8_000_000
        finally:
            tracemalloc.stop()

    world(test)


@pytest.mark.parametrize("headers", [["X: " + "x" * 9000], [f"X-{n}: x" for n in range(200)],
                                     [f"X-{n}: {'x' * 7000}" for n in range(6)]])
def test_answer_headers_have_limits(world, headers):
    async def test(it):
        it.pages["/h"] = answer(b"", *headers)
        await it.refused(API + "/h")
        it.pages["/h"] = answer(b"", *(f"X-{n}: {'x' * 300}" for n in range(60)))  # control
        assert (await it.fetch(API + "/h"))[0]["status"] == 200

    world(test)


def test_slow_and_broken_answers(world, monkeypatch):
    monkeypatch.setattr(gateway, "FETCH_TIME", 0.5)

    async def silent(_writer):
        await asyncio.sleep(3)

    async def drip(writer):
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        for _ in range(30):
            writer.write(b"x")
            await asyncio.sleep(0.1)

    async def cut(writer):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\nhalf")

    async def odd_one(writer):
        writer.write(b"nonsense\r\n\r\n")

    async def test(it):
        it.pages |= {"/silent": silent, "/drip": drip, "/cut": cut, "/odd": odd_one}
        await it.refused(API + "/silent", match="within 0.5 seconds")
        await it.refused(API + "/drip", match="within", text="no whole answer within 0.5 seconds")
        await it.refused(API + "/cut", text="the answer broke off")
        await it.refused(API + "/odd")

    world(test)


def test_instances_never_share_a_connection(world):
    async def test(it):
        one, two = it.lines[0], it.line()
        for line in (one, two, one, two):
            await it.fetch(line=line)
        assert [number for number, *_ in it.requests] == [1, 2, 1, 2]

    world(test)


def test_connections_to_one_address_have_a_total(world, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_CONNECTIONS", 3)

    async def test(it):
        open_ones = [await it.line().content("http://radio.example.com/live", {}) for _ in range(3)]
        await it.refused(match="3 connections to")
        assert (await it.fetch("http://two.example.org/"))[1] == b"hello"  # another address
        open_ones[0].close()
        await asyncio.sleep(0.05)
        assert (await it.fetch())[1] == b"hello"
        for one in open_ones:
            one.close()

    async def with_live(it):
        it.pages["/live"] = live
        await test(it)

    world(with_live)


async def live(writer):
    writer.write(b"HTTP/1.1 200 OK\r\n\r\nx")
    await writer.drain()
    await asyncio.sleep(20)


@pytest.mark.parametrize("share, fine", [(gateway.SHARE, True), (gateway.MAX_CONNECTIONS, False)])
def test_one_instance_can_t_take_every_connection(world, monkeypatch, share, fine):
    """The second case is the control: without a share of its own, one does."""
    monkeypatch.setattr(gateway, "SHARE", share)

    async def test(it):
        it.pages["/live"] = live
        greedy, opened = it.line(), []
        with pytest.raises(GatewayError) as caught:
            for _ in range(gateway.MAX_CONNECTIONS + 1):
                opened.append(await greedy.content("http://radio.example.com/live", {}))
        assert "connections to" in caught.value.reason and len(opened) == share > 8  # a connector's questions at once
        if fine:
            assert (await it.fetch())[1] == b"hello"  # another instance, and the same address
        else:
            await it.refused(match="connections to")
        for one in opened:
            one.close()

    world(test)


def test_one_instance_can_t_take_every_picture_s_place(world):
    async def test(it):
        it.pages |= {"/live": live, "/p": answer(b"picture")}
        greedy = it.line()
        waiting = [asyncio.create_task(greedy.picture("http://radio.example.com/live", {})) for _ in range(6)]
        await asyncio.sleep(0.2)
        async with asyncio.timeout(3):
            assert await it.lines[0].picture("http://two.example.org/p", {}) == b"picture"
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        assert it.gateway.pictures._value == gateway.MAX_PICTURES

    world(test)


def test_places_and_connections_are_given_back(world, monkeypatch):
    for name in ("FETCH_TIME", "FIRST_BYTE", "PICTURE_TIME"):
        monkeypatch.setattr(gateway, name, 0.3)

    async def silent(_writer):
        await asyncio.sleep(3)

    async def test(it):
        it.pages |= {"/silent": silent, "/live": live}
        line = it.lines[0]
        tries = [it.fetch(API + "/silent"), it.fetch(API + "/live"), line.content(API + "/silent", {}),
                 line.picture(API + "/silent", {}), line.picture(API + "/live", {})]
        assert all(isinstance(e, GatewayError) for e in await asyncio.gather(*tries, return_exceptions=True))
        given_up = asyncio.create_task(it.fetch(API + "/silent"))
        await asyncio.sleep(0.1)
        given_up.cancel()
        await asyncio.gather(given_up, return_exceptions=True)
        assert it.gateway.fetches._value == gateway.MAX_FETCHES and it.gateway.pictures._value == gateway.MAX_PICTURES
        await until(lambda: all(entry[-1].fileno() < 0 for entry in it.gateway.sockets), 2)
        assert len(it.connects) == 6

    world(test)


def test_an_address_never_reaches_the_log(world):
    """It may hold a token that the connector got when it signed in, which IceTune can't know."""
    async def nonsense(writer):
        writer.write(b"nonsense\r\n\r\n")

    async def test(it):
        it.pages |= {"/t0ken?k=s3ssion": nonsense, "/to": to("http://api.example.org/t0ken?k=s3ssion")}
        url = API + "/t0ken?k=s3ssion"
        for ask in (it.fetch(url), it.fetch(API + "/to"), it.lines[0].content(url, {}), it.lines[0].picture(url, {})):
            with pytest.raises(GatewayError) as caught:
                await ask
            said = f"{caught.value.reason} {caught.value}"
            assert "t0ken" not in said and "s3ssion" not in said and "api.example.org" in said

    world(test)


@pytest.mark.parametrize("place", ["http://[", "http://[::1", "http://a]b/", "//[x]/", "http://two.example.org:x/"])
def test_a_redirect_to_nonsense(world, place):
    async def test(it):
        it.pages["/r"] = to(place)
        for ask in (it.fetch(API + "/r"), it.lines[0].content(API + "/r", {}), it.lines[0].picture(API + "/r", {})):
            with pytest.raises(GatewayError):
                await ask

    world(test)


def test_the_surroundings_change_nothing(world, monkeypatch, tmp_path):
    (tmp_path / "netrc").write_text("default login me password hunter2x\n")
    monkeypatch.setenv("NETRC", str(tmp_path / "netrc"))
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, f"http://{WEB2}:3128")

    async def test(it):
        it.pages["/"] = answer(b"", "Set-Cookie: a=b")
        await it.fetch()
        await it.fetch()
        assert it.connects == [(WEB, 80)]
        for *_, headers, _ in it.requests:
            assert not {"authorization", "proxy-authorization", "cookie"} & headers.keys()

    world(test)


# What is behind a returned address


def test_content(world):
    async def test(it):
        line = it.lines[0]
        it.pages["/a"] = answer(b"audio" * 100_000, "Content-Type: audio/mpeg", status="206 Partial Content")
        with contextlib.closing(await line.content("http://radio.example.com/a", {"X-Key": "k"}, "bytes=0-")) as found:
            assert found.status == 206 and found.headers["content-type"] == "audio/mpeg"
            assert b"".join([p async for p in found.pieces()]) == b"audio" * 100_000
        headers = it.requests[0][3]
        assert "x-key" not in headers and headers["range"] == "bytes=0-" and headers["accept-encoding"] == "identity"
        with contextlib.closing(await line.content(API + "/", {"X-Key": "k"})):
            assert it.requests[1][3]["x-key"] == "k"  # its own host
        it.pages["/packed"] = answer(gzip.compress(b"x"), "Content-Encoding: gzip")
        with pytest.raises(GatewayError, match="can't be read"):
            await line.content("http://radio.example.com/packed", {})
        with pytest.raises(GatewayError, match="secrets"):
            await it.line(secrets=["s3cret-token"]).content("http://radio.example.com/s3cret-token", {})

    world(test)


def test_a_source_that_goes_silent_or_drips(world, monkeypatch):
    for name, value in {"SILENCE": 0.5, "WINDOW": 0.4, "SLOWEST": 1000}.items():
        monkeypatch.setattr(gateway, name, value)

    def sending(size, pause, times=100):
        async def page(writer):
            writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
            for _ in range(times):
                writer.write(b"x" * size)
                await writer.drain()
                await asyncio.sleep(pause)
            await asyncio.sleep(5)
        return page

    async def heard(it, path, seconds=0.0):
        size = 0
        with contextlib.closing(await it.lines[0].content(f"http://radio.example.com{path}", {})) as found:
            async for piece in found.pieces():
                size += len(piece)
                await asyncio.sleep(seconds)
                if size >= 5000:
                    return size

    async def test(it):
        it.pages |= {"/silent": sending(10, 0, 1), "/drips": sending(1, 0.05), "/good": sending(500, 0.05)}
        with pytest.raises(GatewayError, match="silent"):
            await heard(it, "/silent")
        with pytest.raises(GatewayError, match="too slow"):
            await heard(it, "/drips")
        assert await heard(it, "/good") >= 5000
        assert await heard(it, "/good", 0.6) >= 5000  # a slow listener isn't the source's fault

    world(test)


def test_pictures(world, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_PICTURE", 1000)
    monkeypatch.setattr(gateway, "PICTURE_TIME", 0.5)

    async def drip(writer):
        writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
        for _ in range(30):
            writer.write(b"x")
            await asyncio.sleep(0.1)

    async def test(it):
        it.pages |= {"/p": answer(b"x" * 1000), "/big": answer(b"x" * 1001), "/none": answer(status="404 X"),
                     "/drip": drip}
        line = it.lines[0]
        assert await line.picture("http://radio.example.com/p", {}) == b"x" * 1000
        for path in ("/big", "/none", "/drip"):
            with pytest.raises(GatewayError):
                await line.picture(f"http://radio.example.com{path}", {})

    world(test)


# The home's own networks

ROUTES = """Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT
eth0 00000000 0100120A 0003 0 0 0 00000000 0 0 0
eth0 0000120A 00000000 0001 0 0 0 0000FFFF 0 0 0
eth0 0000000B 0100120A 0003 0 0 0 00FFFFFF 0 0 0
"""


def test_icetune_s_own_interfaces(tmp_path):
    (tmp_path / "route").write_text(ROUTES)
    found = gateway.interfaces(tmp_path / "route")
    assert found == [ipaddress.ip_network("10.18.0.0/16")]  # pii-scan: allow (made up)
    assert all(network.prefixlen for network in gateway.interfaces())  # this machine's own can be read


def test_the_setting(world):
    def own(text):
        return Own.of({"ICETUNE_OWN_NETWORKS": text}, connected=list)

    assert own("").warning() == gateway.UNSET and "DynDNS" in gateway.UNSET and own("").cut_off() is None
    assert own(f"{HOME}, {NEAR} 2001:db8::/56 home.example.org").warning() is None  # pii-scan: allow (documentation)
    for bad in ("x", "https://home.example.org", "0.0.0.0/0", "11.0.0.300",  # pii-scan: allow (wrong)
                "::/0"):
        assert "wrong setting" in own(bad).warning() == own(bad).cut_off()

    async def test(it):
        await it.refused(match="wrong setting", text=gateway.CUT_OFF)
        assert not it.connects and not it.asked

    world(test, own("x"))


@pytest.mark.parametrize("setting, answer, known", [
    (HOME, None, True), (f"192.168.1.0/24 {HOME}", None, True),  # pii-scan: allow (any home's)
    ("192.168.1.0/24", None, False), ("2001:db8::/56", None, False),  # pii-scan: allow (any home's; documentation)
    ("home.example.org", HOME, True), ("home.example.org", "192.168.1.5", False),  # pii-scan: allow (any home's)
    (f"home.example.org {HOME}", "192.168.1.5", True),  # pii-scan: allow (any home's)
])
def test_only_a_public_address_ends_the_warning(setting, answer, known):
    async def test():
        own = Own.of({"ICETUNE_OWN_NETWORKS": setting}, ask=lambda name: [answer], connected=list)
        if own.names:
            assert known == bool(own.networks) or "hasn't looked up" in own.warning()
        await own.refresh()
        warning = own.warning()
        assert (warning is None) == known, warning
        if not known:
            assert "no public IPv4 address" in warning and "router" in warning

    asyncio.run(test())


@pytest.mark.parametrize("setting", [
    "172.16.0.0/8", "10.0.0.0/7", "192.168.1.0/8", "192.168.0.0/15",  # pii-scan: allow (typing mistakes)
    "100.64.0.0/9"])  # pii-scan: allow (typing mistake)
def test_a_range_that_is_too_wide(setting):
    own = Own.of({"ICETUNE_OWN_NETWORKS": f"{HOME} {setting}"}, connected=list)
    assert setting in own.cut_off() and "private" in own.cut_off()


def test_control_ranges_that_fit():
    for setting in ("172.16.0.0/12", "10.0.0.0/8", "192.168.0.0/16", "172.20.0.0/16",  # pii-scan: allow (any home's)
                    f"{HOME}/29"):
        assert not Own.of({"ICETUNE_OWN_NETWORKS": setting}, connected=list).cut_off()


def test_the_home_s_name_is_looked_up_without_a_request(monkeypatch, caplog):
    monkeypatch.setattr(gateway, "OWN_RETRY", 0.01)
    monkeypatch.setattr(gateway, "OWN_EVERY", 0.01)
    answers, asked = [OSError("down")] * 3 + [[HOME]], []

    def ask(name):
        answer = answers[min(len(asked), len(answers) - 1)]
        asked.append(name)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def test():
        setting = "home.example.org 10.0.0.0/8"  # pii-scan: allow (any home's)
        own = Own.of({"ICETUNE_OWN_NETWORKS": setting}, ask=ask, connected=list)
        assert own.home() == []
        keeping = asyncio.create_task(own.keep())
        async with asyncio.timeout(5):
            while len(asked) < 6:
                await asyncio.sleep(0.01)
        keeping.cancel()
        shown, = own.home()  # a private one says nothing about the home's public address
        assert (shown["address"], shown["name"]) == (HOME, "home.example.org") and time.time() - shown["at"] < 5
        assert own.warning() is None

    asyncio.run(test())
    assert caplog.text.count("home.example.org: down") == 1  # not with every try


def test_what_the_home_s_address_is_taken_for():
    def home(setting):
        return Own.of({"ICETUNE_OWN_NETWORKS": setting}, connected=list).home()

    assert home(f"{HOME} {NEAR} 192.168.1.0/24 2001:db8::/56") == [  # pii-scan: allow (any home's; documentation)
        {"address": HOME, "name": None, "at": None}, {"address": NEAR, "name": None, "at": None}]
    assert home("x") == home("") == []


def test_the_home_s_name(world, caplog):
    answers = {"home.example.org": OSError("down")}

    def ask(name):
        if isinstance(answers[name], Exception):
            raise answers[name]
        return answers[name]

    async def test(it):
        own = it.gateway.own
        await it.refused(match="has no address yet", text=gateway.CUT_OFF)
        assert "has no address right now" in own.warning() and not it.connects
        answers["home.example.org"] = [WEB]
        await it.refused(match="has no address yet", text=gateway.CUT_OFF)  # asked again only after a while
        own.next = 0
        await it.refused(match="must not be reached")
        assert own.warning() is None
        answers["home.example.org"], own.next = [HOME], 0  # it moved: the old one still counts for a while
        await it.refused(match="must not be reached")
        answers["home.example.org"], own.next = OSError("down"), 0
        await it.refused(match="must not be reached")  # the last answer stays
        it.names["api.example.org"] = [WEB2]
        assert (await it.fetch())[1] == b"hello"
        it.names["two.example.org"] = [HOME]
        await it.refused("http://two.example.org/", match="must not be reached")

    world(test, Own.of({"ICETUNE_OWN_NETWORKS": "home.example.org"}, ask=ask, connected=list))
    assert "home.example.org: down" in caplog.text


# From a connector, and nowhere else


def test_a_connector_s_question(run, caplog):  # noqa: F811
    caplog.set_level("INFO")
    size = 1_500_000

    async def test(sup, _):
        it = await odd(sup)
        seen = []

        async def send(method, at, headers, body, _unpack):
            seen.append((method, at.host, headers, body))
            if at.path == "/none":
                raise GatewayError(f"{PRIVATE} must not be reached; s3cret-token")

            if at.path == "/fault":
                raise ZeroDivisionError("s3cret-token")

            class Body:
                async def iter_chunked(self, _):
                    for _ in range(6):
                        yield b"x" * (size // 6)

            return type("R", (), {"status": 200, "headers": {"X-A": "b"}, "content": Body(), "close": lambda _: None})()

        it.line._send = send
        assert (await it.search("fetch", [], 5)).items[0].title == f"200 b {size}"
        assert seen == [("POST", "api.example.org", {"X-Key": "s3cret-token"}, b"body")]
        assert (await it.search("many fetches", [], 5)).items[0].title == str(20 * size)  # more wait for their turn
        with pytest.raises(CallError, match="not on one of the manifest's hosts"):
            await it.search("fetch refused", [], 5)
        with pytest.raises(CallError) as caught:
            await it.search("fetch nothing there", [], 5)
        assert str(caught.value) == UNREACHABLE and it.starts == 1
        with pytest.raises(CallError, match=UNREACHABLE):
            await it.search("fetch a fault", [], 5)

    run(test)
    assert f"a request failed: {PRIVATE} must not be reached; [secret]" in caplog.text
    assert "a fault in IceTune: ZeroDivisionError in send, line" in caplog.text


def test_a_connector_that_ends_in_the_middle_of_a_request(run):  # noqa: F811
    async def test(sup, _):
        it, ended = await odd(sup), []

        async def send(*_):
            try:
                await asyncio.sleep(3600)
            finally:
                ended.append(True)

        it.line._send = send
        with pytest.raises(CallError):
            await it.search("fetch and break the protocol", [], 5)
        await until(lambda: ended)
        assert sup.gateway.fetches._value == gateway.MAX_FETCHES

    run(test)


def test_only_the_gateway_opens_connections():
    """What a library does is seen by the audit hooks: tests/conftest.py and tests/egress."""
    source = Path(__file__).parents[1] / "src/icetune"
    opens = re.compile(r"ClientSession|create_connection|open_connection\(|\.connect(_ex)?\(|urlopen|http\.client|"
                       r"getaddrinfo|create_datagram_endpoint|sendto\(|import (requests|httpx|urllib3)")
    found = {str(path.relative_to(source)) for path in source.rglob("*.py") for line in path.read_text().splitlines()
             if opens.search(line) and "sock=" not in line}
    # Besides the gateway: the runner's control socket, a look whether the panel runs here, and a database.
    assert found == {"runtime/gateway.py", "runner/client.py", "__main__.py", "runtime/supervisor.py", "api/store.py"}
