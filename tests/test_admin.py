# SPDX-License-Identifier: GPL-3.0-or-later
"""The panel over HTTP: who gets in, and what each change does."""
import asyncio
import base64
import json
import re
import sqlite3

import pytest
from aiohttp import DummyCookieJar
from aiohttp.test_utils import TestClient
from test_api import SHELF, SHELVES, Http, OnShelf, lab, until  # noqa: F401 - lab is a fixture

from icetune import __main__ as command
from icetune import manifest as manifests
from icetune import sdk
from icetune.admin import reach, server, store
from icetune.admin.reach import Reach, ReachError
from icetune.admin.store import TERMINAL, Admins
from icetune.api.store import Config
from icetune.runtime import gateway

KEYED = manifests.check({**SHELF.data, "id": "keyed", "name": "Keyed", "instances": "multiple", "settings": [
    {"key": "key", "type": "secret", "label": "Key", "required": True},
    {"key": "size", "type": "integer", "label": "Size", "default": 5},
    {"key": "extra", "type": "secret", "label": "Extra"}]})
FEED = manifests.check({**SHELF.data, "id": "feed", "name": "Feed", "instances": "multiple", "settings": [
    {"key": "server", "type": "url", "label": "Server"}, {"key": "other", "type": "url", "label": "Other"},
    {"key": "key", "type": "secret", "label": "Key"}, {"key": "note", "type": "string", "label": "Note"}],
    "open_hosts": {"from": ["setting:server", "setting:other"], "purpose": "P"}})
NET = manifests.check({**SHELF.data, "id": "net"})
QUIET = manifests.check({**SHELF.data, "id": "quiet", "hosts": []})
OPEN = manifests.check({**NET.data, "id": "open", "open_hosts": {"from": ["content"], "purpose": "P"}})
LOUD = manifests.check({**OPEN.data, "id": "loud", "settings": KEYED.data["settings"]})
OTHER = "http://evil.example"


class Browser:
    """One browser at the panel. `cookie` is what it holds."""

    def __init__(self, it, panel, http):
        self.it, self.panel, self.http, self.cookie, self.key, self.set = it, panel, http, None, None, ""
        self.host = f"{http.host}:{http.port}"
        self.scheme, self.more = "http", {}

    def holds(self):
        """What it sends to show who it is."""
        return {k: v for k, v in (("Cookie", self.cookie), ("X-IceTune-Key", self.key)) if v}

    async def ask(self, method, path, body=None, **headers):
        headers = {"Host": self.host, "Origin": f"{self.scheme}://{self.host}", "User-Agent": "Test/1"} | self.more | {
            k.replace("_", "-"): v for k, v in headers.items()}
        headers = {k: v for k, v in headers.items() if v is not None}
        headers |= self.holds()
        async with self.http.request(method, path, json=body, headers=headers) as response:
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert "default-src 'none'" in response.headers["Content-Security-Policy"]
            assert "Access-Control-Allow-Origin" not in response.headers
            self.set = response.headers.get("Set-Cookie", "")
            is_json = response.content_type == "application/json"
            return response.status, await (response.json() if is_json else response.text())

    async def good(self, method, path, body=None, **headers):
        status, answer = await self.ask(method, path, body, **headers)
        assert status == 200, answer
        return answer

    async def sign_in(self, code=None):
        status, answer = await self.ask("POST", "/api/sign-in", {"code": code or self.panel.admins.new_code(TERMINAL)})
        if status == 200:
            self.cookie, self.key = self.set.split(";")[0], answer.get("key")
        return status, answer

    def other(self):
        return Browser(self.it, self.panel, self.http)


@pytest.fixture
def panel(lab, monkeypatch):  # noqa: F811
    """panel(test, **settings): calls test(browser), which isn't signed in yet."""
    def runner(test, **env):
        async def inner(it):
            admin = server.Panel(it.config, it.sup, Reach.of(env), it.register)
            admin.connectors |= {"shelf": SHELF, "keyed": KEYED, "feed": FEED, "net": NET, "quiet": QUIET, "open": OPEN,
                                 "loud": LOUD}
            async with TestClient(Http(admin.app()), cookie_jar=DummyCookieJar()) as http:
                await test(Browser(it, admin, http))

        lab(inner)

    return runner


@pytest.fixture
def moved(monkeypatch):
    now, add = store.clock(), [0]
    monkeypatch.setattr(store, "clock", lambda: now + add[0])
    return add


# Signing in


def test_nothing_without_signing_in(panel):
    async def test(it):
        for path in ("/", "/panel.js", "/panel.css"):
            assert (await it.ask("GET", path))[0] == 200
        for route in it.http.server.app.router.routes():
            path = route.resource.canonical.replace("{id}", "x")
            if path.startswith("/api/") and path != "/api/sign-in" and route.method != "HEAD":
                assert (await it.ask(route.method, path, {}))[0] == 401, path
        it.cookie = f"icetune_admin={it.it.token}"  # an app's token isn't a session
        assert (await it.ask("GET", "/api/state"))[0] == 401
        assert (await it.ask("GET", "/api/state", Authorization=f"Bearer {it.it.token}"))[0] == 401
        assert (await it.ask("GET", "/none"))[0] == 404 and (await it.ask("DELETE", "/"))[0] == 405
        await it.sign_in()
        session = it.cookie.split("=")[1]
        assert (await it.it.ask("/api/v1/me", token=session))[0] == 401  # and the other way round

    panel(test)


