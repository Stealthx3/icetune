# SPDX-License-Identifier: GPL-3.0-or-later
"""The launcher's bookkeeping, without processes; the isolation test covers the rest."""
import os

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
