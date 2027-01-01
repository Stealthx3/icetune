# SPDX-License-Identifier: GPL-3.0-or-later
"""The launcher's bookkeeping, without processes; the isolation test covers the rest."""
import collections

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
    monkeypatch.setattr(module, "usage", lambda: collections.Counter({20000: 10**9, 20001: 10**9}))
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    monkeypatch.setattr(module.Launcher, "reap", lambda _: None)
    monkeypatch.setattr(module.selectors.DefaultSelector, "unregister", lambda *_: None)
    it = module.Launcher(10001, 10001, [])
    it.client = Gone()
    it.running = {"a": module.Connector(20000, 101, 64), "b": module.Connector(20001, 102, 64)}
    return it


def test_two_over_their_memory_while_icetune_disconnects(launcher):
    launcher.tick()
    assert launcher.running == {} and launcher.client is None
