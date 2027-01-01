# SPDX-License-Identifier: GPL-3.0-or-later
"""The supervisor, the channel and the SDK together. Connectors run in a thread behind a stand-in for the launcher;
the isolation test runs them in the real runner."""
import asyncio
import importlib
import json
import logging
import os
import socket
import threading
import time

import pytest
import yaml
from lab_sdk_connectors import STOPPED, Odd

from icetune import manifest as manifests
from icetune.connectors.fixture import library
from icetune.runner import wire
from icetune.runtime import channel, supervisor
from icetune.runtime.channel import CallError
from icetune.runtime.supervisor import Supervisor
from icetune.sdk import serve

ODD = manifests.check({
    "manifest": 0, "id": "odd", "name": "Odd", "version": "1.0.0", "kind": "code", "entry": "lab:Odd", "api": "0.1",
    "capabilities": ["search", "resolve", "live"], "content": ["track"], "license": "MIT",
    "headers": ["X-Key"],
    "settings": [{"key": "token", "type": "secret", "label": "Token"}, {"key": "mode", "type": "string", "label": "M"}],
    "hosts": [{"host": "api.example.org", "purpose": "P"}],
    "open_hosts": {"from": ["content"], "schemes": ["https", "http"], "ports": "any", "purpose": "P"},
})


class FakeLauncher:
    """The launcher's protocol without processes: a connector is a thread, and can't be ended from outside."""

    def __init__(self, path, memory_mb=512):
        self.memory_mb, self.running, self.started = memory_mb, {}, []
        self.pause, self.stops = 0, []  # seconds before a start is answered; who had stopped by itself at each stop
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.server.bind(path)
        self.server.listen(1)
        self.conn = None
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                self.conn, _ = self.server.accept()
                while data := self.conn.recv(8192):
                    self.request(json.loads(data))
            except OSError:
                if self.server.fileno() < 0:
                    return

    def request(self, msg):
        answer, fds = {"id": msg["id"], "ok": True}, []
        if msg["op"] == "hello":
            answer |= {"protocol": 2, "slots": 32, "memory_mb": self.memory_mb}
        elif msg["op"] == "start":
            ours, theirs = socket.socketpair()
            self.started.append(msg)
            self.running[msg["instance"]] = theirs
            if not msg["instance"].startswith("deaf"):  # a deaf one doesn't care that its channel closes
                threading.Thread(target=self.connector, args=(msg, theirs), daemon=True).start()
            time.sleep(self.pause)
            answer["uid"], fds = 20000, [ours.detach()]
        else:
            self.stops.append(list(STOPPED))
            if self.running.pop(msg["instance"], None) is None:
                answer = {"id": msg["id"], "ok": False, "error": "not running"}
        socket.send_fds(self.conn, [json.dumps(answer).encode()], fds)
        for fd in fds:
            os.close(fd)

    def connector(self, msg, sock):
        try:
            start = wire.recv_message(sock)
        except EOFError:  # stopped while it was starting
            return
        cls = Odd
        if msg["entry"].startswith("icetune.connectors."):
            module, _, name = msg["entry"].partition(":")
            cls = getattr(importlib.import_module(module), name)
        serve.run(cls, sock, start)
        self.end(msg["instance"], sock, "exited")

    def end(self, instance, sock, reason):
        if self.running.get(instance) is sock:
            del self.running[instance]
            self.conn.send(json.dumps({"event": "ended", "instance": instance, "reason": reason}).encode())


async def until(check, seconds=10):
    async with asyncio.timeout(seconds):
        while not check():
            await asyncio.sleep(0.01)


@pytest.fixture
def quick(monkeypatch):
    """Waits short enough for a test; the real ones are checked on their own."""
    monkeypatch.setattr(supervisor, "delay", lambda attempt: 0.05 * attempt)
    monkeypatch.setattr(supervisor, "CALL_TIMEOUT", 1)
    monkeypatch.setattr(supervisor, "START_TIMEOUT", 1)
    monkeypatch.setattr(supervisor, "AUDIO_TIMEOUT", 1)
    monkeypatch.setattr(supervisor, "STOP_TIMEOUT", 0.5)


