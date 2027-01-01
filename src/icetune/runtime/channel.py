# SPDX-License-Identifier: GPL-3.0-or-later
"""IceTune's end of a connector's private channel. The other end is untrusted: frames are limited, what it may leave
outstanding is limited, and breaking the protocol ends the channel."""
import asyncio
import base64
import contextlib
import itertools

from icetune.runner import wire
from icetune.runtime.files import FileError, Folder

KINDS = {"failed", "not-found", "gone", "no-source", "rate-limited"}
MAX_CALLS = 32
MAX_ASKS = 8
PIECES = 4  # audio pieces a connector may send ahead of the listener, per stream: at most 1 MiB


class CallError(Exception):
    """A call failed. `kind` is one of KINDS, or `unavailable` when the instance isn't running."""

    def __init__(self, kind: str, message: str = "", retry_after: float | None = None):
        super().__init__(message or kind)
        self.kind, self.retry_after = kind, retry_after


class Channel:
    def __init__(self, reader, writer, folder: Folder, log):
        self.reader, self.writer, self.folder, self.log = reader, writer, folder, log
        self.ready = asyncio.get_running_loop().create_future()
        self.numbers = itertools.count(1)
        self.slots = asyncio.Semaphore(MAX_CALLS)
        self.calls = {}  # id: future of the answer
        self.streams = {}  # id: queue of audio pieces, then None or a CallError
        self.asks = set()

    def _send(self, obj):
        self.writer.write(wire.message(obj))

    async def run(self, start: dict):
        """Send the start message and serve the channel until it ends. Raises what ended it."""
        try:
            self._send(start)
            while True:
                kind, length = wire.check_header(await self.reader.readexactly(wire.HEADER.size))
                self._frame(kind, await self.reader.readexactly(length))
        except (asyncio.IncompleteReadError, ConnectionError):
            raise CallError("unavailable", "the connector closed its channel") from None
        finally:
            self._close()

    def _close(self):
        self.writer.close()
        gone = CallError("unavailable", "the connector stopped")
        for task in self.asks:
            task.cancel()
        for future in [self.ready, *self.calls.values()]:
            if not future.done():
                future.set_exception(gone)
                future.exception()  # seen, even if nobody waits for it
        for queue in self.streams.values():
            queue.put_nowait(gone)

    def _frame(self, kind, payload):
        if kind == b"J":
            self._message(wire.parse_message(payload))
            return
        if len(payload) < wire.STREAM_ID:
            raise wire.WireError("an audio frame without its call's number")
        queue = self.streams.get(int.from_bytes(payload[: wire.STREAM_ID]))
        if queue is None:
            return  # IceTune has just stopped listening
        if kind == b"B":
            if queue.qsize() >= PIECES:
                raise wire.WireError("more audio than was asked for")
            queue.put_nowait(payload[wire.STREAM_ID :])
        else:
            queue.put_nowait(None)

    def _message(self, msg):
        if "id" in msg:
            number = msg["id"]
            if type(number) is not int:
                raise wire.WireError("an answer without a number")
            error = self._error(msg["error"]) if "error" in msg else None
            if (future := self.calls.get(number)) and not future.done():
                future.set_exception(error) if error else future.set_result(msg.get("result"))
            elif error and (queue := self.streams.get(number)):
                queue.put_nowait(error)
        elif "ask" in msg:
            if len(self.asks) >= MAX_ASKS or type(msg["ask"]) is not int:
                raise wire.WireError("too many questions at once")
            task = asyncio.create_task(self._answer(msg["ask"], msg.get("what"), msg.get("args")))
            self.asks.add(task)
            task.add_done_callback(self.asks.discard)
        elif "log" in msg:
            self.log(str(msg["log"]))
        elif "fatal" in msg:
            raise CallError("failed", str(msg["fatal"])[:500])
        elif msg.get("ready") is True:
            if not self.ready.done():
                self.ready.set_result(None)
        else:
            raise wire.WireError("an unknown message")

    @staticmethod
    def _error(data):
        if not isinstance(data, dict):
            raise wire.WireError("an error must be an object")
        kind, wait = data.get("kind"), data.get("retry_after")
        if type(wait) not in (int, float) or not 0 <= wait <= 86400:
            wait = None
        return CallError(kind if kind in KINDS else "failed", str(data.get("message", ""))[:500], wait)

    async def _answer(self, number, what, args):
        try:
            path = args["path"]
            if what == "read":
                reply = {"result": base64.b64encode(await asyncio.to_thread(self.folder.read, path)).decode()}
            elif what == "list":
                reply = {"result": await asyncio.to_thread(self.folder.names, path)}
            else:
                reply = {"error": "unknown question"}
        except (FileError, KeyError, TypeError) as err:
            reply = {"error": str(err) if isinstance(err, FileError) else "not a valid question"}
        with contextlib.suppress(ConnectionError):
            try:
                self._send({"answer": number, **reply})
            except wire.WireError:
                self._send({"answer": number, "error": "the answer is too long"})
            await self.writer.drain()

    async def call(self, op: str, timeout: float, **args):
        """One call and its raw answer, which still has to be checked (results.py)."""
        number = next(self.numbers)
        try:
            async with asyncio.timeout(timeout), self.slots:
                future = self.calls[number] = asyncio.get_running_loop().create_future()
                self._send({"id": number, "call": op, "args": args})
                await self.writer.drain()
                return await future
        except TimeoutError:
            self._cancel(number)
            raise CallError("failed", f"no answer within {timeout:g} seconds") from None
        except ConnectionError:
            raise CallError("unavailable", "the connector stopped") from None
        except asyncio.CancelledError:
            self._cancel(number)
            raise
        finally:
            self.calls.pop(number, None)

    def _cancel(self, number):
        if not self.writer.is_closing():
            self._send({"cancel": number})

    async def listen(self, key: str, timeout: float):
        """The audio of a stream the connector holds open, piece by piece. It sends only as fast as this is read."""
        number = next(self.numbers)
        if self.writer.is_closing():
            raise CallError("unavailable", "the connector stopped")
        queue = self.streams[number] = asyncio.Queue()
        ended = False
        try:
            self._send({"id": number, "call": "listen", "args": {"key": key, "pieces": PIECES}})
            while True:
                try:
                    async with asyncio.timeout(timeout):
                        piece = await queue.get()
                except TimeoutError:
                    raise CallError("failed", f"no audio for {timeout:g} seconds") from None
                if piece is None or isinstance(piece, CallError):
                    ended = True
                    if piece:
                        raise piece
                    return
                if not self.writer.is_closing():
                    self._send({"more": number})
                yield piece
        finally:
            del self.streams[number]
            if not ended:
                self._cancel(number)
