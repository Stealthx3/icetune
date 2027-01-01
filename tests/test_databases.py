# SPDX-License-Identifier: GPL-3.0-or-later
"""The databases work outside the event loop: a slow disk, or the terminal's lock on a file, holds up only whoever needs
the answer."""
import asyncio
import contextlib
import os
import signal
import sqlite3
import threading
import time

import pytest
from aiohttp import ClientError
from test_admin import moved, panel  # noqa: F401
from test_api import lab, until  # noqa: F401

from icetune import __main__ as command
from icetune import sdk
from icetune.api import server, store, streams
from icetune.api.store import Config, Register


@contextlib.contextmanager
def locked(path):
    """Another process, such as a command in the terminal, is writing."""
    db = sqlite3.connect(path, autocommit=True)
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        db.execute("ROLLBACK")
        db.close()


@contextlib.asynccontextmanager
async def stuck(kept):
    """The disk doesn't answer: one job takes until the end of this."""
    gate = threading.Event()
    job = asyncio.create_task(kept.ask(gate.wait))
    await asyncio.sleep(0.05)
    try:
        yield
    finally:
        gate.set()
        await job


async def radio(it):
    """The address of a live stream."""
    shelf = await it.shelf("one", "a")
    shelf.streams["a"] = sdk.Stream(sdk.Held(), sdk.Format("mp3", "mpeg"), live=True)
    return (await it.good(f"/api/v1/items/{await it.first()}/resolve", "POST"))["url"]


async def ends(response):
    with pytest.raises(ClientError):
        async with asyncio.timeout(5):
            await response.content.read()


# Nobody else waits


def test_a_locked_file_holds_up_only_who_needs_it(lab):  # noqa: F811
    async def test(it):
        async with it.http.get(await radio(it)) as response:
            await response.content.readexactly(1000)
            with locked(it.folder / "register.db"):
                search = asyncio.create_task(it.good("/api/v1/search?q=x"))
                began = time.monotonic()
                while time.monotonic() - began < 1:
                    asked = time.monotonic()
                    assert (await it.ask("/health"))[0] == 200 and await it.good("/api/v1/me")
                    await response.content.readexactly(1000)
                    assert time.monotonic() - asked < 0.5
                assert not search.done()
            assert (await search)["items"]

    lab(test)


def test_health_answers_without_the_database(lab, monkeypatch):  # noqa: F811
    monkeypatch.setattr(server, "HEALTH", 0.1)

    async def test(it):
        async with stuck(it.config):
            status, _, body = await it.ask("/health")
            assert status == 200 and "checks" not in body  # the token can't be looked up, so it counts as none

    lab(test)


# Streams


def test_sound_goes_on_while_the_disk_is_slow(lab, monkeypatch):  # noqa: F811
    monkeypatch.setattr(streams, "CHECK", 0.05)
    monkeypatch.setattr(streams, "PATIENCE", 0.1)
    monkeypatch.setattr(streams, "OLD", 1.5)

    async def test(it):
        url = await radio(it)
        async with it.http.get(url) as response:
            async with stuck(it.config):
                began = time.monotonic()
                while time.monotonic() - began < 0.8:
                    await response.content.readexactly(1000)
                async with it.http.get(url) as another:  # a player that seeks, or goes on after a pause
                    assert another.status == 200
                await ends(response)  # but not for ever
                assert 1 < time.monotonic() - began < 4
                assert await it.problem(url, token="") == "source-failed"  # not "ended": nobody knows that
        assert (await it.ask(url, "HEAD", token=""))[0] == 200  # and afterwards it goes on

    lab(test)


def test_a_client_removed_on_the_panel_falls_silent_at_once(panel, monkeypatch):  # noqa: F811
    monkeypatch.setattr(streams, "CHECK", 60)  # so nothing else ends the stream

    async def test(it):
        url = await radio(it.it)
        await it.sign_in()
        async with it.it.http.get(url) as response:
            await response.content.readexactly(1000)
            await it.good("DELETE", f"/api/clients/{it.it.client.id}")
            began = time.monotonic()
            await ends(response)
            assert time.monotonic() - began < 1
        assert await it.it.problem(url, token="") == "stream-ended"

    panel(test)


# Jobs


