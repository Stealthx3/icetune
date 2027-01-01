# SPDX-License-Identifier: GPL-3.0-or-later
"""The client API over HTTP, every answer checked against the contract. Connectors run behind the stand-in for the
launcher, as in test_runtime.py."""
import asyncio
import dataclasses
import json
import os
import re
import signal
import sqlite3
import time

import contract
import pytest
from aiohttp import ClientError, ClientSession
from aiohttp.test_utils import TestClient, TestServer
from test_runtime import FakeLauncher, until

from icetune import __main__ as command
from icetune import api, sdk
from icetune import manifest as manifests
from icetune.api import catalogue, problems, server, store, streams
from icetune.api.store import Config, DataError, Register
from icetune.connectors.fixture import library
from icetune.runner import wire
from icetune.runtime import supervisor
from icetune.runtime.supervisor import Supervisor, built_in
from icetune.sdk import serve

SHELF = manifests.check({
    "manifest": 0, "id": "shelf", "name": "Shelf", "version": "1.0.0", "kind": "code", "entry": "lab:Shelf",
    "api": "0.1", "capabilities": ["search", "browse", "resolve", "live"], "content": ["track", "station", "folder"],
    "license": "MIT", "hosts": [{"host": "api.example.org", "purpose": "P"}],
})
PNG = b"\x89PNG\r\n\x1a\n" + bytes(100)
SHELVES = {}
UUID = "00000000-0000-4000-8000-000000000000"


class Shelf(sdk.Connector):
    """Holds what the test puts on it: items, and for each operation an error to raise or seconds to take."""

    async def start(self):
        self.it = SHELVES[self.context.instance]

    async def act(self, op):
        self.it.asked.append(op)
        what = self.it.acts.get(op)
        if isinstance(what, Exception):
            raise what
        await asyncio.sleep(what or 0)

    async def item(self, key):
        await self.act("item")
        try:
            return self.it.items[key]
        except KeyError:
            raise sdk.NotFound(key) from None

    async def metadata(self, key):
        await self.act("metadata")
        return self.it.metadata or sdk.Metadata(title=self.it.items[key].title, artists=[sdk.Artist("A")], year=2026)

    async def search(self, query, kinds, limit, cursor):
        await self.act("search")
        return sdk.page(list(self.it.items.values()), limit, cursor)

    async def browse(self, parent, limit, cursor):
        await self.act("browse")
        self.context.note(self.it.note)
        return sdk.page(list(self.it.items.values()), limit, cursor)

    async def resolve(self, key):
        await self.act("resolve")
        return self.it.streams[key]

    async def listen(self, key):
        await self.act("listen")
        while True:
            yield b"x" * 1000
            await asyncio.sleep(0.01)


class OnShelf:
    def __init__(self, *titles):
        self.items = {t: sdk.Item(t, "track", t, playable=True) for t in titles}
        self.acts, self.asked, self.streams, self.metadata, self.note = {}, [], {}, None, None


class Launcher(FakeLauncher):
    def connector(self, msg, sock):
        if not msg["entry"].endswith(":Shelf"):
            return super().connector(msg, sock)
        try:
            start = wire.recv_message(sock)
        except EOFError:
            return None
        serve.run(Shelf, sock, start)
        self.end(msg["instance"], sock, "exited")


class Http(TestServer):
    async def _make_runner(self, **kwargs):
        return server.Runner(self.app, **kwargs)


class Lab:
    """IceTune's server with one client, and what a test needs around it."""

    def __init__(self, sup, launcher, config, register, folder):
        self.sup, self.launcher, self.config, self.register, self.folder = sup, launcher, config, register, folder
        self.api = server.Api(config, register, sup)
        self.client, self.token = config.add_client("Test", ["catalogue", "stream"])

    async def __aenter__(self):
        self.http = TestClient(Http(self.api.app()))
        await self.http.start_server()
        return self

    async def __aexit__(self, *_):
        await self.http.close()

    async def ask(self, path, method="GET", token=None, headers=None, checked=True, **kwargs):
        """Status, headers and body (parsed when it is JSON)."""
        token = self.token if token is None else token
        headers = ({"Authorization": f"Bearer {token}"} if token else {}) | (headers or {})
        async with self.http.request(method, path, headers=headers, **kwargs) as response:
            data = await response.read()
            is_json = "json" in response.headers.get("Content-Type", "") and data
            body = json.loads(data) if is_json else None
            if checked:
                contract.check(method, path.split("?")[0], response.status, response.headers, body)
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            return response.status, response.headers, body if is_json else data

    async def good(self, path, method="GET", **kwargs):
        status, _, body = await self.ask(path, method, **kwargs)
        assert status == 200, body
        return body

    async def problem(self, path, method="GET", **kwargs):
        """The name of the problem, whose status must be the contract's."""
        status, headers, body = await self.ask(path, method, **kwargs)
        name = body["type"].removeprefix("urn:icetune:problem:")
        assert headers["Content-Type"].startswith("application/problem+json")
        assert status == body["status"] == problems.TYPES[name][0]
        return name

    async def shelf(self, name, *titles):
        SHELVES[name] = OnShelf(*titles)
        instance = self.sup.add(name, SHELF)
        await until(lambda: instance.status == "ok")
        return SHELVES[name]

    async def fixture(self):
        instance = self.sup.add("fixture", built_in()["fixture"], {"path": "fixtures"})
        await until(lambda: instance.status == "ok")
        return instance

    async def first(self):
        """The id of the first item a search finds."""
        return (await self.good("/api/v1/search?q=x"))["items"][0]["id"]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """lab(test): calls test(lab) on an event loop."""
    monkeypatch.setattr(supervisor, "delay", lambda attempt: 0.05 * attempt)
    monkeypatch.setattr(supervisor, "STOP_TIMEOUT", 0.5)
    path = str(tmp_path / "control.sock")
    launcher = Launcher(path, memory_mb=2048)
    library.write(tmp_path / "extensions/fixture/fixtures")
    (tmp_path / "extensions/shelf").mkdir()

    def runner(test):
        async def main():
            config, register = Config(tmp_path), Register(tmp_path)
            async with asyncio.timeout(30), Supervisor(tmp_path / "extensions", path) as sup:
                await until(lambda: sup.launcher)
                async with Lab(sup, launcher, config, register, tmp_path) as it:
                    await test(it)
            config.close()
            register.close()

        asyncio.run(main())

    yield runner
    launcher.server.close()


def test_the_server_serves_what_the_contract_says():
    assert api.VERSION == contract.SPEC["info"]["version"]
    declared = contract.SPEC["components"]["schemas"]["Problem"]["properties"]["type"]["x-extensible-enum"]
    assert {f"urn:icetune:problem:{name}" for name in problems.TYPES} <= set(declared)
    features = contract.SPEC["components"]["schemas"]["Version"]["properties"]["features"]["items"]
    assert set(server.FEATURES) <= set(features["x-extensible-enum"])
    q = next(p for p in contract.SPEC["paths"]["/api/v1/search"]["get"]["parameters"] if p.get("name") == "q")
    assert re.search(q["schema"]["pattern"], "a b") and not re.search(q["schema"]["pattern"], " \t\u00a0")
    assert server.FORMATS == set(contract.SPEC["components"]["schemas"]["OutputFormat"]["enum"])
    assert catalogue.KINDS == set(contract.SPEC["components"]["schemas"]["ItemKind"]["x-extensible-enum"])