def test_a_code_works_once(panel, moved):
    async def test(it):
        code = it.panel.admins.new_code(TERMINAL)
        assert re.fullmatch(r"([0-9A-HJKMNP-TV-Z]{4}-){3}[0-9A-HJKMNP-TV-Z]{4}", code)
        rows = str([list(it.it.config.db.execute(f"SELECT * FROM {t}")) for t in ("admin_code", "admin_log")])
        assert code not in rows and code.replace("-", "") not in rows
        two = it.other()
        answers = await asyncio.gather(it.sign_in(code), two.sign_in(code))
        assert sorted(status for status, _ in answers) == [200, 403]

        first, second = it.panel.admins.new_code(TERMINAL), it.panel.admins.new_code(TERMINAL)
        assert (await it.other().sign_in(first))[0] == 403  # replaced by the second
        assert (await it.other().sign_in(f" {second.lower().replace('-', ' ').replace('0', 'o')} "))[0] == 200
        late = it.panel.admins.new_code(TERMINAL)
        moved[0] += store.CODE_LIFE + 1
        assert (await it.other().sign_in(late))[0] == 403
        for odd in (None, 5, "", "x" * 5000, ["a"]):
            assert (await it.ask("POST", "/api/sign-in", {"code": odd}))[0] in (403, 429)

    panel(test)


def test_wrong_codes_are_limited_but_lock_nobody_out(panel, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(server, "clock", lambda: now[0])

    async def test(it):
        code = it.panel.admins.new_code(TERMINAL)
        wrong = [(await it.ask("POST", "/api/sign-in", {"code": "WRONG"}))[0] for _ in range(server.WRONG_CODES + 2)]
        assert wrong == [403] * server.WRONG_CODES + [429] * 2
        assert (await it.sign_in(code))[0] == 200
        now[0] += server.WINDOW
        assert (await it.ask("POST", "/api/sign-in", {"code": "WRONG"}))[0] == 403

    panel(test)


def test_wrong_codes_push_nothing_out_of_the_log(panel, moved, monkeypatch):
    monkeypatch.setattr(store, "LOG_LINES", 20)
    monkeypatch.setattr(server, "clock", lambda: moved[0])

    async def test(it):
        await it.sign_in()
        before = it.panel.admins.log()
        for _ in range(30):
            moved[0] += 3700
            assert (await it.ask("POST", "/api/sign-in", {"code": "WRONG"}))[0] == 403
        first, *rest = (await it.good("GET", "/api/state"))["log"]
        assert rest == before
        assert first["who"] == "" and first["count"] == 30 and first["at"] - first["since"] == pytest.approx(29 * 3700)

    panel(test)


def test_odd_bytes_are_just_wrong(panel, caplog):
    """Anybody who reaches the port can send them, so they mustn't fill IceTune's log."""
    async def test(it):
        for code in ("\ud800", "\x00", "\u212a" * 16, "\uff11" * 16, "A" * 15 + "\udfff"):
            assert (await it.ask("POST", "/api/sign-in", {"code": code}))[0] == 403, ascii(code)
        for name in (b"icetune_admin", b"__Host-icetune_admin"):
            for value in (b"\xff\xfe", b"\xed\xa0\x80", "\u212a".encode(), b'"\\377"', b""):
                reader, writer = await asyncio.open_connection(it.http.host, it.http.port)
                writer.write(b"GET /api/state HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
                             b"X-IceTune-Key: " + value + b"\r\nCookie: " + name + b"=" + value + b"\r\n\r\n")
                assert (await reader.read()).split()[1] in (b"401", b"400"), value
                writer.close()
        assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]

    panel(test)


def test_cookie_and_key_count_only_together(panel):
    """Cookies ignore ports: other services on the same server get this one's over plain HTTP."""
    async def test(it):
        other = it.other()
        await it.sign_in()
        await other.sign_in()
        assert it.key and it.key not in it.cookie and it.key not in str(await it.good("GET", "/api/state"))
        assert it.key not in str(list(it.it.config.db.execute("SELECT * FROM admin_sessions")))
        cookie, key = it.cookie, it.key
        for it.cookie, it.key in ((cookie, None), (None, key), (cookie, other.key), (other.cookie, key), (cookie, "x")):
            assert (await it.ask("GET", "/api/state"))[0] == 401
            assert (await it.ask("POST", "/api/codes", {}))[0] == 401
            assert (await it.ask("DELETE", "/api/sessions/mine"))[0] == 401
        it.cookie, it.key = cookie, key
        await it.good("GET", "/api/state")

    panel(test)


