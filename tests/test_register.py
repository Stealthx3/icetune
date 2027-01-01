# SPDX-License-Identifier: GPL-3.0-or-later
"""How the register stays small, what happens to an instance id that is used again, and the step to tables version 3."""
import asyncio
import json
import os
import re
import shutil
import sqlite3
import time
from collections import namedtuple

import pytest
from test_admin import moved, panel  # noqa: F401
from test_api import SHELVES, OnShelf, entry, lab, until  # noqa: F401

from icetune import __main__ as command
from icetune import sdk
from icetune.admin.store import TERMINAL, Admins
from icetune.api import store
from icetune.api.store import Config, DataError, Register


def seen(*keys, art=None):
    return [(key, entry(key), art and f"{key}.png") for key in keys]


def rows(register, table="items"):
    return register.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def entries(register):
    return dict(register.db.execute("SELECT instance, sum(entries) FROM sizes GROUP BY instance"))


def tidy(register):
    """Makes room, and returns in how many pieces."""
    pieces = 0
    while register.make_room():
        pieces += 1
    return pieces


# The size


@pytest.fixture
def small(tmp_path, monkeypatch):
    for name, value in (("MAX_ENTRIES", 100), ("SLACK", 20), ("PIECE", 10)):
        monkeypatch.setattr(store, name, value)
    register = Register(tmp_path)
    yield register
    register.close()


def test_the_longest_unseen_go_first_and_from_who_has_most(small, monkeypatch):
    few = [k.id for k in small.remember("few", seen(*"abcdefghij", art=True), "feed")]
    many = [k.id for k in small.remember("many", seen(*(f"k{n}" for n in range(90)), art=True), "feed")]
    assert not small.over()
    monkeypatch.setattr(store, "day", lambda: 99_999)
    small.remember("many", seen(*(f"k{n}" for n in range(30)), art=True), "feed")  # seen again later
    more = [k.id for k in small.remember("many", seen("x", "y"), "feed")]
    assert small.over() and tidy(small) == 1
    assert all(small.items(few)) and all(small.items(more)) and all(small.items(many[:30]))
    assert [n for n, known in enumerate(small.items(many)) if not known] == [30, 31, 32]
    assert rows(small, "art") == 97  # its pictures went, too
    assert not small.over() and not small.full


def test_what_apps_use_stays(small):
    ids = [k.id for k in small.remember("one", seen(*(f"k{n}" for n in range(100))), "feed")]
    for id in ids[:78]:
        assert small.open(id).id == id
    small.join(ids[78], ids[79])
    small.remember("one", seen(*(f"new{n}" for n in range(20))), "feed")
    tidy(small)
    assert all(small.items(ids[:80])) and not any(small.items(ids[80:]))


def test_a_register_full_of_what_apps_use(small):
    ids = [k.id for k in small.remember("one", seen(*(f"k{n}" for n in range(120))), "feed")]
    for id in ids:
        small.open(id)
    assert tidy(small) == 0 and small.full
    old, new = small.remember("one", seen("k0", "new"), "feed")
    assert old.id == ids[0] and new is None  # nothing that is there is lost, and nothing new comes in
    assert rows(small) == 120


def test_nearly_full_of_what_apps_use(small):
    """What comes in then must not leave again at once: apps would get ids that lead nowhere."""
    ids = [k.id for k in small.remember("one", seen(*(f"k{n}" for n in range(94))), "feed")]
    for id in ids:
        small.open(id)
    assert not small.full
    for page in range(10):
        new = [k.id for k in small.remember("one", seen(*(f"{page}-{n}" for n in range(3))), "feed")]
        tidy(small)
        assert all(small.items(new)) and rows(small) <= 100
    small.open(new[0])
    assert small.full and small.remember("one", seen("more"), "feed") == [None]
    assert all(small.items(new))


def test_a_full_register_knows_it_from_the_start(small, tmp_path):
    for known in small.remember("one", seen(*(f"k{n}" for n in range(96))), "feed"):
        small.open(known.id)
    again = Register(tmp_path)
    assert again.full
    again.close()