def test_every_declared_operation_has_an_address_and_the_right_scope(lab):
    async def test(it):
        _, nothing = it.config.add_client("Nothing", [])
        for template, item in contract.SPEC["paths"].items():
            path = re.sub(r"\{\w+\}", "a" * 32, template)
            for method in set(item) & {"get", "post", "delete"}:
                security = item[method].get("security", contract.SPEC["security"])
                if {} in security:
                    continue
                assert await it.problem(path, method.upper(), token="") == "token-invalid"
                if security[0]["clientToken"]:
                    assert await it.problem(path, method.upper(), token=nothing) == "scope-missing"
                else:
                    await it.good(path, method.upper(), token=nothing)
        _, everything = it.config.add_client("Everything", ["catalogue", "stream", "download", "record", "import"])
        for method, path, _ in server.NOT_BUILT:
            path = "/api/v1" + re.sub(r"\{\w+\}", "a", path)
            assert await it.problem(path, method, token=everything) == "not-implemented"

    lab(test)


# Clients and service


def test_tokens(lab):
    async def test(it):
        assert re.fullmatch(r"itk_[A-Za-z0-9_-]{43}", it.token)
        stored = (it.folder / "config.db").read_bytes() + (it.folder / "config.db-wal").read_bytes()
        assert it.client.id.encode() in stored and it.token[4:].encode() not in stored
        assert await it.good("/api/v1/me") == {
            "id": it.client.id, "name": "Test", "scopes": ["catalogue", "stream"], "users": "single"}
        for wrong in (it.token[:-1], it.token + "a", "itk_" + "a" * 43, "x"):
            assert await it.problem("/api/v1/me", token=wrong) == "token-invalid"
        assert await it.problem(f"/api/v1/me?token={it.token}", token="") == "token-invalid"
        status, headers, _ = await it.ask("/api/v1/me", token="")
        assert status == 401 and headers["WWW-Authenticate"] == "Bearer"
        assert await it.problem("/api/v1/connectors", headers={"X-IceTune-User": "b"}) == "user-not-allowed"
        other = Config(it.folder)  # as the command line does it, from another process
        assert other.remove_client(it.client.id)
        other.close()
        assert await it.problem("/api/v1/me") == "token-invalid"

    lab(test)


def test_health_and_version(lab, monkeypatch):
    async def test(it):
        shelf = await it.shelf("one")
        assert await it.good("/health", token="") == {"status": "ok"}
        assert await it.good("/health", token="itk_wrong") == {"status": "ok"}
        assert await it.good("/health") == {"status": "ok", "checks": {"runner": "ok", "instance:one": "ok"}}
        it.sup.instances["one"].status = "failed"
        assert shelf and (await it.good("/health", token="")) == {"status": "degraded"}
        version = await it.good("/version")
        assert re.fullmatch(r"\d+\.\d+\.\d+", version["version"]) and version["connector_api"] == "0.1"
        it.sup.launcher = None
        status, _, body = await it.ask("/health", token="")
        assert (status, body) == (503, {"status": "starting"})
        monkeypatch.setattr(server, "STARTING", 0)
        status, _, body = await it.ask("/health", token="")
        assert (status, body) == (503, {"status": "failed"})
        it.sup.launcher = it.launcher_client

    async def wrapped(it):
        it.launcher_client = it.sup.launcher
        await test(it)

    lab(wrapped)


def test_addresses_and_methods_that_do_not_exist(lab):
    async def test(it):
        status, headers, body = await it.ask("/api/v1/me", "POST", checked=False)
        assert (status, body["type"]) == (405, "urn:icetune:problem:method-not-allowed") and "GET" in headers["Allow"]
        for path in ("/", "/api/v2/me", "/api/v1/streams", "/api/v1/../../etc/passwd"):
            status, _, body = await it.ask(path, checked=False)
            assert (status, body["type"]) == (404, "urn:icetune:problem:not-found")
        assert (await it.ask("/api/v1/me", "HEAD"))[0] == 200

    lab(test)


def test_a_fault_in_icetune_is_logged_and_not_shown(lab, caplog, monkeypatch):
    async def test(it):
        def broken(*_):
            raise RuntimeError("private detail")

        monkeypatch.setattr(it.api.catalogue, "known", broken)
        status, _, body = await it.ask("/api/v1/items/abc")
        assert status == 500 and "private" not in json.dumps(body)
        assert body["instance"] in caplog.text and "private detail" in caplog.text

    lab(test)


# Lists


def test_the_fixture_library(lab):
    async def test(it):
        await it.fixture()
        connector, = (await it.good("/api/v1/connectors"))["connectors"]
        assert connector["instance"] == connector["connector"] == "fixture" and connector["status"] == "ok"
        top = (await it.good("/api/v1/browse"))["items"]
        assert [i["title"] for i in top] == ["Albums", "Artists", "Stations"]
        albums = (await it.good(f"/api/v1/browse?parent={top[0]['id']}"))["items"]
        tracks = (await it.good(f"/api/v1/browse?parent={albums[0]['id']}"))["items"]
        assert [t["title"] for t in tracks] == ["Concert Pitch", "Three Steps Up", "Three Steps Down"]
        assert tracks[1].items() >= {
            "artists": [{"name": "The Placeholders"}], "album": "Test Tones", "track_number": 2, "year": 2024,
            "album_artists": [{"name": "The Placeholders"}], "isrcs": ["ZZZ992401002"]}.items()
        assert albums[0]["year"] == 2024 and "album" not in albums[0] and "artists" not in top[0]
        found = await it.good("/api/v1/search?q=ÜBUNG&kind=track")
        assert {i["kind"] for i in found["items"]} == {"track"} and found["next"] is None and not found["partial"]
        assert await it.good(f"/api/v1/items/{tracks[0]['id']}") == tracks[0]
        about = await it.good(f"/api/v1/items/{tracks[0]['id']}/metadata")
        assert about["album"] == "Test Tones" and about["license"] == "CC0-1.0"

    lab(test)


async def pages(it, path):
    """All titles of a list, and the sizes of its pages."""
    titles, sizes, cursor = [], [], ""
    while cursor is not None:
        page = await it.good(path + (f"&cursor={cursor}" if cursor else ""))
        titles += [i["title"] for i in page["items"]]
        sizes.append(len(page["items"]))
        cursor = page["next"]
        assert len(sizes) < 50
    return titles, sizes