def test_the_cookie(panel):
    async def test(it):
        await it.sign_in()
        assert it.set.startswith("icetune_admin=") and "Secure" not in it.set
        assert all(part in it.set for part in ("HttpOnly", "SameSite=Strict", "Path=/"))
        secret = it.cookie.split("=")[1]
        assert secret not in str(list(it.it.config.db.execute("SELECT * FROM admin_sessions")))
        await it.good("DELETE", "/api/sessions/mine")
        assert 'icetune_admin=""' in it.set and (await it.ask("GET", "/api/state"))[0] == 401

        it.cookie, it.scheme, it.host, it.more = None, "https", "music.example.test", {"X-Forwarded-Proto": "https"}
        await it.sign_in()
        assert it.set.startswith("__Host-icetune_admin=") and "; Secure" in it.set
        assert (await it.good("GET", "/api/state"))["warning"] is None

        # Browsers ignore this header over HTTP and complain about it.
        for scheme, sent in (("https", "same-origin"), ("http", None)):
            for path in ("/", "/api/nothing"):
                async with it.http.get(path, headers={"Host": it.host, "X-Forwarded-Proto": scheme}) as response:
                    assert response.headers.get("Cross-Origin-Opener-Policy") == sent, (scheme, path)

    panel(test, ICETUNE_ADMIN_NAMES="music.example.test", ICETUNE_ADMIN_PROXY="127.0.0.1")


def test_a_session_ends(panel, moved):
    async def test(it):
        await it.sign_in()
        for _ in range(2):
            moved[0] += store.IDLE - 10
            await it.good("GET", "/api/state")  # used in time, twice
        moved[0] += store.IDLE - 10
        assert moved[0] < store.LIFE
        await it.good("GET", "/api/state")
        moved[0] = store.LIFE + 1
        assert (await it.ask("GET", "/api/state"))[0] == 401  # however often it was used

        await it.sign_in()
        moved[0] += store.IDLE - 10
        await it.good("GET", "/api/state?poll")  # an open page that nobody touches
        moved[0] += 20
        assert (await it.ask("GET", "/api/state"))[0] == 401

    panel(test)


def test_ending_sessions(panel):
    async def test(it):
        one, two, three = it, it.other(), it.other()
        for browser in (one, two, three):
            await browser.sign_in((await one.good("POST", "/api/codes", {}))["code"] if browser is not one else None)
        sessions = (await one.good("GET", "/api/state"))["sessions"]
        assert len(sessions) == 3 and sum(s["mine"] for s in sessions) == 1
        mine = {s["id"] for s in (await two.good("GET", "/api/state"))["sessions"] if s["mine"]}.pop()
        await one.good("DELETE", f"/api/sessions/{mine}")
        assert (await two.ask("GET", "/api/state"))[0] == 401
        assert (await one.ask("DELETE", f"/api/sessions/{mine}"))[0] == 404
        code = it.panel.admins.new_code(TERMINAL)
        assert (await one.good("DELETE", "/api/sessions"))["ended"] == 1
        assert (await three.ask("GET", "/api/state"))[0] == 401
        assert (await two.sign_in(code))[0] == 403
        await one.good("GET", "/api/state")
        it.panel.admins.end_all(TERMINAL)
        assert (await one.ask("GET", "/api/state"))[0] == 401

    panel(test)


def test_ending_a_session_ends_its_code(panel):
    async def test(it):
        one, two = it, it.other()
        await one.sign_in()
        await two.sign_in()
        mine, = (s["id"] for s in (await two.good("GET", "/api/state"))["sessions"] if s["mine"])
        code = (await two.good("POST", "/api/codes", {}))["code"]
        await one.good("DELETE", f"/api/sessions/{mine}")
        assert (await two.sign_in(code))[0] == 403
        await two.sign_in()
        mine, = (s["id"] for s in (await two.good("GET", "/api/state"))["sessions"] if s["mine"])
        code = it.panel.admins.new_code(TERMINAL)  # someone else's stays
        await one.good("DELETE", f"/api/sessions/{mine}")
        assert (await two.sign_in(code))[0] == 200

    panel(test)


def test_a_change_that_was_held_back_ends_with_its_session(panel):
    async def test(it):
        async def slowly(text):
            yield text[:5]
            await asyncio.sleep(0.1)
            it.panel.admins.end_all(TERMINAL)
            yield text[5:]

        SHELVES["one"] = OnShelf("a")
        await it.sign_in()
        await it.good("POST", "/api/instances", {"connector": "keyed", "id": "one", "settings": {"key": "abcdefg"}})
        for method, path, body in (
            ("POST", "/api/clients", {"name": "Late", "scopes": ["stream"]}),
            ("POST", "/api/instances", {"connector": "shelf", "id": "late", "settings": {}}),
            ("PUT", "/api/instances/one", {"name": "Late", "settings": {}}),
        ):
            await it.sign_in()
            async with it.http.request(method, path, data=slowly(json.dumps(body).encode()), headers={
                    "Origin": f"http://{it.host}", "Content-Type": "application/json", **it.holds()}) as response:
                assert response.status == 401, path
        await it.sign_in()
        async with it.panel.changing:  # another change is under way
            late = asyncio.create_task(it.ask("DELETE", "/api/instances/one"))
            await asyncio.sleep(0.1)
            it.panel.admins.end_all(TERMINAL)
        assert (await late)[0] == 401
        assert [c.name for c in it.it.config.clients()] == ["Test"]
        assert [(i.id, i.name) for i in it.it.config.instances()] == [("one", None)]

    panel(test)