def test_what_is_used_does_not_cost_a_source_its_new_entries(small):
    for known in small.remember("used", seen(*(f"k{n}" for n in range(60))), "feed"):
        small.open(known.id)
    fresh = [k.id for k in small.remember("used", seen(*"abcde"), "feed")]
    small.remember("other", seen(*(f"k{n}" for n in range(40))), "feed")
    tidy(small)
    assert all(small.items(fresh)) and rows(small) == 99


def test_few_large_entries_make_room_before_many_small_ones(tmp_path, monkeypatch):
    for name, value in (("MAX_BYTES", 1_000_000), ("PIECE", 10)):
        monkeypatch.setattr(store, name, value)
    register = Register(tmp_path)
    small = [k.id for k in register.remember("small", seen(*(f"k{n}" for n in range(400))), "feed")]
    for n in range(10):
        register.remember("large", [(f"{n}-{m}", entry("x" * 500) | {"subtitle": "y" * 20_000}, None)
                                    for m in range(5)], "feed")
        tidy(register)
    assert all(register.items(small)) and 0 < rows(register) - 400 < 50 and not register.full
    register.close()


def test_the_sizes_are_right(small):
    """They are counted as entries come and go."""
    def check():
        assert small.db.execute("SELECT instance, kept, entries, bytes FROM sizes WHERE entries ORDER BY 1, 2"
                                ).fetchall() == small.db.execute("SELECT instance, kept, count(*), sum(size) "
                                                                 "FROM items GROUP BY 1, 2 ORDER BY 1, 2").fetchall()

    ids = [k.id for k in small.remember("one", seen(*(f"k{n}" for n in range(70)), art=True), "feed")]
    small.remember("two", seen(*(f"k{n}" for n in range(45))), "feed")
    check()
    small.open(ids[3])
    small.join(ids[5], ids[6])
    small.remember("one", [(key, item | {"subtitle": "longer"}, art) for key, item, art in seen("k3", "k9")], "feed")
    check()
    tidy(small)
    check()


def test_wrong_sizes_do_not_keep_it_busy_for_ever(small):
    small.db.execute("INSERT INTO sizes VALUES ('ghost', 0, 1000, 1000)")
    assert small.over() and not small.make_room()


def test_its_bytes_have_a_limit_too(tmp_path, monkeypatch):
    """Otherwise a connector could fill the disk with few entries."""
    monkeypatch.setattr(store, "MAX_BYTES", 400_000)
    monkeypatch.setattr(store, "PIECE", 10)
    register = Register(tmp_path)
    for n in range(20):
        register.remember("one", [(f"{n}-{m}", entry("x" * 500) | {"subtitle": "y" * 500}, None) for m in range(50)])
        tidy(register)
    assert 100 < rows(register) < 400 and register.bytes() <= 400_000 and not register.full
    register.close()


def test_pictures_that_change_leave_nothing_behind(small):
    for n in range(50):
        small.remember("one", [("k", entry("k"), f"{n}.png")], "feed")
    assert rows(small, "art") == 1


def test_an_unchanged_page_writes_once_a_day(small, monkeypatch):
    small.remember("one", seen("a", "b"), "feed")
    before = small.db.total_changes
    small.remember("one", seen("a", "b"), "feed")
    assert small.db.total_changes == before
    monkeypatch.setattr(store, "day", lambda: 99_999)
    small.remember("one", seen("a", "b"), "feed")
    assert small.db.total_changes == before + 2