def test_lists_from_several_instances(lab):
    async def test(it):
        await it.shelf("one", *(f"a{n}" for n in range(7)))
        await it.shelf("two", *(f"b{n}" for n in range(3)))
        await it.shelf("empty")
        titles, sizes = await pages(it, "/api/v1/search?q=x&limit=4")
        assert titles == ["a0", "b0", "a1", "b1", "a2", "b2", "a3", "a4", "a5", "a6"] and max(sizes) == 4
        titles, sizes = await pages(it, "/api/v1/browse?limit=4")
        assert titles == [f"a{n}" for n in range(7)] + [f"b{n}" for n in range(3)] and max(sizes) <= 4
        assert (await pages(it, "/api/v1/browse?limit=2&instance=two"))[0] == ["b0", "b1", "b2"]
        assert (await pages(it, "/api/v1/search?q=x&limit=200&instance=two"))[0] == ["b0", "b1", "b2"]

    lab(test)


def test_a_failure_never_looks_like_an_empty_list(lab):
    async def test(it):
        for path in ("/api/v1/search?q=x", "/api/v1/browse"):
            assert (await it.good(path))["items"] == []  # no connector at all: nothing failed
        one, two = await it.shelf("one"), await it.shelf("two", "b")
        for path, op in (("/api/v1/search?q=x", "search"), ("/api/v1/browse?limit=5", "browse")):
            one.acts, two.acts = {op: sdk.ConnectorError("down")}, {}
            page = await it.good(path)
            assert [i["title"] for i in page["items"]] == ["b"] and page["partial"]
            assert [e["instance"] for e in page["errors"]] == ["one"]
            two.acts = {op: sdk.RateLimited("wait", 90)}
            assert await it.problem(path) == "source-failed"
            one.acts = {op: sdk.RateLimited("wait", 11.2)}
            status, headers, _ = await it.ask(path)
            assert (status, headers["Retry-After"]) == (429, "12")

    lab(test)


def test_half_a_character_from_a_connector_costs_only_itself(lab):
    async def test(it):
        one, _ = await it.shelf("one"), await it.shelf("two", "b")
        one.items = {"a": sdk.Item("a", "track", "a", art=sdk.File("a\ud800.png")), "c": sdk.Item("c", "track", "c")}
        for path in ("/api/v1/search?q=x", "/api/v1/browse"):
            page = await it.good(path)
            assert sorted(i["title"] for i in page["items"]) == ["a", "b", "c"] and not page["partial"]
            assert not any("art" in i for i in page["items"])
        one.acts = {"search": sdk.ConnectorError("half \ud800 a character")}
        page = await it.good("/api/v1/search?q=x")
        assert "\\ud800" not in json.dumps(page) and page["errors"][0]["instance"] == "one"

    lab(test)


def test_what_fails_for_one_instance_is_that_instance_s_failure(lab, monkeypatch, caplog):
    async def test(it):
        await it.shelf("one", "a")
        await it.shelf("two", "b")
        remember = it.register.remember

        def full(instance, *more):
            if instance == "one":
                raise sqlite3.OperationalError("database or disk is full")
            return remember(instance, *more)

        monkeypatch.setattr(it.register, "remember", full)
        for path in ("/api/v1/search?q=x", "/api/v1/browse"):
            page = await it.good(path)
            assert [i["title"] for i in page["items"]] == ["b"] and page["partial"]
            assert "disk" not in json.dumps(page) and "disk is full" in caplog.text

    lab(test)


def test_a_page_whose_entries_are_all_refused_is_reported(lab):
    async def test(it):
        one = await it.shelf("one")
        bad = {n: sdk.Item(n, "track", "") for n in ("x", "y")}
        one.items = bad
        for path in ("/api/v1/search?q=x", "/api/v1/browse"):
            page = await it.good(path)  # it answered, so this isn't a 502
            assert page["items"] == [] and page["partial"] and page["errors"][0]["instance"] == "one"
        one.items = {**bad, "z": sdk.Item("z", "track", "z")}
        assert not (await it.good("/api/v1/search?q=x"))["partial"]  # a few bad ones are normal
        page = await it.good("/api/v1/search?q=x&limit=2")
        assert page["items"] == [] and page["partial"]
        page = await it.good(f"/api/v1/search?q=x&limit=2&cursor={page['next']}")
        assert [i["title"] for i in page["items"]] == ["z"] and page["partial"]

    lab(test)


def test_a_list_stays_partial_to_its_end(lab):
    async def test(it):
        one = await it.shelf("one", *(f"a{n}" for n in range(6)))
        await it.shelf("two", *(f"b{n}" for n in range(6)))
        for path, op in (("/api/v1/search?q=x&limit=2", "search"), ("/api/v1/browse?limit=2", "browse")):
            one.acts = {}
            page = await it.good(path)
            assert not page["partial"] and "errors" not in page
            one.acts, seen = {op: sdk.ConnectorError("down")}, []
            while page["next"]:
                page = await it.good(f"{path}&cursor={page['next']}")
                seen.append(page["partial"])
                assert page["partial"] == bool(page.get("errors"))
            assert seen == sorted(seen) and seen[-1]

    lab(test)


def test_turns_go_on_from_page_to_page(lab):
    async def test(it):
        await it.shelf("one", *(f"a{n}" for n in range(4)))
        await it.shelf("two", *(f"b{n}" for n in range(4)))
        assert (await pages(it, "/api/v1/search?q=x&limit=3"))[0] == ["a0", "b0", "a1", "b1", "a2", "b2", "a3", "b3"]

    lab(test)


def test_instances_that_can_not_start_do_not_disappear(lab):
    async def test(it):
        two = await it.shelf("two", "b")
        known, = it.register.remember("lost", [("k", {
            "kind": "track", "title": "Old", "duration": None, "live": False, "playable": True, "browsable": False},
            None)], "no-such-connector")
        it.config.add_instance("lost", "no-such-connector", "Lost", {})
        it.config.add_instance("odd", "fixture", None, {"path": "../x"})
        command.start_instances(it.config, it.sup)
        for path in ("/api/v1/search?q=x", "/api/v1/browse"):
            page = await it.good(path)
            assert page["partial"] and {e["instance"] for e in page["errors"]} == {"lost", "odd"}
        assert (await it.good("/health"))["status"] == "degraded"
        shown = {c["instance"]: c for c in (await it.good("/api/v1/connectors"))["connectors"]}
        assert shown["lost"]["status"] == shown["odd"]["status"] == "failed"
        assert (shown["lost"]["name"], shown["lost"]["connector"]) == ("Lost", "no-such-connector")
        path = f"/api/v1/items/{known.id}"
        item = await it.good(path)
        assert item["title"] == "Old" and item["sources"] == []
        assert await it.problem(f"{path}/metadata") == "source-failed"
        assert await it.problem(f"{path}/resolve", "POST") == "source-failed"
        two.acts = {"search": sdk.ConnectorError("down")}
        assert await it.problem("/api/v1/search?q=x") == "source-failed"
        await it.sup.remove("two")
        assert await it.problem("/api/v1/browse") == "source-failed"
        await it.sup.remove("lost")
        assert await it.problem(f"{path}/metadata") == "no-source"

    lab(test)


