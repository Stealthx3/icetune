# SPDX-License-Identifier: GPL-3.0-or-later
"""The launcher's bookkeeping, without processes; the isolation test covers the rest."""
import json
import os
import time

import pytest

from icetune.runner import launcher as module


class Gone:
    """A control socket whose other end has just closed."""

    def close(self):
        pass


@pytest.fixture
def launcher(monkeypatch):
    def gone(*_):
        raise BrokenPipeError

    monkeypatch.setattr(module.socket, "send_fds", gone)
    monkeypatch.setattr(module, "as_user", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(module, "usage", lambda _pid: 10**9)
    monkeypatch.setattr(module.Launcher, "reap", lambda _: None)
    monkeypatch.setattr(module.Launcher, "kill", lambda *_: True)
    monkeypatch.setattr(module.selectors.DefaultSelector, "unregister", lambda *_: None)
    it = module.Launcher(10001, 10001)
    it.client = Gone()
    it.running = {"a": module.Connector(20000, 101, 64), "b": module.Connector(20001, 102, 64)}
    return it


def test_two_over_their_memory_while_icetune_disconnects(launcher):
    launcher.tick()
    assert launcher.running == {} and launcher.client is None


@pytest.mark.parametrize("name, depth", [("d", 1200), ("n" * 250, 20), ("\udcff", 3)])
def test_empty_handles_any_depth(tmp_path, monkeypatch, name, depth):
    monkeypatch.chdir(tmp_path)
    for n in range(depth):
        open("file", "w").close()
        os.symlink("/", "link")
        os.mkdir(name)
        os.chdir(name)
        if n % 2:
            os.chmod("..", 0o500)
    os.chdir(tmp_path)
    module.empty(str(tmp_path))
    assert os.listdir(tmp_path) == []


class Asking:
    """IceTune's end of the control socket, with one request waiting."""

    def __init__(self, **request):
        self.data = json.dumps({"id": 1, **request}).encode()

    def recv(self, _):
        return self.data


def test_a_start_that_finds_no_room_for_a_process_fails_alone(launcher, monkeypatch):
    def full():
        raise BlockingIOError("no more processes")

    sent = []
    monkeypatch.setattr(module.os, "fork", full)
    monkeypatch.setattr(module.socket, "send_fds", lambda _sock, data, _fds: sent.append(json.loads(data[0])))
    launcher.free.append(20002)
    launcher.client = Asking(op="start", instance="c", entry="a:b", memory_mb=64)
    before = len(os.listdir("/proc/self/fd"))
    launcher.request()
    assert not sent[0]["ok"] and "could not start" in sent[0]["error"]
    assert list(launcher.free) == [20002] and "c" not in launcher.running
    assert len(os.listdir("/proc/self/fd")) == before


def test_a_cleaning_that_fails_is_tried_again(launcher, monkeypatch, tmp_path):
    def empty(_):
        if not (tmp_path / "now").exists():
            raise OSError("busy")

    monkeypatch.undo()
    monkeypatch.setattr(module, "become", lambda _: None)
    monkeypatch.setattr(module, "empty", empty)
    monkeypatch.setattr(module, "RETRY", 0.01, raising=False)
    monkeypatch.setattr(module.Launcher, "kill", lambda *_: True)
    launcher.client, launcher.running = None, {"a": module.Connector(20000, 2**22 + 1, 64, ended=True)}
    launcher.finish("a", "stopped")
    for _ in range(20):
        launcher.tick()
        time.sleep(0.01)
    assert not launcher.free  # never given out while something is left in it
    (tmp_path / "now").touch()
    for _ in range(200):
        launcher.tick()
        time.sleep(0.01)
    assert list(launcher.free) == [20000]