@pytest.fixture
def run(tmp_path, quick):
    """run(test): calls test(supervisor, launcher) on an event loop."""
    path = str(tmp_path / "control.sock")
    launcher = FakeLauncher(path)
    (tmp_path / "extensions").mkdir()

    def runner(test):
        async def main():
            async with asyncio.timeout(30), Supervisor(tmp_path / "extensions", path) as sup:
                await test(sup, launcher)

        asyncio.run(main())

    yield runner
    launcher.server.close()


async def odd(sup, name="odd", **values):
    instance = sup.add(name, ODD, {"token": "s3cret-token", **values})
    await until(lambda: instance.status == "ok")
    return instance


async def failure(awaitable):
    with pytest.raises(CallError) as caught:
        await awaitable
    return caught.value


# The fixture provider


def test_the_fixture_provider(run, tmp_path):
    known = library.write(tmp_path / "extensions/fixture/fixtures")

    async def test(sup, _):
        fixture = sup.add("fixture", supervisor.built_in()["fixture"])
        await until(lambda: fixture.status == "ok")
        top = await fixture.browse(None, 50)
        assert [i.title for i in top.items] == ["Albums", "Artists", "Stations"]
        albums = await fixture.browse("folder:albums", 2)
        rest = await fixture.browse("folder:albums", 2, albums.next)
        assert [i.title for i in albums.items + rest.items] == ["Test Tones", "Chords, Broken", "Naïve Números"]
        assert rest.next is None
        tracks = await fixture.browse(albums.items[0].key, 50)
        assert [i.title for i in tracks.items] == ["Concert Pitch", "Three Steps Up", "Three Steps Down"]
        found = await fixture.search("übung ärger", ["track"], 50)
        assert [i.title for i in found.items] == ["Übung Nº 1 – Ärger"]
        assert (await fixture.search("nothing like it", [], 50)).items == []

        key = found.items[0].key
        want = next(t for t in known["tracks"] if t["title"] == found.items[0].title)
        tags = await fixture.metadata(key)
        assert (tags.title, [a.name for a in tags.artists], tags.isrcs, tags.year) == (
            want["title"], [want["artist"]], [want["isrc"]], want["year"])
        assert (await fixture.item(key)).duration == want["duration"] == 3
        stream = await fixture.resolve(key)
        with open(fixture.folder.open(stream.source.path), "rb") as f:
            assert f.read(4) == b"RIFF"
        assert stream.format.codec == "pcm" and stream.format.lossless

        assert (await failure(fixture.item("track:none"))).kind == "not-found"
        assert (await failure(fixture.resolve("folder:albums"))).kind == "no-source"

        station = (await fixture.search("loop", ["station"], 1)).items[0]
        assert station.live and station.duration is None
        audio = fixture.listen(station.key)
        pieces = [await anext(audio) for _ in range(4)]
        await audio.aclose()
        assert pieces[0][:4] == b"RIFF" and len(pieces[0]) == 44 and len(pieces[1]) == 16000
        assert (await fixture.item(key)).title == want["title"]  # the channel is still in order

    run(test)


def test_the_fixture_manifest_is_the_contract_s_example():
    ours = (supervisor.BUILT_IN / "fixture/connector.yaml").read_text()
    with open("examples/connectors/fixture.connector.yaml") as f:
        assert yaml.safe_load(ours) == yaml.safe_load(f)


def test_the_fixture_files_are_always_the_same(tmp_path):
    for name in ("a", "b"):
        library.write(tmp_path / name)
    files = [p.relative_to(tmp_path / "a") for p in (tmp_path / "a").rglob("*") if p.is_file()]
    assert len(files) == 9
    assert all((tmp_path / "a" / f).read_bytes() == (tmp_path / "b" / f).read_bytes() for f in files)


# What a connector can do wrong