def test_all_instances_are_asked_at_the_same_time(lab, monkeypatch):
    monkeypatch.setattr(catalogue, "EACH", 1)

    async def test(it):
        for name in ("one", "two", "three"):
            (await it.shelf(name)).acts = {"search": 5, "browse": 5}
        await it.shelf("four", "d")
        for path in ("/api/v1/search?q=x", "/api/v1/browse"):
            began = time.monotonic()
            page = await it.good(path)
            assert time.monotonic() - began < 2
            assert len(page["items"]) == 1 and len(page["errors"]) == 3

    lab(test)


def test_every_answer_begins_in_time(lab, monkeypatch):
    monkeypatch.setattr(server, "WHOLE", 0.3)

    async def test(it):
        shelf = await it.shelf("one", "a")
        id = await it.first()
        shelf.acts = dict.fromkeys(("metadata", "resolve", "search"), 5)
        for method, path in (("GET", f"/api/v1/items/{id}/metadata"),
                             ("POST", f"/api/v1/items/{id}/resolve"), ("GET", "/api/v1/search?q=x")):
            began = time.monotonic()
            assert await it.problem(path, method) == "source-failed"
            assert time.monotonic() - began < 1

    lab(test)


def test_cursors_hold_ids_only(lab):
    async def test(it):
        await it.shelf("one", *(f"a{n}" + "x" * 400 for n in range(60)))
        await it.shelf("two", *(f"b{n}" + "x" * 400 for n in range(60)))
        await it.good("/api/v1/search?q=x&limit=50")
        held = it.api.catalogue.cursors.of_client
        assert held and "xxxx" not in repr(held)

    lab(test)


def test_cursors(lab, monkeypatch):
    async def test(it):
        shelf = await it.shelf("one", *(f"a{n}" for n in range(6)))
        path = "/api/v1/search?q=x&limit=2"
        cursor = (await it.good(path))["next"]
        second = await it.good(f"{path}&cursor={cursor}")
        assert await it.good(f"{path}&cursor={cursor}") | {"next": 0} == second | {"next": 0}  # it can be used again
        shelf.acts = {"search": sdk.ConnectorError("down")}
        assert await it.problem(f"{path}&cursor={cursor}") == "source-failed"
        shelf.acts = {}
        assert len((await it.good(f"/api/v1/search?q=x&limit=4&cursor={cursor}"))["items"]) == 4
        assert await it.problem(f"/api/v1/search?q=y&cursor={cursor}") == "cursor-invalid"
        assert await it.problem(f"/api/v1/browse?cursor={cursor}") == "cursor-invalid"
        _, other = it.config.add_client("Other", ["catalogue"])
        assert await it.problem(f"{path}&cursor={cursor}", token=other) == "cursor-invalid"
        assert await it.problem(f"{path}&cursor=unknown") == "cursor-expired"
        now = time.monotonic()
        monkeypatch.setattr(catalogue, "clock", lambda: now + 3601)
        assert await it.problem(f"{path}&cursor={cursor}") == "cursor-expired"

    lab(test)


@pytest.mark.parametrize("query", [
    "search", "search?q=", "search?q=%20", "search?q=%09%C2%A0",
    "search?q=" + "x" * 201, "search?q=a&q=b", "search?q=a&limit=0",
    "search?q=a&limit=201", "search?q=a&limit=x", "search?q=a&limit=%D9%A5", "search?q=a&instance=A",
    "browse?parent=a%2Fb", "browse?parent=a&instance=one", "art/" + "a" * 32 + "?size=5", "items/a%20b",
])
def test_requests_that_do_not_fit(lab, query):
    async def test(it):
        await it.shelf("one")
        assert await it.problem(f"/api/v1/{query}") == "invalid-request"

    lab(test)


def test_what_a_later_client_may_send(lab):
    async def test(it):
        await it.shelf("one", "a")
        assert (await it.good("/api/v1/search?q=x&kind=hologram"))["items"] == []
        assert len((await it.good("/api/v1/search?q=x&kind=hologram,track&new=1"))["items"]) == 1
        assert (await it.good("/api/v1/search?q=x&kind=station"))["items"] == []
        for op in ("search?q=x&", "browse?"):
            assert await it.problem(f"/api/v1/{op}instance=none") == "not-found"

    lab(test)


# Items


def test_an_item_whose_source_is_away(lab):
    async def test(it):
        shelf = await it.shelf("one", "a")
        id = await it.first()
        path = f"/api/v1/items/{id}"
        assert (await it.good(path))["sources"][0]["connector"] == "shelf"
        for error, sources, metadata in ((sdk.ConnectorError("down"), 0, "source-failed"),
                                         (sdk.RateLimited("wait"), 1, "rate-limited"),
                                         (sdk.NotFound("a"), 0, "no-source"), (sdk.NoSource("a"), 0, "no-source")):
            shelf.acts = dict.fromkeys(("item", "metadata", "browse", "resolve"), error)
            item = await it.good(path)
            assert item["title"] == "a" and len(item["sources"]) == sources and item["playable"] == bool(sources)
            assert await it.problem(f"{path}/metadata") == metadata
            assert await it.problem(f"{path}/resolve", "POST") == metadata
        await it.sup.remove("one")
        assert (await it.good(path))["sources"] == []
        assert await it.problem(f"{path}/metadata") == "no-source"
        assert await it.problem(f"{path}/resolve", "POST") == "no-source"
        assert await it.problem("/api/v1/items/unknown") == "not-found"

    lab(test)


def test_a_folder_whose_source_is_away_is_not_empty(lab):
    async def test(it):
        shelf = await it.shelf("one")
        shelf.items = {"f": sdk.Item("f", "folder", "F", browsable=True), "t": sdk.Item("t", "track", "T")}
        folder, track = (i["id"] for i in (await it.good("/api/v1/browse"))["items"])
        assert (await it.good(f"/api/v1/browse?parent={track}"))["items"] == []
        for error, name in ((sdk.ConnectorError("down"), "source-failed"), (sdk.NotFound("f"), "no-source"),
                            (sdk.RateLimited("wait"), "rate-limited"), (sdk.Gone("f"), "item-gone")):
            shelf.acts = {"browse": error}
            assert await it.problem(f"/api/v1/browse?parent={folder}") == name

    lab(test)


def test_only_the_source_can_say_gone(lab):
    async def test(it):
        shelf = await it.shelf("one", "a")
        id = await it.first()
        shelf.acts = {"item": sdk.Gone("a")}
        assert await it.problem(f"/api/v1/items/{id}") == "item-gone"
        shelf.acts = {}
        assert await it.problem(f"/api/v1/items/{id}/metadata") == "item-gone"  # IceTune remembers
        assert await it.first() == id  # unless the source lists it again
        assert (await it.good(f"/api/v1/items/{id}"))["title"] == "a"

    lab(test)