# From where


def test_only_its_own_page_and_names_get_through(panel):
    async def test(it):
        await it.sign_in()
        new = {"name": "App", "scopes": ["stream"]}
        port = it.http.port
        for origin in (OTHER, None, "null", f"https://{it.host}", f"http://127.0.0.1:{port + 1}", "http://127.0.0.1"):
            assert (await it.ask("POST", "/api/clients", new, Origin=origin))[0] == 403, origin
            assert (await it.ask("DELETE", "/api/sessions", Origin=origin))[0] == 403
            assert (await it.ask("POST", "/api/sign-in", {"code": "X"}, Origin=origin))[0] == 403
        for host in ("evil.example", "127.0.0.1.evil.example", "evil.example:80", "localhost" + "@evil.example", "",
                     "0.0.0.0", "[::1", "music.example.test.evil.example"):
            for path in ("/", "/api/state"):
                assert (await it.ask("GET", path, Host=host, Origin=f"http://{host}"))[0] == 421, host
        for host in (f"localhost:{port}", "[::1]:8741", "music.example.test", "MUSIC.example.test:81", "192.0.2.9"):
            assert (await it.ask("GET", "/api/state", Host=host))[0] == 200, host
        # Nobody named as the proxy, so nobody's word counts.
        for name in ("X-Forwarded-Host", "X-Forwarded-Proto", "Forwarded"):
            value = {"X-Forwarded-Host": "localhost", "X-Forwarded-Proto": "https", "Forwarded": "host=localhost"}[name]
            assert (await it.ask("GET", "/", Host="evil.example", **{name: value}))[0] == 421
        await it.ask("POST", "/api/sign-in", {"code": "X"}, X_Forwarded_Proto="https")
        async with it.http.post("/api/clients", data="{}", headers={
                "Origin": f"http://{it.host}", **it.holds(), "Content-Type": "text/plain"}) as response:
            assert response.status == 415
        assert len(it.it.config.clients()) == 1

    panel(test, ICETUNE_ADMIN_NAMES="music.example.test", ICETUNE_ADMIN_ADDRESS="192.0.2.9")


@pytest.mark.parametrize("name, value", [
    ("ADDRESS", "1.1.1.1"),  # pii-scan: allow (a public resolver's address)
    ("ADDRESS", "0.0.0.0"), ("ADDRESS", "::"), ("ADDRESS", "server"), ("PORT", "0"),
    ("PORT", "x"), ("NAMES", "https://a.example"), ("NAMES", "a.example:80"), ("NAMES", "*.a.example"),
    ("PROXY", "proxy"), ("PROXY", "0.0.0.0/0")])
def test_wrong_settings_are_named(name, value):
    with pytest.raises(ReachError, match=f"wrong setting: ICETUNE_ADMIN_{name}: "):
        Reach.of({f"ICETUNE_ADMIN_{name}": value})