def test_errors_and_bad_answers_end_the_call_only(run):
    async def test(sup, launcher):
        it = await odd(sup)
        err = await failure(it.search("wait", [], 5))
        assert (err.kind, err.retry_after) == ("rate-limited", 12)
        assert "fault in the connector" in str(await failure(it.search("fault", [], 5)))
        assert "no answer within" in str(await failure(it.search("hang", [], 5)))
        assert "at most 5" in str(await failure(it.search("too many", [], 5)))
        assert (await it.search("wrong kind", [], 5)).items == []
        assert "can't be sent" in str(await failure(it.search("huge answer", [], 5)))
        assert (await failure(it.search("escape", [], 5))).kind == "not-found"
        assert (await it.search("dirty title", [], 5)).items[0].title == "a b c"
        assert "can't browse" in str(await failure(it.browse(None, 5)))
        assert (await it.search("fine", [], 5)).items[0].key == "one"
        assert len(launcher.started) == 1 and it.status == "ok"

    run(test)


@pytest.mark.parametrize("query", ["break the protocol", "too many questions"])
def test_breaking_the_protocol_ends_the_connector_and_it_starts_again(run, query):
    async def test(sup, launcher):
        it = await odd(sup)
        other = await odd(sup, "other")
        assert (await failure(it.search(query, [], 5))).kind == "unavailable"
        await until(lambda: it.starts == 2 and it.status == "ok")
        assert (await it.search("fine", [], 5)).items and other.starts == 1

    run(test)


@pytest.mark.parametrize("mode, reason", [("never ready", "not ready within"), ("fails to start", "no luck")])
def test_a_connector_that_does_not_start(run, mode, reason):
    async def test(sup, _):
        it = sup.add("odd", ODD, {"token": "s3cret-token", "mode": mode})
        assert (await failure(it.search("x", [], 5))).kind == "unavailable"
        await until(lambda: it.starts >= 2)
        assert reason in it.problem and "s3cret" not in it.problem

    run(test)


def test_the_runner_going_away_and_coming_back(run):
    async def test(sup, launcher):
        it = await odd(sup)
        launcher.conn.shutdown(socket.SHUT_RDWR)
        for sock in launcher.running.values():
            sock.shutdown(socket.SHUT_RDWR)
        launcher.running.clear()
        await until(lambda: it.starts == 2 and it.status == "ok")
        assert (await it.search("fine", [], 5)).items

    run(test)


def test_no_more_than_fit_into_the_runner_s_memory(run):
    async def test(sup, launcher):
        three = [await odd(sup, f"odd-{n}") for n in range(3)]  # 128 MB each
        fourth = sup.add("odd-4", ODD)
        await until(lambda: fourth.problem or fourth.status == "ok")
        assert "only 32 of the 416 MB for connectors are left" in fourth.problem and fourth.starts == 0
        await sup.remove(three[0].name)
        await until(lambda: fourth.status == "ok")

    run(test)


def test_logs_hide_secrets_and_stay_on_one_line(run, caplog):
    caplog.set_level(logging.INFO, "icetune.connectors")

    async def test(sup, _):
        it = await odd(sup)
        await it.search("log the secret", [], 5)
        await until(lambda: "token=" in caplog.text)

    run(test)
    assert "odd: token=[secret] next line" in caplog.text and "s3cret" not in caplog.text


TOKEN = "s3cret tök/en+1"


@pytest.mark.parametrize("query", ["leak", "leak quoted", "leak at the cut", "leak in a fault", "leak in a long text"])
def test_secrets_stay_out_of_what_callers_see(run, caplog, query):
    caplog.set_level(logging.INFO, "icetune.connectors")

    async def test(sup, _):
        it = await odd(sup, token=TOKEN)
        err = str(await failure(it.search(query, [], 5)))
        assert "s3c" not in err.lower() and "en+1" not in err.lower() and "en%2b1" not in err.lower()
        assert ("fault" in query) == ("fault in the connector" in err) and "ValueError" not in err
        if query == "leak":
            assert err == "401 for https://api.example.org/?key=[secret]"

    run(test)
    assert "s3c" not in caplog.text and ("fault" not in query or "ValueError: no such key: [secret]" in caplog.text)