def test_a_cancelled_job(tmp_path):
    async def test():
        register, done = Register(tmp_path), []
        async with stuck(register):
            waiting = asyncio.create_task(register.ask(done.append, "never"))
            await asyncio.sleep(0.05)
            waiting.cancel()
        gate = threading.Event()

        def begun():
            gate.wait()
            done.append("whole")

        running = asyncio.create_task(register.ask(begun))
        await asyncio.sleep(0.05)
        running.cancel()
        gate.set()
        assert await register.ask(lambda: list(done)) == ["whole"]
        with pytest.raises(ZeroDivisionError):
            await register.ask(lambda: 1 / 0)
        assert await register.ask(lambda: 5) == 5  # an error ends only its own job
        register.close()

    asyncio.run(test())


def test_closing_waits_but_not_for_ever(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(store, "CLOSE", 0.3)

    def write(register, then):
        with store.at_once(register.db):
            register.db.execute("INSERT INTO art VALUES ('a', 'b', 'c', 'd')")
            then(register)

    def endless(register):
        register.db.execute("WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT max(i) FROM n")

    async def test(then):
        register = Register(tmp_path)
        job = asyncio.create_task(register.ask(write, register, then))
        waiting = asyncio.create_task(register.ask(lambda: None))
        await asyncio.sleep(0.05)
        began = time.monotonic()
        register.close()
        took = time.monotonic() - began
        said = await asyncio.gather(job, waiting, return_exceptions=True)
        register = Register(tmp_path)
        found = register.art("a")
        register.db.execute("DELETE FROM art")
        register.close()
        return took, found, said

    took, found, _ = asyncio.run(test(endless))  # it is broken off, and undone
    assert 0.3 <= took < 2 and not found
    took, found, _ = asyncio.run(test(lambda _: time.sleep(0.2)))  # control: what ends in time is kept
    assert took < 0.3 and found == ("b", "c", "d")

    async def hopeless():
        register, gate = Register(tmp_path), threading.Event()
        job = asyncio.create_task(register.ask(gate.wait))
        await asyncio.sleep(0.05)
        began = time.monotonic()
        register.close()
        assert time.monotonic() - began < 2 and "still busy" in caplog.text
        gate.set()
        await job

    asyncio.run(hopeless())


def test_icetune_ends_in_time_with_a_disk_that_does_not_answer(tmp_path, monkeypatch):
    """Docker waits 10 seconds and then kills."""
    files, gate = [], threading.Event()

    def kept(kind):
        def make(*args):
            files.append(kind(*args))
            return files[-1]

        return make

    monkeypatch.setattr(command, "Config", kept(Config))
    monkeypatch.setattr(command, "Register", kept(Register))

    async def main():
        ready = asyncio.get_running_loop().create_future()
        serving = asyncio.create_task(command.serve(
            tmp_path, tmp_path, "127.0.0.1", 0, str(tmp_path / "none.sock"), ready, admin_port=0, env={}))
        await ready
        jobs = [asyncio.create_task(file.ask(gate.wait)) for file in files]
        await asyncio.sleep(0.05)
        began = time.monotonic()
        os.kill(os.getpid(), signal.SIGTERM)
        await serving
        assert len(files) == 2 and time.monotonic() - began < 9
        gate.set()
        await asyncio.gather(*jobs)

    asyncio.run(main())


# The panel


def test_a_change_is_made_whole_or_not_at_all(panel, monkeypatch):  # noqa: F811
    """A connector's settings are in the database and in the running instance. A request that ends in between mustn't
    leave them different."""
    async def test(it):
        gate, done = asyncio.Event(), []

        async def change():
            await gate.wait()
            done.append("whole")

        request = asyncio.create_task(it.panel.whole(change()))
        await asyncio.sleep(0.05)
        request.cancel()
        await asyncio.gather(request, return_exceptions=True)
        gate.set()
        await until(lambda: done)

    panel(test)


def test_a_change_on_the_panel_that_waits_stops_no_sound(panel):  # noqa: F811
    """Only requests with a token wait with it: they need the same file."""
    async def test(it):
        url = await radio(it.it)
        await it.sign_in()
        async with it.it.http.get(url) as response:
            with locked(it.it.folder / "config.db"):
                late = asyncio.create_task(it.ask("POST", "/api/codes", {}))
                began = time.monotonic()
                while time.monotonic() - began < 1.5:
                    asked = time.monotonic()
                    await response.content.readexactly(1000)
                    assert (await it.it.ask("/health", token=""))[0] == 200 and time.monotonic() - asked < 0.5
                assert not late.done()
            assert (await late)[0] == 200

    panel(test)