def test_metadata_with_everything(lab):
    async def test(it):
        shelf = await it.shelf("one")
        shelf.items = {"a": sdk.Item("a", "track", "a", art=sdk.File("a.png"))}
        shelf.metadata = sdk.Metadata(
            "T", [sdk.Artist("A", UUID), sdk.Artist("B")], "Al", [sdk.Artist("AA")], 1, 2, 2026, ["ZZZ992601001"],
            {"recording": UUID}, ["G"], "CC0-1.0")
        about = await it.good(f"/api/v1/items/{await it.first()}/metadata")
        assert about["artists"] == [{"name": "A", "mbid": UUID}, {"name": "B"}]
        assert about["mbid"] and about["disc_number"] == 2 and about["art"][0]["url"].startswith("/api/v1/art/")

    lab(test)


def test_an_older_icetune_leaves_newer_files_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("ICETUNE_DATA", str(tmp_path))
    for kept, name in ((Config, "config.db"), (Register, "register.db")):
        kept(tmp_path).close()
        kept(tmp_path).close()  # its own files are fine
        db = sqlite3.connect(tmp_path / name)
        version, = db.execute("PRAGMA user_version").fetchone()
        assert version == 3
        db.execute("PRAGMA user_version = 4")
        db.close()
        with pytest.raises(DataError, match="newer version"):
            kept(tmp_path)
    with pytest.raises(SystemExit, match="newer version"):
        command.main(["client", "list"])
    monkeypatch.setenv("ICETUNE_DATA", str(tmp_path / "missing"))
    with pytest.raises(SystemExit, match="the data folder .*missing must exist"):
        command.main(["client", "list"])


