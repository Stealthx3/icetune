# SPDX-License-Identifier: GPL-3.0-or-later
"""The supervisor, the channel and the SDK together. Connectors run in a thread behind a stand-in for the launcher;
the isolation test runs them in the real runner."""
import asyncio
import json
import logging
import os
import socket
import threading

import pytest
import yaml
from lab_sdk_connectors import Odd

from icetune import manifest as manifests
from icetune.connectors.fixture import library
from icetune.runner import bootstrap  # noqa: F401  (the file the real launcher runs must at least load)
from icetune.runner import wire
from icetune.runtime import channel, supervisor
from icetune.runtime.channel import CallError
from icetune.runtime.supervisor import Supervisor
from icetune.sdk import serve

ODD = manifests.check({
    "manifest": 0, "id": "odd", "name": "Odd", "version": "1.0.0", "kind": "code", "entry": "lab:Odd", "api": "0.1",
    "capabilities": ["search", "resolve", "live"], "content": ["track"], "license": "MIT",
    "settings": [{"key": "token", "type": "secret", "label": "Token"}, {"key": "mode", "type": "string", "label": "M"}],
    "hosts": [{"host": "api.example.org", "purpose": "P"}],
    "open_hosts": {"from": ["content"], "schemes": ["https", "http"], "ports": "any", "purpose": "P"},
})


class FakeLauncher:
    """The launcher's protocol without processes: a connector is a thread, and can't be ended from outside."""

    def __init__(self, path, memory_mb=512):
        self.memory_mb, self.running, self.started = memory_mb, {}, []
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
            gateway = socket.socket()
            answer |= {"protocol": 1, "slots": 32, "memory_mb": self.memory_mb}
            fds = [gateway.detach()]
        elif msg["op"] == "start":
            ours, theirs = socket.socketpair()
            self.started.append(msg)
            self.running[msg["instance"]] = theirs
            threading.Thread(target=self.connector, args=(msg, theirs), daemon=True).start()
            answer["uid"], fds = 20000, [ours.detach()]
        elif self.running.pop(msg["instance"], None) is None:
            answer = {"id": msg["id"], "ok": False, "error": "not running"}
        socket.send_fds(self.conn, [json.dumps(answer).encode()], fds)
        for fd in fds:
            os.close(fd)

    def connector(self, msg, sock):
        start = wire.recv_message(sock)
        cls = Odd
        if msg["entry"].endswith("FixtureConnector"):
            from icetune.connectors.fixture import FixtureConnector as cls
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
        assert (tags.title, tags.artists, tags.isrc, tags.year) == (
            want["title"], [want["artist"]], want["isrc"], want["year"])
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
        assert "ZeroDivisionError" in str(await failure(it.search("fault", [], 5)))
        assert "no answer within" in str(await failure(it.search("hang", [], 5)))
        assert "at most 5" in str(await failure(it.search("too many", [], 5)))
        assert "manifest's content" in str(await failure(it.search("wrong kind", [], 5)))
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
        four = [await odd(sup, f"odd-{n}") for n in range(4)]  # 128 MB each
        fifth = sup.add("odd-5", ODD)
        await until(lambda: fifth.problem)
        assert "only 0 of the runner's 512 MB are left" in fifth.problem and fifth.starts == 0
        await sup.remove(four[0].name)
        await until(lambda: fifth.status == "ok")

    run(test)


def test_logs_hide_secrets_and_stay_on_one_line(run, caplog):
    caplog.set_level(logging.INFO, "icetune.connectors")

    async def test(sup, _):
        it = await odd(sup)
        await it.search("log the secret", [], 5)
        await until(lambda: "token=" in caplog.text)

    run(test)
    assert "odd: token=[secret] next line" in caplog.text and "s3cret" not in caplog.text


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
