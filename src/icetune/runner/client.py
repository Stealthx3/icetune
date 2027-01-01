# SPDX-License-Identifier: GPL-3.0-or-later
"""IceTune's side of the launcher's control socket (blocking; the async supervisor comes with the runtime)."""
import collections
import json
import os
import socket

from icetune.runner.launcher import CONTROL, PROTOCOL


class LauncherError(Exception):
    pass


class LauncherClient:
    def __init__(self, path=CONTROL, timeout=20):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.sock.settimeout(timeout)
        self.sock.connect(path)
        self.events = collections.deque()
        self.number = 0
        answer, fds = self.call("hello")
        if answer["protocol"] != PROTOCOL:
            raise LauncherError(f"the runner speaks protocol {answer['protocol']}, not {PROTOCOL}")
        self.slots = answer["slots"]
        self.gateway = socket.socket(fileno=fds[0])

    def _receive(self):
        data, fds, _, _ = socket.recv_fds(self.sock, 65536, 1)
        if not data:
            raise LauncherError("the runner closed the control socket")
        return json.loads(data), fds

    def call(self, op, **fields):
        self.number += 1
        self.sock.sendall(json.dumps({"id": self.number, "op": op, **fields}).encode())
        while True:
            answer, fds = self._receive()
            if "event" in answer:
                self.events.append(answer)
                continue
            if answer["id"] != self.number:  # the late answer to a call that timed out
                for fd in fds:
                    os.close(fd)
                continue
            if not answer["ok"]:
                raise LauncherError(answer["error"])
            return answer, fds

    def start(self, instance, entry, memory_mb=128, path=None):
        """Start a connector from its package's directory (None: it comes with IceTune). Returns its user id and
        IceTune's end of its private channel."""
        answer, fds = self.call("start", instance=instance, entry=entry, memory_mb=memory_mb, path=path)
        return answer["uid"], socket.socket(fileno=fds[0])

    def stop(self, instance):
        self.call("stop", instance=instance)

    def event(self):
        return self.events.popleft() if self.events else self._receive()[0]