def test_what_the_code_command_says(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ICETUNE_DATA", str(tmp_path))
    monkeypatch.setattr(command, "PORT", 1)  # nothing listens there
    command.main(["admin", "code"])
    said = capsys.readouterr().out
    assert re.search(r"\b(\w{4}-){3}\w{4}\b", said) and "http://127.0.0.1:8741" in said
    assert "on the server itself only" in said and "ICETUNE_ADMIN_ADDRESS" in said and "isn't running" in said
    monkeypatch.setenv("ICETUNE_ADMIN_ADDRESS", "192.0.2.9")
    monkeypatch.setenv("ICETUNE_ADMIN_NAMES", "music.example.test")
    command.main(["admin", "code"])
    said = capsys.readouterr().out
    assert "http://192.0.2.9:8741" in said and "music.example.test" in said and reach.PLAIN in said
    assert "itself only" not in said
    monkeypatch.setenv("ICETUNE_ADMIN_ADDRESS", "0.0.0.0")
    with pytest.raises(SystemExit, match="ICETUNE_ADMIN_ADDRESS"):
        command.main(["admin", "code"])


# What it changes


def test_apps(panel):
    async def test(it):
        await it.sign_in()
        made = await it.good("POST", "/api/clients", {"name": " <b>Player</b>\n", "scopes": ["stream", "catalogue"]})
        assert (await it.it.ask("/api/v1/me", token=made["token"]))[2]["scopes"] == ["catalogue", "stream"]
        state = await it.good("GET", "/api/state")
        assert {"id": made["id"], "name": "<b>Player</b>", "scopes": ["catalogue", "stream"]} in state["clients"]
        assert made["token"] not in str(state)
        for bad in ({"name": "", "scopes": ["stream"]}, {"name": "x" * 101, "scopes": ["stream"]}, {"name": "x"},
                    {"name": "x", "scopes": []}, {"name": "x", "scopes": ["admin"]}, {"name": "x", "scopes": [["a"]]},
                    {"name": 5, "scopes": ["stream"]}):
            assert (await it.ask("POST", "/api/clients", bad))[0] == 400, bad
        await it.good("DELETE", f"/api/clients/{made['id']}")
        assert (await it.it.ask("/api/v1/me", token=made["token"]))[0] == 401
        assert (await it.ask("DELETE", f"/api/clients/{made['id']}"))[0] == 404
        log = (await it.good("GET", "/api/state"))["log"]
        assert [line["what"] for line in log[:3]] == ["removed an app", "added an app", "signed in"]

    panel(test)


def test_connectors(panel):
    async def test(it):
        await it.sign_in()
        for name in ("one", "two"):
            SHELVES[name] = OnShelf(name)
        sup, secret = it.it.sup, "s3cret-value"

        async def shown(name):
            state = await it.good("GET", "/api/state")
            assert secret not in str(state)
            return next(i for i in state["instances"] if i["id"] == name)

        add = {"connector": "keyed", "id": "one", "name": "First", "settings": {"key": secret, "size": None}}
        await it.good("POST", "/api/instances", add)
        await it.good("POST", "/api/instances", {**add, "id": "two", "name": ""})
        await until(lambda: all(sup.instances[n].status == "ok" for n in ("one", "two")))
        one = await shown("one")
        assert one["status"] == "ok" and one["secrets"] == ["key"] and one["settings"] == {} and one["name"] == "First"
        assert sup.instances["one"].settings == {"key": secret, "size": 5}
        assert (await shown("two"))["name"] == "Keyed"
        assert (await it.it.good("/api/v1/search?q=x"))["items"][0]["title"] == "one"

        await it.good("PUT", "/api/instances/one", {"name": "Other", "settings": {"size": 7}})  # the secret stays
        assert list(sup.instances) == ["one", "two"]  # and so does its place
        await until(lambda: sup.instances["one"].status == "ok")
        assert sup.instances["one"].settings == {"key": secret, "size": 7}
        assert [(i.id, i.name, i.settings) for i in it.it.config.instances()][0] == (
            "one", "Other", {"size": 7, "key": secret})
        status, said = await it.ask("PUT", "/api/instances/one", {"settings": {"size": "big", "key": "new-" + secret}})
        assert status == 400 and "size" in said["error"] and secret not in said["error"]
        assert sup.instances["one"].settings["size"] == 7

        for bad, wanted in ((add, 409), ({**add, "id": "A b"}, 400), ({**add, "connector": "none", "id": "x"}, 400),
                            ({**add, "id": "x", "settings": {}}, 400), ({**add, "id": "x", "settings": []}, 400)):
            assert (await it.ask("POST", "/api/instances", bad))[0] == wanted, bad
        await it.good("POST", "/api/instances", {"connector": "fixture", "id": "files", "settings": {}})
        again = {"connector": "fixture", "id": "more", "settings": {}}
        assert (await it.ask("POST", "/api/instances", again))[0] == 409  # its manifest says once

        await it.good("DELETE", "/api/instances/one")
        assert "one" not in sup.instances and (await it.ask("DELETE", "/api/instances/one"))[0] == 404
        assert (await it.ask("PUT", "/api/instances/one", {"settings": {}}))[0] == 404
        log = str((await it.good("GET", "/api/state"))["log"])
        assert "changed a connector" in log and "removed a connector" in log and secret not in log

    panel(test)


def test_an_optional_secret_can_be_removed(panel):
    async def test(it):
        SHELVES["one"] = OnShelf("a")
        await it.sign_in()
        values = {"key": "abcdefg", "extra": "hijklmn"}
        await it.good("POST", "/api/instances", {"connector": "keyed", "id": "one", "settings": values})
        status, said = await it.ask("PUT", "/api/instances/one", {"settings": {"key": None}})
        assert status == 400 and said["fields"] == {"settings.key": "is required"}
        await it.good("PUT", "/api/instances/one", {"settings": {"extra": None}})
        assert it.it.config.instances()[0].settings == {"key": "abcdefg"}

    panel(test)


def test_secrets_are_asked_for_again_when_an_address_changes(panel):
    async def test(it):
        SHELVES["one"] = OnShelf("a")
        await it.sign_in()

        async def change(**values):
            status, said = await it.ask("PUT", "/api/instances/one", {"settings": values})
            stored, = it.it.config.instances()
            return status, set(said.get("fields", ())), stored.settings

        first = {"server": "https://a.example.org/x", "key": "k3y-value"}
        await it.good("POST", "/api/instances", {"connector": "feed", "id": "one", "settings": first})
        assert await change(server=first["server"], note="n") == (200, set(), first | {"note": "n"})
        kept = first | {"note": "n"}
        for address in ("https://b.example.org/x", "http://a.example.org/x", "https://a.example.org:444/x",
                        "https://a.example.org/y"):
            assert await change(server=address) == (400, {"settings.key"}, kept), address
            assert it.it.sup.instances["one"].settings == kept
        assert await change(server=first["server"], other="https://b.example.org/") == (400, {"settings.key"}, kept)
        new = {"server": "https://b.example.org/x", "key": "other-key"}
        assert await change(**new) == (200, set(), new)
        assert await change() == (200, set(), {"key": "other-key"})  # no address: nowhere new to go
        assert await change(server="https://c.example.org/", key=None) == (
            200, set(), {"server": "https://c.example.org/"})
        assert await change(server="https://d.example.org/") == (200, set(), {"server": "https://d.example.org/"})

    panel(test)


def test_an_address_with_a_password_is_a_secret(panel, caplog):
    caplog.set_level("INFO")

    async def test(it):
        shelf = SHELVES["one"] = OnShelf("a")
        await it.sign_in()
        login = "someone:hunter2x"
        address = f"https://{login}@radio.example.org/list.m3u?token=t0ken-value&kind=playlist"

        async def shown():
            state = await it.good("GET", "/api/state")
            assert not any(part in str(state) for part in ("hunter2x", "t0ken-value", "someone"))
            instance, = state["instances"]
            return instance

        await it.good("POST", "/api/instances", {"connector": "feed", "id": "one", "settings": {
            "server": address, "other": "https://plain.example.org/list.m3u"}})
        one = await shown()
        assert one["secrets"] == ["server"] and one["settings"] == {"other": "https://plain.example.org/list.m3u"}
        assert one["addresses"] == {"server": "https://…@radio.example.org/list.m3u?token=…&kind=…"}
        await it.good("PUT", "/api/instances/one", {"settings": {"note": "n"}})  # not sent: it stays
        assert it.it.config.instances()[0].settings == {"server": address, "note": "n"}
        assert "hunter2x" not in repr(it.it.config.instances())
        await until(lambda: it.it.sup.instances["one"].status == "ok")
        assert it.it.sup.instances["one"].settings["server"] == address  # the connector needs all of it

        basic = base64.b64encode(login.encode()).decode()
        shelf.acts = {"search": sdk.ConnectorError(f"no {address} with {basic}"), "metadata": ValueError(address)}
        _, _, said = await it.it.ask("/api/v1/search?q=x")
        item = it.it.register.remember("one", [("a", {
            "kind": "track", "title": "a", "duration": None, "live": False, "playable": True}, None)], "feed")[0].id
        _, _, also = await it.it.ask(f"/api/v1/items/{item}/metadata")
        for text in (str(said), str(also), caplog.text, str(await shown())):
            assert not any(part in text for part in ("hunter2x", "t0ken-value", basic))
        assert "ValueError: https://[secret]" in caplog.text
        await it.good("PUT", "/api/instances/one", {"settings": {"server": None}})
        assert it.it.config.instances()[0].settings == {}

    panel(test)


HIDDEN = {"server": "https://someone:hunter2x@radio.example.org/list.m3u", "key": "k3y-value"}  # pii-scan: allow


def test_a_shortened_address_can_t_be_saved(panel):
    """What the panel shows after "Set now:" looks like an address, so somebody will copy and change it."""
    async def test(it):
        SHELVES["one"] = OnShelf("a")
        await it.sign_in()
        await it.good("POST", "/api/instances", {"connector": "feed", "id": "one", "settings": HIDDEN})
        shown = (await it.good("GET", "/api/state"))["instances"][0]["addresses"]["server"]
        for copied in (shown, shown.replace("list", "other"), "https://a.example.org/?token=…",
                       "https://%E2%80%A6@radio.example.org/"):  # pii-scan: allow (no email address)
            status, said = await it.ask("PUT", "/api/instances/one", {"settings": {"server": copied, "key": "new"}})
            assert status == 400 and "stands for" in said["fields"]["settings.server"], copied
            assert it.it.config.instances()[0].settings == HIDDEN
        await it.good("PUT", "/api/instances/one", {"settings": {"server": "https://a.example.org/", "key": "new"}})

    panel(test)


def test_a_hidden_address_can_t_be_guessed(panel, caplog):
    """A right guess must look exactly like a wrong one."""
    caplog.set_level("INFO")

    async def test(it):
        SHELVES["one"] = OnShelf("a")
        await it.sign_in()
        await it.good("POST", "/api/instances", {"connector": "feed", "id": "one", "settings": HIDDEN})
        said = [await it.ask("PUT", "/api/instances/one", {"settings": {"server": guess}}) for guess in (
            HIDDEN["server"].replace("hunter2x", "hunter2y"), HIDDEN["server"])]
        assert said[0] == said[1] and said[0][0] == 400 and set(said[0][1]["fields"]) == {"settings.key"}
        assert it.it.config.instances()[0].settings == HIDDEN
        line, = [x for x in (await it.good("GET", "/api/state"))["log"] if "without its secrets" in x["what"]]
        assert line["about"] == "one, 2 times" and "hunter2" not in str(line) + caplog.text
        await it.good("PUT", "/api/instances/one", {"settings": {"note": "n"}})  # control: nothing else asks for them
        await it.good("PUT", "/api/instances/one", {"settings": HIDDEN})

    panel(test)


def test_a_renamed_setting_s_old_value_stays_hidden(panel):
    async def test(it):
        SHELVES["one"] = OnShelf("a")
        await it.sign_in()
        await it.good("POST", "/api/instances", {"connector": "feed", "id": "one", "settings": HIDDEN | {"note": "n"}})
        renamed = [s | {"key": "new_key"} if s["key"] == "key" else s for s in FEED.data["settings"]]
        it.panel.connectors["feed"] = manifests.check(FEED.data | {"settings": renamed})  # an update
        state = await it.good("GET", "/api/state")
        assert "k3y-value" not in str(state)
        one, = state["instances"]
        assert one["old"] == ["key"] and one["secrets"] == ["server"] and one["settings"] == {"note": "n"}
        await it.good("PUT", "/api/instances/one", {"settings": {"note": "n"}})  # saving takes it away
        assert it.it.config.instances()[0].settings == {"server": HIDDEN["server"], "note": "n"}
        assert (await it.good("GET", "/api/state"))["instances"][0]["old"] == []

    panel(test)


def test_what_a_connector_may_send(panel):
    async def test(it):
        await it.sign_in()
        said = {c["id"]: c["sends"] for c in (await it.good("GET", "/api/state"))["connectors"]}
        assert said["shelf"] is said["keyed"] is said["net"] is None
        assert "send anything it knows to anybody" in said["open"]["text"] and not said["open"]["loud"]
        assert "its secrets included" in said["loud"]["text"] and said["loud"]["loud"]

    panel(test)


def test_a_connector_s_note(panel):
    async def test(it):
        shelf = await it.it.shelf("one", "a")
        await it.sign_in()

        async def shown():
            return (await it.good("GET", "/api/state"))["instances"][0]["note"]

        assert await shown() is None
        for note, wanted in (("Left out: 2.\x00\n", "Left out: 2."), (None, None), ("x" * 5000, "x" * 1000)):
            shelf.note = note
            await it.it.ask("/api/v1/browse")
            assert await shown() == wanted

    panel(test)


def test_what_the_panel_says_about_the_network(panel):
    async def test(it):
        SHELVES["quiet"], SHELVES["net"] = OnShelf("a"), OnShelf("a")
        await it.sign_in()

        async def state():
            found = await it.good("GET", "/api/state")
            return found["network"], {i["id"]: i["problem"] for i in found["instances"]}

        await it.good("POST", "/api/instances", {"connector": "quiet", "id": "quiet", "settings": {}})
        assert (await state())[0] is None  # nothing that uses the network
        assert (await it.good("GET", "/api/state"))["home"] == []
        await it.good("POST", "/api/instances", {"connector": "net", "id": "net", "settings": {}})
        await until(lambda: it.it.sup.instances["net"].status == "ok")
        warning, problems = await state()
        assert "ICETUNE_OWN_NETWORKS" in warning and problems == {"quiet": None, "net": None}
        it.it.sup.gateway.own = gateway.Own.of({"ICETUNE_OWN_NETWORKS": "x"})
        warning, problems = await state()
        assert "wrong setting" in warning and problems["quiet"] is None
        assert "reaches nothing" in problems["net"] and "ICETUNE_OWN_NETWORKS" in problems["net"]
        address = "11.0.0.99"  # pii-scan: allow (made up)
        it.it.sup.gateway.own = gateway.Own.of({"ICETUNE_OWN_NETWORKS": address})
        found = await it.good("GET", "/api/state")
        assert found["network"] is None and found["home"] == [{"address": address, "name": None, "at": None}]

    panel(test)


def test_errors_name_their_fields(panel):
    async def test(it):
        await it.sign_in()
        new = {"connector": "keyed", "id": "one", "settings": {"key": "abcdefg"}}
        await it.good("POST", "/api/instances", new)
        for path, body, fields in (
            ("/api/clients", {"name": " ", "scopes": ["stream"]}, {"name"}),
            ("/api/clients", {"name": "x", "scopes": []}, {"scopes"}),
            ("/api/instances", new, {"id"}), ("/api/instances", {**new, "id": "A"}, {"id"}),
            ("/api/instances", {**new, "connector": "x"}, {"connector"}),
            ("/api/instances", {**new, "id": "two", "name": "x" * 101}, {"name"}),
            ("/api/instances", {**new, "id": "two", "settings": {"size": "x"}}, {"settings.key", "settings.size"}),
        ):
            status, said = await it.ask("POST", path, body)
            assert status in (400, 409) and set(said["fields"]) == fields, said

    panel(test)


def test_changes_from_the_terminal_wait_for_a_restart(panel):
    async def test(it):
        await it.sign_in()
        SHELVES["later"] = OnShelf("a")
        it.it.config.add_instance("later", "shelf", None, {})
        instance, = (await it.good("GET", "/api/state"))["instances"]
        assert instance["status"] == "disabled" and "starts again" in instance["problem"]
        await it.good("PUT", "/api/instances/later", {"settings": {}})  # or is saved here
        await until(lambda: it.it.sup.instances["later"].status == "ok")
        it.it.config.remove_instance("later")
        instance, = (await it.good("GET", "/api/state"))["instances"]
        assert instance["status"] == "ok" and "removed" in instance["problem"]
        await it.good("DELETE", "/api/instances/later")
        assert not it.it.sup.instances

    panel(test)


def test_an_instance_is_never_missing_while_it_changes(panel, monkeypatch):
    async def test(it):
        await it.sign_in()
        SHELVES["one"] = OnShelf("a")
        await it.good("POST", "/api/instances", {"connector": "keyed", "id": "one", "settings": {"key": "abcdefg"}})
        await until(lambda: it.it.sup.instances["one"].status == "ok")
        item = await it.it.first()
        change = asyncio.create_task(it.good("PUT", "/api/instances/one", {"settings": {"size": 6}}))
        seen = set()
        while not change.done():
            status, _, body = await it.it.ask(f"/api/v1/items/{item}/metadata")
            seen.add((status, body.get("type")))
        assert seen <= {(200, None), (502, "urn:icetune:problem:source-failed")}, seen

    panel(test)


@pytest.mark.parametrize("fails", ["COMMIT", "INSERT"])
def test_a_failed_change_leaves_no_transaction_open(tmp_path, fails):
    """The client API uses the same connection, and would write into it without ever keeping anything."""
    class Full:
        def __init__(self, db):
            self.db, self.broken = db, False

        def execute(self, sql, *args):
            if self.broken and sql.startswith(fails):
                raise sqlite3.OperationalError("database or disk is full")
            return self.db.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self.db, name)

    config = Config(tmp_path)
    admins = Admins(config)
    code = admins.new_code(TERMINAL)
    admins.db = Full(config.db)
    admins.db.broken = True
    with pytest.raises(sqlite3.OperationalError):
        admins.sign_in(code, "Test")
    assert not config.db.in_transaction
    admins.db.broken = False
    assert admins.sign_in(code, "Test")  # and the code isn't used up
    config.close()