def test_secrets_stay_out_of_streams_refusals_and_problems(run, caplog):
    async def test(sup, _):
        it = await odd(sup, token=TOKEN)
        assert str(await failure(anext(it.listen("leaks")))) == "401 with [secret]"
        assert "s3c" not in str(await failure(it.metadata("one")))
        cut = sup.add("cut", ODD, {"token": TOKEN, "mode": "fails at the cut"})
        await until(lambda: cut.problem)
        assert "xxx" in cut.problem and "s3c" not in cut.problem
        err = str(await failure(cut.search("fine", [], 5)))
        assert "xxx" not in err  # why it doesn't run is for the administrator

    run(test)
    assert "s3c" not in caplog.text


@pytest.mark.parametrize("key", ["errors", "ends", "nothing"])
def test_a_paused_listener_can_t_be_flooded(run, key):
    async def test(sup, _):
        it = await odd(sup)
        audio = it.listen(key)
        assert await anext(audio) == b"first"
        await until(lambda: it.starts == 2 and it.status == "ok", 3)

    run(test)


def test_an_answer_that_nobody_waits_for(run):
    async def test(sup, _):
        it = await odd(sup)
        assert "no answer within" in str(await failure(it.search("late", [], 5)))
        await asyncio.sleep(0.1)
        assert (await it.search("fine", [], 5)).items and it.starts == 1  # control: one late answer is normal
        for starts, query in ((2, "late twice"), (3, "answer nobody asked for")):
            await failure(it.search(query, [], 5))
            await until(lambda s=starts: it.starts == s and it.status == "ok", 3)

    run(test)


class Silent:
    """A writer for a channel on its own."""

    def write(self, _):
        pass

    close = write_eof = is_closing = lambda self: False


@pytest.mark.parametrize("line, most", [(b"x", 400), (b"x" * 1_000_000, 12)])
def test_a_flood_leaves_others_their_turn(line, most):
    async def main():
        lines, turns = [], 0
        reader = asyncio.StreamReader()
        reader.feed_data(wire.message({"log": line.decode()}) * (2000 if most > 100 else 60))
        it = channel.Channel(reader, Silent(), None, lines.append, lambda text, most=0: text)
        task = asyncio.create_task(it.run({}))
        began = time.monotonic()
        while time.monotonic() - began < 1:
            await asyncio.sleep(0)
            turns += 1
            if turns < 50:
                assert len(lines) <= turns + 1  # a turn for others after each frame
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert 1 < len(lines) <= most

    asyncio.run(main())


def test_stop_during_a_start_reaches_the_runner(run):
    async def test(sup, launcher):
        launcher.pause = 0.3
        sup.add("deaf", ODD)
        await until(lambda: launcher.running)
        await sup.remove("deaf")
        await until(lambda: not launcher.running, 2)

    run(test)


def test_remove_while_a_late_start_is_ended_reaches_the_runner(run, monkeypatch):
    monkeypatch.setattr(supervisor, "START_TIMEOUT", 0.1)
    monkeypatch.setattr(supervisor, "STOP_TIMEOUT", 5)

    async def test(sup, launcher):
        await until(lambda: sup.launcher)
        waits, ended = [], sup.launcher.ended
        sup.launcher.ended = lambda name: waits.append(name) or ended(name)
        sup.add("deaf", ODD)
        await until(lambda: waits)  # its start timed out, and IceTune waits for it to end by itself
        await sup.remove("deaf")
        await until(lambda: not launcher.running, 2)

    run(test)