def test_making_room_holds_nobody_up(lab, monkeypatch):  # noqa: F811
    """With a stream, a search and a full register at the same time."""
    async def test(it):
        shelf = await it.shelf("one", *(f"t{n}" for n in range(50)))
        shelf.streams["t0"] = sdk.Stream(sdk.Held(), sdk.Format("mp3", "mpeg"), live=True)
        url = (await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST"))["url"]
        for part in range(60):
            it.register.remember("old", seen(*(f"{part}-{n}" for n in range(500))), "feed")
        for name, value in (("MAX_ENTRIES", 5_000), ("SLACK", 30_000), ("PIECE", 500)):
            monkeypatch.setattr(store, name, value)
        slowest = 0
        async with it.http.get(url) as response:
            while await it.register.ask(it.register.over):
                began = time.monotonic()
                assert len((await it.good("/api/v1/search?q=x"))["items"]) == 50
                await response.content.readexactly(1000)
                slowest = max(slowest, time.monotonic() - began)
        assert 0 < slowest < 1 and await it.register.ask(rows, it.register) < 5_100

    lab(test)


def test_a_list_that_lost_entries_is_partial(lab):  # noqa: F811
    async def test(it):
        await it.shelf("one", "a", "b")
        await it.shelf("two", "c", "d")
        page = await it.good("/api/v1/search?q=x&limit=2")
        assert [i["title"] for i in page["items"]] == ["a", "c"] and not page["partial"]
        it.register.db.execute("DELETE FROM items WHERE key = 'b'")  # the list holds b and d for its next page
        page = await it.good(f"/api/v1/search?q=x&limit=2&cursor={page['next']}")
        assert [i["title"] for i in page["items"]] == ["d"]
        assert page["partial"] and [e["instance"] for e in page["errors"]] == ["one"]

    lab(test)


def test_a_list_that_lost_all_its_entries_starts_again(lab):  # noqa: F811
    async def test(it):
        await it.shelf("one", "a", "b")
        await it.shelf("two", "c", "d")
        page = await it.good("/api/v1/search?q=x&limit=2")  # the list holds b and d for its next page
        it.register.db.execute("DELETE FROM items")
        assert await it.problem(f"/api/v1/search?q=x&limit=2&cursor={page['next']}") == "cursor-expired"

    lab(test)


def test_while_room_is_made_an_app_waits(lab, monkeypatch):  # noqa: F811
    for name, value in (("MAX_ENTRIES", 2), ("SLACK", 0)):
        monkeypatch.setattr(store, name, value)

    async def test(it):
        await it.shelf("one", "a", "b")
        monkeypatch.setattr(Register, "make_room", lambda self: False)
        await it.good("/api/v1/search?q=x")
        SHELVES["one"].items = OnShelf("c").items
        status, headers, body = await it.ask("/api/v1/search?q=x")
        assert status == 429 and body["type"].endswith("rate-limited") and headers["Retry-After"]

    lab(test)


def test_looking_into_an_item_keeps_it_only_with_an_answer(lab):  # noqa: F811
    async def test(it):
        shelf = await it.shelf("one", "a")
        shelf.items = {"a": sdk.Item("a", "folder", "a", browsable=True)}
        id = await it.first()

        def kept():
            return it.register.db.execute("SELECT kept FROM items WHERE id = ?", (id,)).fetchone()[0]

        shelf.acts = {"browse": sdk.ConnectorError("no")}
        assert await it.problem(f"/api/v1/browse?parent={id}") == "source-failed" and not kept()
        shelf.acts = {}
        await it.good(f"/api/v1/browse?parent={id}")
        assert kept()

    lab(test)


def test_a_full_register_shows(panel, monkeypatch):  # noqa: F811
    for name, value in (("MAX_ENTRIES", 2), ("SLACK", 0)):
        monkeypatch.setattr(store, name, value)

    async def test(it):
        shelf = await it.it.shelf("one", "a", "b")
        await it.sign_in()
        one, two = (await it.it.good("/api/v1/search?q=x"))["items"]
        await it.it.good(f"/api/v1/items/{one['id']}")
        assert (await it.good("GET", "/api/state"))["register"] is None
        await it.it.good(f"/api/v1/items/{two['id']}")
        assert "full" in (await it.good("GET", "/api/state"))["register"]
        shelf.items = OnShelf("a", "b", "c").items
        page = await it.it.good("/api/v1/search?q=x")
        assert [i["title"] for i in page["items"]] == ["a", "b"] and page["partial"]
        assert page["errors"][0]["problem"]["type"].endswith("register-full")
        shelf.items = OnShelf("c").items
        status, _, body = await it.it.ask("/api/v1/search?q=x")  # an empty list would look like "nothing found"
        assert status == 507 and body["type"].endswith("register-full")

    panel(test)


def test_one_source_without_room_doesn_t_hide_the_others(lab, monkeypatch):  # noqa: F811
    for name, value in (("MAX_ENTRIES", 2), ("SLACK", 0)):
        monkeypatch.setattr(store, name, value)

    async def test(it):
        two = await it.shelf("two", "c", "d")
        for item in (await it.good("/api/v1/browse"))["items"]:
            await it.good(f"/api/v1/items/{item['id']}")
        two = it.sup.instances.pop("two")
        one = await it.shelf("one", "x", "y", "z")
        it.sup.instances["two"] = two  # comes after the one without room
        page = await it.good("/api/v1/browse?limit=2")  # its first page is full of new entries
        assert [i["title"] for i in page["items"]] == ["c", "d"] and page["partial"] and page["next"] is None
        assert [(e["instance"], e["problem"]["type"].rpartition(":")[2]) for e in page["errors"]] == [
            ("one", "register-full")]
        page = await it.good("/api/v1/browse?limit=1")
        assert [i["title"] for i in page["items"]] == ["c"]
        page = await it.good(f"/api/v1/browse?limit=1&cursor={page['next']}")
        assert [i["title"] for i in page["items"]] == ["d"] and page["errors"][0]["instance"] == "one"
        assert await it.problem("/api/v1/browse?instance=one&limit=2") == "register-full"
        # Here the room ends within the list: its known entries stay, and the others come after them.
        one.items = OnShelf("x").items
        SHELVES["two"].items = {}
        assert await it.problem("/api/v1/browse") == "register-full"

    lab(test)


def test_the_size_of_a_register(tmp_path, capsys):
    """Ordinary entries, for the numbers in docs/ITEMS.md."""
    register, began = Register(tmp_path), time.monotonic()
    for part in range(500):
        register.remember("one", [(f"album-{part}/track-{n}.flac", entry(f"A title of usual length {n}") | {
            "artists": [{"name": "An artist"}], "album": f"An album {part}", "album_artists": [{"name": "An artist"}],
            "track_number": n, "disc_number": 1, "year": 2026, "duration": 200.5, "isrcs": ["ZZZ992601001"],
        }, f"album-{part}/cover.jpg") for n in range(200)], "feed")
    filled = time.monotonic() - began
    each = register.bytes() / rows(register)
    capsys_limit, store.MAX_ENTRIES = store.MAX_ENTRIES, 50_000
    began = time.monotonic()
    register.make_room()
    piece, store.MAX_ENTRIES = time.monotonic() - began, capsys_limit
    with capsys.disabled():
        print(f"\nregister: {each:.0f} bytes an entry, {filled / 500 * 1000:.1f} ms a page, "
              f"{piece * 1000:.1f} ms a piece")
    assert each * store.MAX_ENTRIES < 1.3 * store.MAX_BYTES and piece < 0.5
    register.close()


# An id used again


def test_ids_lead_to_their_own_connector_only(tmp_path):
    register = Register(tmp_path)
    a, = register.remember("radio", [("5", entry("A"), "a.png")], "feed")
    b, = register.remember("radio", [("5", entry("B"), "a.png")], "shelf")
    assert a.id != b.id and a.item["art"] != b.item["art"]
    assert register.item(a.id).item["title"] == "A" and register.item(a.id).sources[0].connector == "feed"
    again, = register.remember("radio", [("5", entry("A2"), "a.png")], "feed")
    assert again.id == a.id  # the first connector is back
    register.close()


def test_an_id_used_for_another_connector(lab):  # noqa: F811
    async def test(it):
        await it.shelf("radio", "a", "b")
        first, _ = (await it.good("/api/v1/search?q=x"))["items"]
        begun = (await it.good("/api/v1/search?q=x&limit=1"))["next"]
        await it.sup.remove("radio")
        it.sup.add_unable("radio", "another", None, "Radio", "no such connector")
        path = f"/api/v1/items/{first['id']}"
        assert (await it.good(path))["sources"] == []
        assert await it.problem(f"{path}/metadata") == "no-source"
        assert await it.problem(f"{path}/resolve", "POST") == "no-source"
        # Its place in the list was the other connector's, and means nothing to this one
        assert await it.problem(f"/api/v1/search?q=x&limit=1&cursor={begun}") == "source-failed"
        await it.sup.remove("radio")
        await it.shelf("radio", "a", "b")  # the same connector again
        assert [s["instance"] for s in (await it.good(path))["sources"]] == ["radio"]

    lab(test)


def test_the_panel_asks_about_an_id_used_before(panel):  # noqa: F811
    async def test(it):
        SHELVES["one"], SHELVES["one-2"] = OnShelf("a"), OnShelf("a")
        await it.sign_in()
        add = {"connector": "feed", "id": "one", "settings": {}}
        await it.good("POST", "/api/instances", add)
        await until(lambda: it.it.sup.instances["one"].status == "ok")
        old = await it.it.first()
        await it.good("DELETE", "/api/instances/one")
        status, said = await it.ask("POST", "/api/instances", add)
        assert status == 409 and said["before"] == {"free": "one-2"} and "used before" in said["error"]
        assert not it.it.config.instances()
        await it.good("POST", "/api/instances", add | {"id": "one-2"})  # the new id instead
        await until(lambda: it.it.sup.instances["one-2"].status == "ok")
        assert await it.it.first() != old
        await it.good("POST", "/api/instances", add | {"again": True})
        await until(lambda: it.it.sup.instances["one"].status == "ok")
        assert [s["instance"] for s in (await it.it.good(f"/api/v1/items/{old}"))["sources"]] == ["one"]
        await it.good("DELETE", "/api/instances/one")
        await it.good("POST", "/api/instances", {"connector": "quiet", "id": "one", "settings": {}})  # another one

    panel(test)


def test_the_terminal_says_so_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ICETUNE_DATA", str(tmp_path))
    add = ["instance", "add", "files", "fixture", "--set", "path=x"]
    command.main(add)
    assert "used before" not in capsys.readouterr().out
    command.main(["instance", "remove", "files"])
    command.main(add)
    assert "used before" in capsys.readouterr().out


# Tables version 3


def version_2(folder):
    """Both files as IceTune wrote them before, with one item."""
    db = sqlite3.connect(folder / "register.db", autocommit=True)
    db.executescript("""
        PRAGMA journal_mode = WAL;
        CREATE TABLE items (id TEXT PRIMARY KEY, instance TEXT NOT NULL, key TEXT NOT NULL, item TEXT NOT NULL,
                            gone INTEGER NOT NULL DEFAULT 0, cluster TEXT NOT NULL DEFAULT '') STRICT;
        CREATE INDEX items_cluster ON items (cluster);
        CREATE TABLE splits (id TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY (id, part)) STRICT;
        CREATE TABLE art (id TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL) STRICT;
        PRAGMA user_version = 2;""")
    for name in ("files", "removed"):
        db.execute("INSERT INTO items VALUES (?, ?, 'key', ?, 0, ?)", (
            f"id-{name}", name, json.dumps(entry(name) | {"art": f"art-{name}"}), f"id-{name}"))
        db.execute("INSERT INTO art VALUES (?, ?, 'a.png')", (f"art-{name}", name))
    db.close()
    db = sqlite3.connect(folder / "config.db", autocommit=True)
    db.executescript("""
        PRAGMA journal_mode = WAL;
        CREATE TABLE clients (id TEXT PRIMARY KEY, name TEXT NOT NULL, digest BLOB NOT NULL UNIQUE,
                              scopes TEXT NOT NULL) STRICT;
        CREATE TABLE instances (position INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, connector TEXT NOT NULL,
                                name TEXT, settings TEXT NOT NULL) STRICT;
        INSERT INTO instances (id, connector, settings) VALUES ('files', 'fixture', '{}');
        PRAGMA user_version = 2;""")
    db.close()


def version(path):
    db = sqlite3.connect(path)
    try:
        return db.execute("PRAGMA user_version").fetchone()[0], db.execute(
            "SELECT group_concat(sql) FROM sqlite_schema").fetchone()[0]
    finally:
        db.close()


def opened(folder):
    return asyncio.run(asyncio.wait_for(command.open_data(folder, asyncio.Event()), 8))  # it would try for ever


def test_to_version_3(tmp_path):
    version_2(tmp_path)
    before = {name: version(tmp_path / name) for name in ("config.db", "register.db")}
    config, register = opened(tmp_path)
    assert register.item("id-files").sources[0].connector == "fixture"  # the id stays
    assert register.item("id-removed").sources[0].connector == ""  # whose it was, nobody knows any more
    assert register.art("art-files") == ("files", "a.png", "fixture")
    assert entries(register) == {"files": 1, "removed": 1}
    config.close()
    register.close()
    for name, was in before.items():
        copy = tmp_path / f"{name}.version-2"
        assert version(tmp_path / name)[0] == 3 and version(copy) == was and copy.stat().st_mode & 0o077 == 0
    config, register = opened(tmp_path)  # control: once only
    assert register.item("id-files")
    config.close()
    register.close()
    assert not list(tmp_path.glob("*.new*"))


@pytest.mark.parametrize("why", ["nearly full", "can't be written"])
def test_without_a_copy_nothing_is_changed(tmp_path, monkeypatch, why):
    version_2(tmp_path)
    with monkeypatch.context() as patched:
        if why == "nearly full":
            usage = namedtuple("usage", "total used free")
            patched.setattr(shutil, "disk_usage", lambda _: usage(10**9, 10**9 - 1000, 1000))
        else:
            (tmp_path / "register.db.version-2.new").mkdir()
        before = version(tmp_path / "register.db")
        with pytest.raises(DataError, match="(?s)copy.*Not changed: .*register.db") as caught:
            Register(tmp_path)
        assert "register.db" in str(caught.value) and version(tmp_path / "register.db") == before
        assert not (tmp_path / "register.db.version-2").exists()
    shutil.rmtree(tmp_path / "register.db.version-2.new", ignore_errors=True)
    Register(tmp_path).close()  # goes on once that is put right
    assert version(tmp_path / "register.db")[0] == 3


def test_a_failed_change_keeps_its_copy_for_the_next_try(tmp_path, monkeypatch, caplog):
    """A large register would otherwise be copied again every ten seconds. And the log says what goes on."""
    caplog.set_level("INFO")
    monkeypatch.setattr(store, "EVERY", 0.05)
    version_2(tmp_path)
    run = store.run

    def full(db, script):
        time.sleep(0.2)
        raise sqlite3.OperationalError("database or disk is full")

    copy = tmp_path / "register.db.version-2"
    monkeypatch.setattr(store, "run", full)
    with pytest.raises(DataError, match="full"):
        Register(tmp_path)
    assert "register.db changes for this version" in caplog.text and "adding columns to register.db" in caplog.text
    first = copy.stat()
    with pytest.raises(DataError, match="full"):
        Register(tmp_path)
    assert (copy.stat().st_ino, copy.stat().st_mtime_ns) == (first.st_ino, first.st_mtime_ns)
    monkeypatch.setattr(store, "run", run)
    db = sqlite3.connect(tmp_path / "register.db", autocommit=True)
    db.execute("DELETE FROM items WHERE instance = 'removed'")  # an older IceTune ran meanwhile
    db.close()
    register = Register(tmp_path)
    assert copy.stat().st_ino != first.st_ino and entries(register) == {"files": 1}
    assert "register.db is ready" in caplog.text
    register.close()


@pytest.mark.parametrize("why", ["nearly full", "can't be written"])
def test_both_are_copied_before_either_changes(tmp_path, monkeypatch, why):
    """Otherwise an older IceTune could read neither the new config.db nor a copy of the register."""
    version_2(tmp_path)
    before = {name: version(tmp_path / name) for name in ("config.db", "register.db")}
    with monkeypatch.context() as patched:
        if why == "nearly full":  # enough for config.db alone
            usage = namedtuple("usage", "total used free")
            free = 4 * (tmp_path / "config.db").stat().st_size
            patched.setattr(shutil, "disk_usage", lambda _: usage(10**9, 10**9 - free, free))
        else:
            (tmp_path / "register.db.version-2.new").mkdir()
        with pytest.raises(DataError, match="(?s)Not changed: config.db, register.db") as caught:
            Config(tmp_path)  # also in the terminal
        if why == "nearly full":
            assert "needs" in str(caught.value) and "free" in str(caught.value)
            assert not list(tmp_path.glob("*version-2*"))
    assert {name: version(tmp_path / name) for name in before} == before


def test_a_start_between_the_two_changes_goes_on(tmp_path, monkeypatch):
    version_2(tmp_path)
    Config(tmp_path).close()  # and then the computer went off
    copies = {name: (tmp_path / f"{name}.version-2").stat().st_ino for name in ("config.db", "register.db")}
    assert version(tmp_path / "config.db")[0] == 3 and version(tmp_path / "register.db")[0] == 2
    config, register = opened(tmp_path)
    assert register.item("id-files").sources[0].connector == "fixture"
    assert copies == {name: (tmp_path / f"{name}.version-2").stat().st_ino for name in copies}
    assert version(tmp_path / "register.db")[0] == 3 and version(tmp_path / "register.db.version-2")[0] == 2
    config.close()
    register.close()


def test_a_broken_off_copy_does_not_count(tmp_path):
    version_2(tmp_path)
    (tmp_path / "register.db.version-2.new").write_bytes(b"half")
    config, register = opened(tmp_path)
    assert version(tmp_path / "register.db.version-2")[0] == 2 and not list(tmp_path.glob("*.new*"))
    config.close()
    register.close()


def test_what_a_broken_off_copy_left_makes_room_first(tmp_path, monkeypatch):
    """It can be as large as the register. On a tight disk every later try would fail because of it."""
    version_2(tmp_path)
    files = [tmp_path / name for name in ("config.db", "register.db")]
    room = store.ROOM * sum(path.stat().st_size for path in files)
    left = [tmp_path / f"register.db.version-2.new{more}" for more in ("", "-journal", "-wal")]
    for path in left:
        path.write_bytes(bytes(files[1].stat().st_size))
    usage = namedtuple("usage", "total used free")

    def disk(_):
        free = room - sum(path.stat().st_size for path in left if path.exists())
        return usage(10**9, 10**9 - free, free)

    monkeypatch.setattr(shutil, "disk_usage", disk)
    config, register = opened(tmp_path)
    assert not any(path.exists() for path in left)
    db = sqlite3.connect(tmp_path / "register.db.version-2")
    assert db.execute("SELECT count(*) FROM items").fetchone()[0] == 2
    db.close()
    config.close()
    register.close()


@pytest.mark.parametrize("link", ["symlink_to", "hardlink_to"])
def test_a_link_to_the_database_is_no_copy(tmp_path, link):
    version_2(tmp_path)
    getattr(tmp_path / "register.db.version-2", link)(tmp_path / "register.db")
    config, register = opened(tmp_path)
    assert version(tmp_path / "register.db.version-2")[0] == 2 and version(tmp_path / "register.db")[0] == 3
    config.close()
    register.close()


def test_files_that_somebody_else_holds(tmp_path, monkeypatch):
    version_2(tmp_path)
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda path, **more: connect(path, **more | {"timeout": 0.05}))
    other = connect(tmp_path / "config.db", autocommit=True)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(DataError, match="another process is using config.db. Not changed: config.db, register.db"):
        Config(tmp_path)
    other.close()


