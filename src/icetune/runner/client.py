# SPDX-License-Identifier: GPL-3.0-or-later
"""IceTune's side of the launcher's control socket: AsyncLauncher for IceTune, and a blocking one for tests."""
import asyncio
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


class AsyncLauncher:
    """The control socket for an event loop. `closed` ends when the runner goes away; `ended(instance)` gives the
    reason a connector ended."""

    def __init__(self, sock):
        self.sock, self.loop = sock, asyncio.get_running_loop()
        self.closed = self.loop.create_future()
        self.calls, self.reasons = {}, {}
        self.number = 0
        self.gateway = self.slots = self.memory_mb = None
        self.loop.add_reader(sock, self._readable)

    @classmethod
    async def connect(cls, path=CONTROL):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        sock.setblocking(False)
        try:
            await asyncio.get_running_loop().sock_connect(sock, path)
        except OSError:
            sock.close()
            raise
        self = cls(sock)
        try:
            answer, fds = await self.call("hello")
            self.gateway = socket.socket(fileno=fds[0])
            if answer["protocol"] != PROTOCOL:
                raise LauncherError(f"the runner speaks protocol {answer['protocol']}, not {PROTOCOL}")
        except BaseException:
            self.close()
            raise
        self.slots, self.memory_mb = answer["slots"], answer["memory_mb"]
        return self

    def close(self):
        if not self.closed.done():
            self.loop.remove_reader(self.sock)
            self.sock.close()
            if self.gateway:
                self.gateway.close()
            self.closed.set_result(None)
            for future in [*self.calls.values(), *self.reasons.values()]:
                if not future.done():
                    future.set_exception(LauncherError("the runner went away"))
                    future.exception()  # seen, even if nobody waits for it

    def _readable(self):
        try:
            data, fds, _, _ = socket.recv_fds(self.sock, 65536, 1)
        except BlockingIOError:
            return
        except OSError:
            data, fds = b"", []
        if not data:
            self.close()
            return
        answer = json.loads(data)
        if "event" in answer:
            if (future := self.reasons.get(answer["instance"])) and not future.done():
                future.set_result(answer["reason"])
            return
        future = self.calls.get(answer["id"])
        if future and not future.done():
            future.set_result((answer, fds))
        else:  # nobody waits for it any more
            for fd in fds:
                os.close(fd)

    async def call(self, op, timeout=30, **fields):
        if self.closed.done():
            raise LauncherError("the runner went away")
        self.number += 1
        number = self.number
        future = self.calls[number] = self.loop.create_future()
        try:
            await self.loop.sock_sendall(self.sock, json.dumps({"id": number, "op": op, **fields}).encode())
            answer, fds = await asyncio.wait_for(future, timeout)
        except (OSError, TimeoutError) as err:
            raise LauncherError(f"the runner didn't answer: {err or 'timeout'}") from None
        finally:
            del self.calls[number]
        if not answer["ok"]:
            raise LauncherError(answer["error"])
        return answer, fds

    async def start(self, instance, entry, memory_mb, path):
        """Start a connector; returns IceTune's end of its private channel."""
        self.reasons[instance] = self.loop.create_future()
        _, fds = await self.call("start", instance=instance, entry=entry, memory_mb=memory_mb, path=path)
        return socket.socket(fileno=fds[0])

    async def stop(self, instance):
        await self.call("stop", instance=instance)

    def ended(self, instance):
        return self.reasons[instance]