def test_a_second_cancel_during_the_stop_changes_nothing(run):
    async def test(sup, launcher):
        instance = await odd(sup)
        calls, stop = [], sup.launcher.stop

        async def noted(name):
            calls.append(name)
            await stop(name)

        sup.launcher.stop = noted
        sup.launcher.ended = lambda _: asyncio.get_running_loop().create_future()  # as if it didn't end by itself
        kept = launcher.running["odd"]
        launcher.end = lambda *_: None
        instance.task.cancel()
        await until(lambda: calls)
        instance.task.cancel()
        await asyncio.gather(instance.task, return_exceptions=True)
        await until(lambda: launcher.running.get("odd") is not kept, 2)

    run(test)


def test_a_connector_that_hangs_is_started_again(run):
    async def test(sup, _):
        it, other = await odd(sup), await odd(sup, "other")
        assert "no answer within" in str(await failure(it.search("freeze", [], 5)))
        began = time.monotonic()
        assert (await other.search("fine", [], 5)).items and time.monotonic() - began < 0.5
        for _ in range(2):
            await failure(it.search("fine", [], 5))
        await until(lambda: it.problem)
        assert "no sign of life during 3 calls in a row" in it.problem
        await until(lambda: it.starts == 2 and it.status == "ok")
        assert other.starts == 1

    run(test)


def test_calls_that_time_out_together_count_once(run):
    async def test(sup, _):
        it = await odd(sup)
        await asyncio.gather(*(failure(it.search("hang", [], 5)) for _ in range(5)))
        assert (await it.search("fine", [], 5)).items and it.starts == 1

    run(test)


def test_stop_gets_time_to_finish(run):
    async def test(sup, launcher):
        await odd(sup, "tidy", mode="slow stop")
        await sup.remove("tidy")
        assert launcher.stops == [["tidy"]]

    STOPPED.clear()
    run(test)


def test_one_bad_item_doesn_t_cost_the_page(run, caplog):
    caplog.set_level(logging.INFO, "icetune.connectors")

    async def test(sup, _):
        items = (await (await odd(sup)).search("one bad item", [], 5)).items
        assert [(i.key, i.art) for i in items] == [("one", None), ("art", None)]

    run(test)
    assert "left out 2 of 4 items" in caplog.text and "left out parts of 1" in caplog.text


# Streams


def test_a_held_stream_goes_at_the_listener_s_pace(run):
    async def test(sup, _):
        it = await odd(sup)
        assert (await it.resolve("held")).live
        received = b"".join([piece async for piece in it.listen("fine")])
        assert received == b"".join(bytes([n]) * 300_000 for n in range(20))
        audio = it.listen("fine")
        await anext(audio)
        await asyncio.sleep(0.2)
        assert next(iter(it.channel.streams.values())).qsize() <= channel.PIECES
        await audio.aclose()
        assert not it.channel.streams

    run(test)


def test_streams_that_fail(run):
    async def test(sup, _):
        it = await odd(sup)
        audio = it.listen("fails")
        assert await anext(audio) == b"first"
        assert "hung up" in str(await failure(anext(audio)))
        assert "no audio for" in str(await failure(anext(it.listen("silent"))))
        assert it.starts == 1
        flood = it.listen("flood")
        with pytest.raises(CallError):
            while True:
                await anext(flood)
                await asyncio.sleep(0.05)
        await until(lambda: it.starts == 2)

    run(test)


def test_the_delay_between_starts_grows_to_a_limit():
    waits = [max(supervisor.delay(n) for _ in range(50)) for n in range(1, 30)]
    assert waits[0] <= 1 and 3 <= waits[2] <= 4 and 225 <= waits[-1] <= 300 == supervisor.MAX_DELAY
    assert supervisor.delay(10**6) <= 300


def test_an_answered_question_has_left_its_place():
    """The connector asks the next one as soon as it has the answer, however much else is still on its way to it."""
    async def test():
        sent = []

        class Slow:
            def write(self, data):
                sent.append(data)

            async def drain(self):
                if sent:
                    await asyncio.sleep(3600)

        it = channel.Channel(None, Slow(), None, print, lambda text, most=0: text)
        it._message({"ask": 1, "what": "nothing IceTune knows"})
        await until(lambda: sent)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not it.asks

    asyncio.run(test())