def test_data_files_that_can_not_be_used_are_named(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(command, "RETRY", 0.05)
    Config(tmp_path).close()
    Register(tmp_path).close()
    (tmp_path / "register.db").chmod(0o400)

    async def test():
        stop = asyncio.Event()
        opening = asyncio.create_task(command.open_data(tmp_path, stop))
        await asyncio.sleep(0.3)
        assert caplog.text.count("not serving") == 1 and f"{tmp_path}/register.db must belong to user" in caplog.text
        (tmp_path / "register.db").chmod(0o600)
        config, register = await opening  # goes on by itself once that is put right
        config.close()
        register.close()
        (tmp_path / "config.db").write_bytes(b"something else" * 100)
        opening = asyncio.create_task(command.open_data(tmp_path, stop))
        await until(lambda: "config.db can't be opened: file is not a database" in caplog.text)
        stop.set()
        assert await opening is None

    asyncio.run(test())


def test_ids_survive_a_restart(tmp_path):
    register = Register(tmp_path)
    known, = register.remember("one", [("key", {"title": "A"}, "a.png")])
    register.close()
    register = Register(tmp_path)
    assert register.item(known.id) == known and register.art(known.item["art"]) == ("one", "a.png", "")
    assert register.remember("one", [("key", {"title": "B"}, None)])[0].id == known.id
    assert register.remember("two", [("key", {"title": "B"}, None)])[0].id != known.id
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", known.id)
    register.close()


TAGS = {"artists", "album", "album_artists", "track_number", "disc_number", "year", "isrcs", "mbid"}


def test_tags_have_the_same_names_everywhere():
    described = contract.SPEC["components"]["schemas"]
    for name in ("Item", "Metadata"):
        assert TAGS <= described[name]["properties"].keys()
        assert TAGS <= {f.name for f in dataclasses.fields(getattr(sdk, name))}
    assert all(described["Item"]["properties"][t] == described["Metadata"]["properties"][t] for t in TAGS)


def test_what_a_source_does_not_know_is_missing(lab):
    async def test(it):
        shelf = await it.shelf("one")
        shelf.items = {"bare": sdk.Item("bare", "track", "Bare", track_number=0, year=0), "full": sdk.Item(
            "full", "track", "Full", artists=[sdk.Artist("A", UUID.upper()), sdk.Artist("B")], album="Al",
            album_artists=[sdk.Artist("Various")], track_number=3, disc_number=2, year=2026,
            isrcs=["zz-z99-26-01001", "nonsense"], mbid={"recording": UUID, "release": "5"})}
        bare, full = (await it.good("/api/v1/search?q=x"))["items"]
        assert not TAGS & bare.keys() and bare["duration"] is None
        assert {t: full[t] for t in TAGS} == {
            "artists": [{"name": "A", "mbid": UUID}, {"name": "B"}], "album": "Al", "track_number": 3,
            "album_artists": [{"name": "Various"}], "disc_number": 2, "year": 2026, "isrcs": ["ZZZ992601001"],
            "mbid": {"recording": UUID}}

    lab(test)


def entry(title="T", **more):
    return {"kind": "track", "title": title, "duration": None, "live": False, "playable": True, "browsable": False,
            **more}


def test_ids_stay_with_their_source(tmp_path):
    register = Register(tmp_path)
    a, b, c = (register.remember(name, [("key", entry(name), None)])[0].id for name in ("a", "b", "c"))
    lead = lambda: [register.item(id).id for id in (a, b, c)]  # noqa: E731
    assert lead() == [a, b, c]

    joined = register.join(c, b)
    assert joined.id == b and joined.aliases == (c,) and lead() == [a, b, b]  # b was known first
    assert register.join(b, a).id == a and lead() == [a, a, a]
    assert register.join(c, b).aliases == (b, c)  # they are one already
    assert register.remember("c", [("key", entry("new"), None)])[0].id == a  # a later sighting changes nothing

    kept, part = register.split(b, {b, c})
    assert (kept.id, kept.split_into, part.id, part.aliases) == (a, (b,), b, (c,)) and lead() == [a, b, b]
    assert register.join(a, b).split_into == ()
    kept, part = register.split(a, {a})  # naming the other part comes to the same
    assert (kept.id, part.id, part.aliases) == (a, b, (c,))

    register.close()
    register = Register(tmp_path)
    assert lead() == [a, b, b] and register.item(a).split_into == (b,)
    register.close()


def test_what_can_not_be_joined_or_split(tmp_path):
    register = Register(tmp_path)
    a, b, gone = (register.remember(name, [("key", entry(), None)])[0].id for name in ("a", "b", "gone"))
    album = register.remember("a", [("album", entry() | {"kind": "album"}, None)])[0].id
    register.join(a, gone)
    register.mark_gone(gone)
    assert not register.item(gone).gone  # its other source still has it
    lonely = register.remember("x", [("key", entry(), None)])[0].id
    register.mark_gone(lonely)
    for wrong in (lambda: register.join(a, album), lambda: register.join(a, "none"), lambda: register.join(a, lonely),
                  lambda: register.split(a, {gone}), lambda: register.split(a, {a, gone}),
                  lambda: register.split(a, set()), lambda: register.split(a, {b}),
                  lambda: register.split("none", {a})):
        with pytest.raises(ValueError):
            wrong()
        assert not register.db.in_transaction
    register.mark_gone(a)
    assert register.item(a).gone and register.item(gone).gone
    register.close()


def test_a_joined_item_never_mixes_two_releases(tmp_path):
    register = Register(tmp_path)

    def joined(first, second):
        ids = [register.remember(name, [(f"{first}{second}", entry(**tags), None)])[0].id
               for name, tags in (("a", first), ("b", second))]
        item = register.join(*ids).item
        return {k: v for k, v in item.items() if k in TAGS}

    other = {"album": "Best of", "track_number": 9, "year": 1999, "artists": [{"name": "X"}], "isrcs": ["I"]}
    assert joined({"album": "First"}, other) == {"album": "First", "artists": [{"name": "X"}], "isrcs": ["I"]}
    assert joined({"year": 2020, "isrcs": ["J"]}, other) == other | {"isrcs": ["J"]}
    assert joined({"track_number": 4}, {"artists": [{"name": "X"}]}) == {
        "track_number": 4, "artists": [{"name": "X"}]}
    register.close()


def test_a_joined_item_over_the_api(lab):
    async def test(it):
        one, two = await it.shelf("one", "x"), await it.shelf("two", "x")
        a, b = (i["id"] for i in (await it.good("/api/v1/search?q=x"))["items"])
        a, (b,) = (joined := it.register.join(a, b)).id, joined.aliases  # either may have been seen first
        item = await it.good(f"/api/v1/items/{b}")
        assert item["id"] == a and item["aliases"] == [b]
        assert [s["instance"] for s in item["sources"]] == ["one", "two"]
        one.acts = {"item": sdk.Gone()}
        item = await it.good(f"/api/v1/items/{a}")
        assert item["id"] == a and item["playable"]
        assert [s["instance"] for s in (await it.good(f"/api/v1/items/{a}"))["sources"]] == ["two"]
        two.acts = {"item": sdk.Gone()}
        assert await it.problem(f"/api/v1/items/{a}") == "item-gone"
        assert await it.problem(f"/api/v1/items/{b}") == "item-gone"

        one.acts = two.acts = {}
        await it.good("/api/v1/search?q=x")  # listed again
        it.register.split(a, {b})
        assert (await it.good(f"/api/v1/items/{a}"))["split_into"] == [b]
        assert (await it.good(f"/api/v1/items/{b}"))["id"] == b

    lab(test)


OLD_ID = "id-of-"  # version 2 made them another way; they stay as they are


def test_a_register_from_before_items_could_be_joined(tmp_path, monkeypatch):
    db = sqlite3.connect(tmp_path / "register.db", autocommit=True)
    db.executescript("""
        CREATE TABLE items (id TEXT PRIMARY KEY, instance TEXT NOT NULL, key TEXT NOT NULL, item TEXT NOT NULL,
                            gone INTEGER NOT NULL DEFAULT 0) STRICT;
        CREATE TABLE art (id TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL) STRICT;
        PRAGMA user_version = 1;""")
    for name in "ab":
        db.execute("INSERT INTO items VALUES (?, ?, 'key', ?, 0)", (
            OLD_ID + name, name, json.dumps(entry(name))))
    run = store.run
    with monkeypatch.context() as patched:  # cut short: nothing of it may stay
        patched.setattr(store, "run", lambda db, script: (run(db, script), 1 / 0))
        with pytest.raises(ZeroDivisionError):
            Register(tmp_path)
    assert db.execute("PRAGMA user_version").fetchone() == (1,)
    assert "cluster" not in db.execute("SELECT sql FROM sqlite_schema WHERE name = 'items'").fetchone()[0]
    db.close()
    register = Register(tmp_path)
    a, b = (OLD_ID + name for name in "ab")
    assert register.item(a).item["title"] == "a" and register.item(b).id == b
    assert register.join(a, b).aliases == (b,)
    register.close()


def test_art(lab):
    async def test(it):
        shelf = await it.shelf("one")
        folder = it.folder / "extensions/shelf"
        (folder / "a.png").write_bytes(PNG)
        (folder / "b.svg").write_text("<svg><script/></svg>")
        shelf.items = {n: sdk.Item(n, "track", n, art=sdk.File(n)) for n in ("a.png", "b.svg", "none")}
        shelf.items["u"] = sdk.Item("u", "track", "u", art=sdk.Url("https://api.example.org/a.png"))
        good, svg, none, url = (await it.good("/api/v1/search?q=x"))["items"]
        status, headers, data = await it.ask(good["art"])
        assert (status, data, headers["Content-Type"]) == (200, PNG, "image/png")
        assert headers["Cache-Control"] == "private, max-age=86400"
        assert (await it.ask(good["art"], headers={"If-None-Match": headers["ETag"]}))[0] == 304
        (folder / "a.png").write_bytes(PNG + b"new")
        assert (await it.ask(good["art"], headers={"If-None-Match": headers["ETag"]}))[0] == 200
        assert await it.problem(svg["art"]) == await it.problem(none["art"]) == "source-failed"
        assert "art" not in url
        assert await it.problem("/api/v1/art/" + "a" * 32) == "not-found"
        assert await it.problem(good["art"], token="") == "token-invalid"

    lab(test)


# Streams


async def file_stream(it, data=bytes(range(256)) * 4000, format=None):
    shelf = await it.shelf("one", "a")
    (it.folder / "extensions/shelf/a.bin").write_bytes(data)
    shelf.streams["a"] = sdk.Stream(sdk.File("a.bin"), format or sdk.Format("mp3"), duration=10)
    return data, await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST")


def test_a_file_plays_and_seeks(lab):
    async def test(it):
        data, stream = await file_stream(it)
        assert stream["instance"] == "one" and not stream["live"] and stream["format"] == {"codec": "mp3"}
        url = stream["url"]
        assert it.token not in url
        status, headers, got = await it.ask(url, token="")
        assert (status, got) == (200, data) and headers["X-IceTune-Source-Format"] == "mp3/-/-"
        assert headers["Content-Type"] == "audio/mpeg" and headers["Cache-Control"] == "no-store"
        assert headers["Referrer-Policy"] == "no-referrer"
        size, tag = len(data), headers["ETag"]
        for asked, part in (("bytes=0-", data), ("bytes=5-9", data[5:10]), ("bytes=-7", data[-7:]),
                            (f"bytes={size - 1}-{size + 50}", data[-1:]), (f"bytes=-{size * 2}", data)):
            status, headers, got = await it.ask(url, token="", headers={"Range": asked, "If-Range": tag})
            assert (status, got) == (206, part), asked
            start = len(data) - len(part) if "=-" in asked else int(asked[6:].split("-")[0])
            assert headers["Content-Range"] == f"bytes {start}-{start + len(part) - 1}/{size}"
        for ignored in ("bytes=9-5", "bytes=0-1,5-6", "items=0-5", "bytes=-", "bytes=٥-"):
            assert (await it.ask(url, token="", headers={"Range": ignored.encode().decode("latin-1")}))[0] == 200
        for outside in (f"bytes={size}-", "bytes=-0"):
            status, headers, _ = await it.ask(url, token="", headers={"Range": outside})
            assert (status, headers["Content-Range"]) == (416, f"bytes */{size}")
        status, headers, got = await it.ask(url, "HEAD", token="")
        assert (status, got, headers["Content-Length"]) == (200, b"", str(size))
        (it.folder / "extensions/shelf/a.bin").write_bytes(b"changed")
        status, _, got = await it.ask(url, token="", headers={"Range": "bytes=2-", "If-Range": tag})
        assert (status, got) == (200, b"changed")

    lab(test)


def test_the_source_s_text_never_reaches_a_header(lab):
    async def test(it):
        _, stream = await file_stream(it, b"<script>", sdk.Format("mp3", "html\r\nX-A: b", 320))
        assert stream["format"] == {"codec": "mp3", "bitrate": 320}
        _, headers, _ = await it.ask(stream["url"], token="")
        assert headers["X-IceTune-Source-Format"] == "mp3/-/320" and "X-A" not in headers
        SHELVES["one"].streams["a"] = sdk.Stream(sdk.File("a.bin"), sdk.Format("other", "HTML"))
        stream = await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST")
        _, headers, _ = await it.ask(stream["url"], token="")
        assert headers["X-IceTune-Source-Format"] == "other/html/-"
        assert headers["Content-Type"] == "application/octet-stream"

    lab(test)


def test_resolve_requests(lab):
    async def test(it):
        await file_stream(it)
        path = f"/api/v1/items/{await it.first()}/resolve"
        assert await it.good(path, "POST", json={"format": "original", "instance": "other", "new": 1})
        assert await it.problem(path, "POST", json={"format": "opus"}) == "format-unavailable"
        for body in (b"[]", b"{", b'{"format": "wma"}', b'{"format": []}', b'{"instance": "A B"}', b"[" * 50000,
                     b'{"format": "opus", "format": "original"}', b" " * 70000 + b"{}"):
            assert await it.problem(path, "POST", data=body) == "invalid-request", body[:50]
        SHELVES["one"].streams["a"] = sdk.Stream(sdk.Url("https://api.example.org/?key=k"), sdk.Format("mp3"))
        assert await it.problem(path, "POST") == "source-failed"
        SHELVES["one"].streams["a"] = sdk.Stream(sdk.File("none"), sdk.Format("mp3"))
        assert await it.problem((await it.good(path, "POST"))["url"], token="") == "source-failed"

    lab(test)


def test_when_a_stream_address_ends(lab, monkeypatch):
    async def test(it):
        _, stream = await file_stream(it)
        url, now, moved = stream["url"], time.monotonic(), [0]
        monkeypatch.setattr(streams, "clock", lambda: now + moved[0])
        for moved[0] in (1700, 3400, 5100):  # used again and again within its idle time
            assert (await it.ask(url, token=""))[0] == 200
            await until(lambda: not any(e.open for e in it.api.streams.entries.values()))  # the response has closed
        moved[0] += 1700
        assert (await it.ask(url, "HEAD", token=""))[0] == 200  # which isn't use
        moved[0] += 200
        assert await it.problem(url, token="") == "stream-ended"
        assert await it.problem(url, token="") == "stream-ended"  # and forgotten
        assert await it.problem("/api/v1/streams/short", token="") == "not-found"
        SHELVES["one"].streams["a"] = sdk.Stream(sdk.File("a.bin"), sdk.Format("mp3"))  # of unknown length
        stream = await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST")
        assert stream["expires_at"] == stream["ends_at"] and stream["duration"] is None
        moved[0] += 23 * 3600
        assert (await it.ask(stream["url"], token=""))[0] == 200
        moved[0] += 3601  # a second more, because sums of such numbers are rounded
        assert await it.problem(stream["url"], token="") == "stream-ended"

    lab(test)


@pytest.mark.parametrize("way", ["client", "instance", "life", "unknown"])
def test_an_open_response_ends_with_its_right(lab, monkeypatch, way):
    monkeypatch.setattr(streams, "CHECK", 0.05)

    async def test(it):
        shelf = await it.shelf("one", "a")
        shelf.streams["a"] = sdk.Stream(sdk.Held(), sdk.Format("mp3", "mpeg"), live=True)
        stream = await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST")
        assert stream["live"]
        status, _, _ = await it.ask(stream["url"], "HEAD", token="")
        assert status == 200 and "listen" not in shelf.asked  # the source stays closed
        async with it.http.get(stream["url"]) as response:
            assert response.status == 200 and "ETag" not in response.headers
            assert await response.content.readexactly(5000) == b"x" * 5000
            if way == "client":
                it.config.remove_client(it.client.id)
            elif way == "instance":
                await it.sup.remove("one")
            elif way == "life":
                monkeypatch.setattr(streams, "LIFE", 0)
            else:
                def broken():
                    raise sqlite3.OperationalError("database is locked")

                monkeypatch.setattr(streams, "OLD", 0.3)
                monkeypatch.setattr(it.config, "streaming", broken)
            with pytest.raises(ClientError):
                async with asyncio.timeout(5):
                    await response.content.read()

    lab(test)


def test_at_most_four_responses_for_one_address(lab):
    async def test(it):
        shelf = await it.shelf("one", "a")
        shelf.streams["a"] = sdk.Stream(sdk.Held(), sdk.Format("mp3"), live=True)
        url = (await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST"))["url"]
        responses = [await it.http.get(url) for _ in range(4)]
        assert [r.status for r in responses] == [200] * 4
        assert await it.problem(url, token="") == "rate-limited"
        for response in responses:
            response.close()
        await until(lambda: not any(e.open for e in it.api.streams.entries.values()), 5)
        (await it.http.get(url)).close()

    lab(test)


def test_a_client_s_open_responses_have_a_total(lab, monkeypatch):
    monkeypatch.setattr(streams, "MAX_OPEN_CLIENT", 6)

    async def test(it):
        shelf = await it.shelf("one", "a")
        with open(it.folder / "extensions/shelf/long.wav", "wb") as file:
            file.truncate(40_000_000)  # more than the sockets between here and there take in
        shelf.streams["a"] = sdk.Stream(sdk.File("long.wav"), sdk.Format("pcm", "wav"), duration=9)
        path = f"/api/v1/items/{await it.first()}/resolve"
        urls = [(await it.good(path, "POST"))["url"] for _ in range(3)]
        responses = [await it.http.get(url) for url in urls[:2] for _ in range(3)]
        assert [r.status for r in responses] == [200] * 6
        mine = it.api.streams.open_of[it.client.id]
        await until(lambda: len(mine) == 6 and all(r.waiting for r in mine))
        assert await it.problem(urls[2], token="") == "rate-limited"  # none has waited for long

        _, other = it.config.add_client("Other", ["stream"])
        theirs = await it.http.get((await it.good(path, "POST", token=other))["url"])
        assert theirs.status == 200
        theirs.close()

        responses.pop().close()
        await until(lambda: len(mine) == 5)
        responses.append(await it.http.get(urls[2]))  # a closed one frees its place
        assert responses[-1].status == 200
        await until(lambda: len(mine) == 6 and all(r.waiting for r in mine))

        monkeypatch.setattr(streams, "STALLED", 0)
        longest = min(mine, key=lambda r: r.waiting)
        responses.append(await it.http.get(urls[2]))
        assert responses[-1].status == 200 and len(mine) == 6 and longest not in mine

        async def whole(response):
            try:
                return len(await response.read()) == 40_000_000
            except ClientError:
                return False

        assert sorted([await whole(r) for r in responses]) == [False] + [True] * 6
        await until(lambda: not mine and not any(e.open for e in it.api.streams.entries.values()))

    lab(test)


def test_a_live_stream_without_audio_fails_in_time(lab, monkeypatch):
    monkeypatch.setattr(streams, "FIRST_BYTE", 0.3)

    async def test(it):
        shelf = await it.shelf("one", "a")
        shelf.streams["a"] = sdk.Stream(sdk.Held(), sdk.Format("mp3"), live=True)
        url = (await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST"))["url"]
        for act in (5, sdk.ConnectorError("down")):
            shelf.acts = {"listen": act}
            assert await it.problem(url, token="") == "source-failed"

    lab(test)


# Below the API


async def raw(it, data: bytes) -> tuple[bytes, bytes]:
    """Head and body of the answer to bytes that no client library would send."""
    reader, writer = await asyncio.open_connection(it.http.host, it.http.port)
    writer.write(data)
    async with asyncio.timeout(5):
        head = await reader.readuntil(b"\r\n\r\n")
        size = int(re.search(rb"Content-Length: (\d+)", head)[1])
        answer = head, await reader.readexactly(size)
    writer.close()
    return answer


def test_requests_that_are_not_http(lab, caplog):
    async def test(it):
        for data in (f"GET /health HTTP/1.1\r\nBroken {it.token}\r\n\r\n".encode(),
                     f"GET /{it.token} {it.token} HTTP/9.x\r\n\r\n".encode(),
                     f"GET /health HTTP/1.1\r\nAuthorization: Bearer {it.token}\0\r\n\r\n".encode(),
                     b"GET /" + b"a" * 9000 + b" HTTP/1.1\r\n\r\n"):
            head, body = await raw(it, data)
            assert b" 400 " in head.split(b"\r\n")[0] and b"application/problem+json" in head and b"nosniff" in head
            assert json.loads(body)["type"] == "urn:icetune:problem:invalid-request"
            assert it.token.encode() not in body
        known, = it.register.remember("one", [("k", {}, None)])
        head, body = await raw(it, (
            f"POST /api/v1/items/{known.id}/resolve HTTP/1.1\r\nHost: a\r\nAuthorization: Bearer {it.token}\r\n"
            f"Transfer-Encoding: chunked\r\n\r\n{it.token}\r\n").encode())
        assert b" 400 " in head.split(b"\r\n")[0] and b"application/problem+json" in head
        assert it.token.encode() not in body
        for path in ("/health", "/none"):
            head, body = await raw(it, f"GET {path} HTTP/1.1\r\nHost: a\r\nExpect: {it.token}\r\n\r\n".encode())
            assert b" 400 " in head.split(b"\r\n")[0] and b"application/problem+json" in head
            assert it.token.encode() not in body
        assert it.token not in caplog.text

    lab(test)


def test_idle_connections_close(lab, monkeypatch):
    assert server.KEEP_ALIVE <= 75
    monkeypatch.setattr(server, "KEEP_ALIVE", 0.3)

    async def test(it):
        for data in (b"", b"GET /hea", b"GET /health HTTP/1.1\r\nHost: a\r\n\r\n"):
            reader, writer = await asyncio.open_connection(it.http.host, it.http.port)
            writer.write(data)
            async with asyncio.timeout(3):
                await reader.read()
            writer.close()

    lab(test)


# The command


def test_the_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ICETUNE_DATA", str(tmp_path))
    before = os.umask(0o022)
    try:
        command.main(["client", "add", "Player"])
        token = capsys.readouterr().out.split()[-1]
        command.main(["instance", "add", "fixture", "fixture", "--name", "Test files", "--set", "path=fixtures"])
        for bad in (["instance", "add", "fixture", "fixture"], ["instance", "add", "x", "none"],
                    ["instance", "add", "x", "fixture", "--set", "path=../x"], ["client", "remove", "none"]):
            with pytest.raises(SystemExit) as caught:
                command.main(bad)
            assert caught.value.code not in (0, None)
    finally:
        os.umask(before)
    assert (tmp_path / "config.db").stat().st_mode & 0o077 == 0
    config = Config(tmp_path)
    assert config.client_of(token).scopes == ("catalogue", "stream")
    assert [(i.id, i.name, i.settings) for i in config.instances()] == [
        ("fixture", "Test files", {"path": "fixtures"})]
    config.close()
    with pytest.raises(sqlite3.ProgrammingError):
        config.clients()


@pytest.mark.parametrize("env", [{}, {"ICETUNE_ADMIN_ADDRESS": "0.0.0.0"}])
def test_serving_from_start_to_stop(tmp_path, env, monkeypatch):
    kept = []

    async def keep(_):
        kept.append("began")
        try:
            await asyncio.Event().wait()
        finally:
            kept.append("ended")

    monkeypatch.setattr(command.Own, "keep", keep, raising=False)  # looks up the home's name, without any request
    control = str(tmp_path / "control.sock")
    launcher = Launcher(control)
    library.write(tmp_path / "extensions/fixture/fixtures")
    config = Config(tmp_path)
    _, token = config.add_client("Player", ["catalogue"])
    config.add_instance("fixture", "fixture", "Test files", {"path": "fixtures"})
    config.add_instance("lost", "no-such-connector", None, {})
    config.close()

    async def main():
        ready = asyncio.get_running_loop().create_future()
        serving = asyncio.create_task(command.serve(
            tmp_path, tmp_path / "extensions", "127.0.0.1", 0, control, ready, admin_port=0, env=env))
        headers = {"Authorization": f"Bearer {token}"}
        async with asyncio.timeout(20), ClientSession(f"http://127.0.0.1:{(await ready)[0]}", headers=headers) as http:
            while (health := await (await http.get("/health")).json())["checks"]["instance:fixture"] != "ok":
                await asyncio.sleep(0.05)
            assert health["status"] == "degraded" and health["checks"]["instance:lost"] == "failed"
            page = await (await http.get("/api/v1/browse")).json()
            assert [i["title"] for i in page["items"]] == ["Albums", "Artists", "Stations"]
            assert page["partial"] and [e["instance"] for e in page["errors"]] == ["lost"]
            if env:
                assert ready.result()[1] == 0  # no panel with a wrong setting, but the rest works
            else:
                async with http.get(f"http://127.0.0.1:{ready.result()[1]}/") as panel:
                    assert panel.status == 200 and "<title>IceTune" in await panel.text()
            assert kept == ["began"]
            os.kill(os.getpid(), signal.SIGTERM)
            await serving
        assert kept == ["began", "ended"]

    try:
        asyncio.run(main())
    finally:
        launcher.server.close()