def test_a_change_that_fails_is_tried_less_and_less_often(tmp_path, monkeypatch, caplog):
    version_2(tmp_path)
    monkeypatch.setattr(command, "RETRY", 0.01)
    monkeypatch.setattr(command, "RETRY_MOST", 0.04)
    monkeypatch.setattr(store, "run", lambda db, script: db.execute("no such thing"))

    async def test():
        stop = asyncio.Event()
        opening = asyncio.create_task(command.open_data(tmp_path, stop))
        await until(lambda: caplog.text.count("Trying again") >= 4)
        stop.set()
        assert await opening is None

    asyncio.run(test())
    waits = [float(w) for w in re.findall(r"Trying again in ([\d.]+) seconds", caplog.text)]
    assert waits[:4] == [0.01, 0.02, 0.04, 0.04]


def test_a_new_file_needs_no_copy(tmp_path):
    Config(tmp_path).close()
    Register(tmp_path).close()
    assert not [name for name in os.listdir(tmp_path) if "version" in name]


def test_the_log_in_the_panel_survives_version_3(tmp_path):
    config = Config(tmp_path)
    Admins(config).note(TERMINAL, "before")
    config.db.execute("PRAGMA user_version = 2")
    config.close()
    config = Config(tmp_path)
    assert [line["what"] for line in Admins(config).log()] == ["before"]
    config.close()