def test_the_log_stays_small(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "LOG_LINES", 5)
    config = Config(tmp_path)
    admins = Admins(config)
    for n in range(9):
        admins.note(TERMINAL, f"n{n}", "x" * 500)
    log = admins.log()
    assert [line["what"] for line in log] == ["n8", "n7", "n6", "n5", "n4"] and len(log[0]["about"]) == 200
    config.close()


def test_tries_push_nothing_out_of_the_log(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "LOG_LINES", 5)
    config = Config(tmp_path)
    admins = Admins(config)
    for n in range(4):
        admins.note(TERMINAL, f"n{n}")
    for _ in range(50):
        admins.note_again("one", "tried", "feed")
    assert [(line["what"], line["about"]) for line in admins.log()] == [
        ("tried", "feed, 50 times"), ("n3", ""), ("n2", ""), ("n1", ""), ("n0", "")]
    config.close()


@pytest.mark.parametrize("agent, name", [
    ("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0", "Firefox on Linux"),
    ("Mozilla/5.0 (Linux; Android 15) AppleWebKit/537.36 Chrome/150.0 Mobile Safari/537.36", "Chrome on Android"),
    ("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/150.0 Safari/537.36 Edg/150.0", "Edge on Windows"),
    ("curl/8", "curl/8"), ("", "unknown browser")])
def test_browsers_have_readable_names(agent, name):
    assert server.browser_name(agent) == name


def test_the_page_loads_nothing_from_elsewhere():
    for file, _ in server.PAGE.values():
        text = (server.WEB / file).read_text()
        assert not re.search(r"https?://|//[a-z]+\.|@import|innerHTML|insertAdjacentHTML|eval\(", text), file


def test_no_password_on_the_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("ICETUNE_DATA", str(tmp_path))
    monkeypatch.setattr(command, "built_in", lambda: {"feed": FEED})
    add = ["instance", "add", "one", "feed", "--set"]
    with pytest.raises(SystemExit, match="server: this address may hold") as caught:
        command.main([*add, "server=https://a.example.org/?token=t0ken-value"])
    assert "t0ken-value" not in str(caught.value)
    command.main([*add, "server=https://a.example.org/list.m3u"])  # control
    config = Config(tmp_path)
    assert [i.settings for i in config.instances()] == [{"server": "https://a.example.org/list.m3u"}]
    config.close()
