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
    monkeypatch.setattr(module, "fork_as", lambda *_: 103)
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


def test_a_start_with_too_little_memory_is_refused(launcher, monkeypatch):
    sent = []
    monkeypatch.setattr(module.socket, "send_fds", lambda _sock, data, _fds: sent.append(json.loads(data[0])))
    launcher.client = Asking(op="start", instance="c", entry="a:b", memory_mb=31)
    launcher.request()
    assert sent[0]["error"] == "memory_mb: must be 32 to 1024"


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


def test_a_start_waits_for_a_slot_that_is_being_cleaned(launcher, monkeypatch):
    def full():
        raise BlockingIOError("no more processes")

    monkeypatch.undo()
    sent, ends = [], iter([(0, 0), (0, 0), (77, 0), (0, 0)])
    monkeypatch.setattr(module.os, "waitpid", lambda *_: next(ends))
    monkeypatch.setattr(module.os, "fork", full)
    monkeypatch.setattr(module.socket, "send_fds", lambda _sock, data, _fds: sent.append(json.loads(data[0])))
    launcher.cleaners, launcher.closing = {77: 20005}, {20005: module.Connector(20005, 101, 64, ended=True)}
    launcher.client = Asking(op="start", instance="c", entry="a:b", memory_mb=64)
    launcher.request()
    assert "could not start" in sent[0]["error"]  # it got as far as making the process
    assert list(launcher.free) == [20005] and not launcher.cleaners and not launcher.closing


def test_the_next_try_to_end_a_process_comes_after_a_pause(launcher, monkeypatch):
    now = [100.0]

    def slow(*_):
        now[0] += 5
        return False

    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(module.Launcher, "kill", slow)
    connector = module.Connector(20005, 101, 64)
    launcher.close_slot(connector)
    assert connector.retry == now[0] + module.RETRY
    assert not launcher.free and launcher.closing == {20005: connector}


def test_writable_places_that_connectors_could_share():
    mounts = """\
1 0 0:50 / / ro,relatime - overlay overlay rw,lowerdir=/a
2 1 0:51 / /proc rw,nosuid - proc proc rw
3 1 0:52 / /dev rw,nosuid - tmpfs tmpfs rw,size=65536k
4 3 0:53 / /dev/shm rw - tmpfs shm rw
5 1 0:54 / /sys ro,nosuid - sysfs sysfs ro
6 1 0:55 / /scratch rw - tmpfs tmpfs rw,size=65536k
7 1 0:56 / /run/icetune rw shared:5 - tmpfs tmpfs rw
8 1 8:1 /etc/hosts /etc/hosts ro - ext4 /dev/sda1 rw
9 2 0:57 / /proc/kcore rw - tmpfs tmpfs rw
"""
    assert module.unexpected_places(mounts) == []
    mounts += """\
10 1 0:58 / /var/tmp rw shared:6 master:1 - tmpfs tmpfs rw
11 1 8:1 /x /my\\040music rw - ext4 /dev/sda1 rw
12 1 8:1 /y /data rw - ext4 /dev/sda1 ro
13 3 0:59 / /dev/other rw - tmpfs tmpfs rw
"""
    assert module.unexpected_places(mounts) == ["/dev/other", "/my\\040music", "/var/tmp"]


OWN = """\
3 1 0:52 / /dev rw,nosuid - tmpfs tmpfs rw,size=65536k
4 3 0:53 / /dev/shm rw - tmpfs shm rw,size=65536k
5 3 0:54 / /dev/pts rw - devpts devpts rw,gid=5,mode=620,ptmxmode=666
6 3 0:54 /0 /dev/console rw - devpts devpts rw,gid=5,mode=620,ptmxmode=666
"""


@pytest.mark.parametrize("old, new, found", [
    ("", "", []),
    ("tmpfs shm rw,size=65536k", "tmpfs tmpfs rw,inode64", ["/dev/shm"]),
    ("ptmxmode=666\n6", "ptmxmode=000\n6", ["/dev/pts"]),
    ("tmpfs tmpfs rw", "devtmpfs udev rw", ["/dev"])])
def test_the_hosts_places_in_dev_are_recognised(old, new, found):
    assert old in OWN
    assert module.not_its_own(OWN.replace(old, new) if old else OWN) == found
    assert module.unexpected_places(OWN) == []


@pytest.mark.parametrize("kind", ["ipc", "pid"])
def test_the_hosts_namespaces_are_refused_before_anything_else(monkeypatch, kind):
    names = {"ipc": "ipc:[1]", "pid": "pid:[2]"} | {kind: module.HOST_NAMESPACES[kind]}
    monkeypatch.setattr(module.os, "readlink", lambda path: names[path.rpartition("/")[2]])
    monkeypatch.setattr(module, "read", None)
    with pytest.raises(module.SetupError, match=f"^{kind}: must not be host"):
        module.check_setup()
