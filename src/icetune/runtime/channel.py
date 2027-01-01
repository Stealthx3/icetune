# SPDX-License-Identifier: GPL-3.0-or-later
"""IceTune's end of a connector's private channel. The other end is untrusted: frames are limited, what it may leave
outstanding is limited, others get a turn after each frame, and breaking the protocol ends the channel."""
import asyncio
import base64
import contextlib
import itertools
import traceback

from icetune.runner import wire
from icetune.runtime.files import FileError, Folder
from icetune.runtime.gateway import UNREACHABLE, GatewayError

KINDS = {"failed", "not-found", "gone", "no-source", "rate-limited"}
MAX_CALLS = 32
MAX_LISTS = 24  # of these, so that playing gets through while lists are slow
MAX_ASKS = 8
PIECES = 4  # audio pieces a connector may send ahead of the listener, per stream: at most 1 MiB
# What is read from one connector in a second, with one second's worth at once. More waits, which slows only its sender.
MESSAGES = 200
MESSAGE_BYTES = 4 * 1024 * 1024
MAX_TIMEOUTS = 3  # calls in a row without any sign of life, after which the connector counts as hanging
MAX_CANCELLED = 1000
MAX_NOTE = 1000  # characters
FAULT = "a fault in the connector; IceTune's log has the details"


class CallError(Exception):
    """A call failed. `kind` is one of KINDS, or `unavailable` when the instance isn't running."""

    def __init__(self, kind: str, message: str = "", retry_after: float | None = None):
        super().__init__(message or kind)
        self.kind, self.retry_after = kind, retry_after


class Channel:
    def __init__(self, reader, writer, folder: Folder, log, redact, fetch=None):
        """`log` takes a connector's line as it is; `redact(text, most)` makes one fit for callers; `fetch` is the
        instance's way out (gateway.Line.fetch)."""
        self.reader, self.writer, self.folder, self.log, self.redact = reader, writer, folder, log, redact
        self.fetch = fetch
        self.loop = asyncio.get_running_loop()
        self.ready = self.loop.create_future()
        self.numbers = itertools.count(1)
        self.slots, self.lists = asyncio.Semaphore(MAX_CALLS), asyncio.Semaphore(MAX_LISTS)
        self.calls = {}  # id: future of the answer
        self.streams = {}  # id: queue of audio pieces, then None or a CallError
        self.asks = set()
        self.cancelled = {}  # id: how many frames may still arrive for a call that IceTune has given up
        self.note = None  # what the connector wants its administrator to know
        self.reason = None  # why IceTune itself ended the channel
        self.due = self.heard = self.last_timeout = 0.0  # on the loop's clock
        self.timeouts = 0

    def _send(self, obj):
        self.writer.write(wire.message(obj))

    async def run(self, start: dict):
        """Send the start message and serve the channel until it ends. Raises what ended it."""
        try:
            self._send(start)
            while True:
                kind, length = wire.check_header(await self.reader.readexactly(wire.HEADER.size))
                payload = await self.reader.readexactly(length)
                self.heard, self.timeouts = self.loop.time(), 0
                self._frame(kind, payload)
                await asyncio.sleep(self._pace(length) if kind == b"J" else 0)  # 0 gives the others a turn, too
        except (asyncio.IncompleteReadError, ConnectionError):
            raise self.reason or CallError("unavailable", "the connector closed its channel") from None
        finally:
            self._close()

    def _pace(self, length) -> float:
        """Seconds to wait before the next frame is read."""
        now = self.loop.time()
        self.due = max(self.due, now - 1) + max(1 / MESSAGES, length / MESSAGE_BYTES)
        return max(0, self.due - now)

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
        if kind == b"B" and len(payload) == wire.STREAM_ID:
            raise wire.WireError("an empty piece of audio")
        number = int.from_bytes(payload[: wire.STREAM_ID])
        if number in self.streams:
            self._put(number, payload[wire.STREAM_ID :] if kind == b"B" else None)
        else:
            self._late(number)

    def _put(self, number, item):
        """Queue a piece of audio, or the stream's end: None or a CallError."""
        queue = self.streams[number]
        if queue.qsize() >= (PIECES if isinstance(item, bytes) else PIECES + 1):
            raise wire.WireError("more for a stream than was asked for")
        queue.put_nowait(item)

    def _late(self, number):
        """Something for a call that isn't open: fine if it crossed IceTune's cancel, otherwise nobody asked for it."""
        left = self.cancelled.pop(number, 0)
        if not left:
            raise wire.WireError("an answer that nobody asked for")
        if left > 1:
            self.cancelled[number] = left - 1

    def _message(self, msg):
        if "id" in msg:
            number = msg["id"]
            if type(number) is not int:
                raise wire.WireError("an answer without a number")
            if future := self.calls.get(number):
                if future.cancelled():
                    return  # its time has just run out
                if future.done():
                    raise wire.WireError("two answers to one call")
                if "error" in msg:
                    future.set_exception(self._error(msg["error"]))
                else:
                    future.set_result(msg.get("result"))
            elif number in self.streams:
                if "error" not in msg:
                    raise wire.WireError("a stream is answered with audio")
                self._put(number, self._error(msg["error"]))
            else:
                self._late(number)
        elif "ask" in msg:
            if len(self.asks) >= MAX_ASKS or type(msg["ask"]) is not int or not 0 <= msg["ask"] < 2**32:
                raise wire.WireError("too many questions at once")
            task = asyncio.create_task(self._answer(msg["ask"], msg.get("what"), msg.get("args")))
            self.asks.add(task)
            task.add_done_callback(self.asks.discard)
        elif "log" in msg:
            self.log(msg["log"])
        elif "note" in msg:
            self.note = None if msg["note"] is None else self.redact(msg["note"], MAX_NOTE) or None
        elif "fatal" in msg:
            raise CallError("failed", self.redact(msg["fatal"]))
        elif msg.get("ready") is True:
            if not self.ready.done():
                self.ready.set_result(None)
        else:
            raise wire.WireError("an unknown message")

    def _error(self, data):
        if not isinstance(data, dict):
            raise wire.WireError("an error must be an object")
        kind, wait = data.get("kind"), data.get("retry_after")
        if type(wait) not in (int, float) or not 0 <= wait <= 86400:
            wait = None
        message = data.get("message", "")
        if kind not in KINDS:  # "fault": an exception the connector didn't expect, so its text isn't for callers
            self.log(f"a call failed: {message}")
            return CallError("failed", FAULT)
        return CallError(kind, self.redact(message, 500), wait)

    async def _fetched(self, number, args) -> dict:
        """The body goes ahead in pieces under the question's number, and the answer ends it."""
        async def piece(data):
            self.writer.write(wire.frame(b"B", number.to_bytes(wire.STREAM_ID) + data))
            await self.writer.drain()

        try:
            return {"result": await self.fetch(args, piece)}
        except GatewayError as err:
            self.log(f"a request failed: {err.reason}")
            return {"error": str(err)}
        except Exception as err:  # without any answer, the connector would wait for good
            at = traceback.extract_tb(err.__traceback__)[-1]  # its text may hold the whole address
            self.log(f"a request failed: a fault in IceTune: {type(err).__name__} in {at.name}, line {at.lineno}")
            return {"error": UNREACHABLE}

    async def _answer(self, number, what, args):
        if what == "fetch" and self.fetch:
            reply = await self._fetched(number, args)
        else:
            reply = await self._file(what, args)
        with contextlib.suppress(ConnectionError):
            await self.writer.drain()  # before the answer: the connector may ask the next question as soon as it has it
            try:
                self._send({"answer": number, **reply})
            except wire.WireError:
                self._send({"answer": number, "error": "the answer is too long"})

    async def _file(self, what, args) -> dict:
        try:
            path = args["path"]
            if what == "read":
                return {"result": base64.b64encode(await asyncio.to_thread(self.folder.read, path)).decode()}
            if what == "list":
                return {"result": await asyncio.to_thread(self.folder.names, path)}
            return {"error": "unknown question"}
        except (FileError, KeyError, TypeError) as err:
            return {"error": str(err) if isinstance(err, FileError) else "not a valid question"}

    async def call(self, op: str, timeout: float, **args):
        """One call and its raw answer, which still has to be checked (results.py)."""
        number, began, sent = next(self.numbers), self.loop.time(), False
        first = self.lists if op in ("search", "browse") else contextlib.nullcontext()
        try:
            async with asyncio.timeout(timeout), first, self.slots:
                sent = True
                future = self.calls[number] = self.loop.create_future()
                self._send({"id": number, "call": op, "args": args})
                await self.writer.drain()
                return await future
        except TimeoutError:
            if sent:
                self._cancel(number)
            self._timed_out(began)
            raise CallError("failed", f"no answer within {timeout:g} seconds") from None
        except ConnectionError:
            raise CallError("unavailable", "the connector stopped") from None
        except asyncio.CancelledError:
            if sent:
                self._cancel(number)
            raise
        finally:
            self.calls.pop(number, None)

    def _timed_out(self, began):
        """Count calls without an answer, one after the other: those that waited side by side count once, and any
        message in the meantime shows that the connector is only slow."""
        if self.heard >= began or began < self.last_timeout:
            return
        self.timeouts, self.last_timeout = self.timeouts + 1, self.loop.time()
        if self.timeouts >= MAX_TIMEOUTS:
            self.reason = CallError("failed", f"it gave no sign of life during {MAX_TIMEOUTS} calls in a row")
            self.writer.transport.abort()

    def _cancel(self, number, late=1):
        """Tell the connector to stop working on a call. `late` frames for it may already be on their way."""
        if not self.writer.is_closing():
            self._send({"cancel": number})
            self.cancelled[number] = late
            if len(self.cancelled) > MAX_CANCELLED:
                del self.cancelled[next(iter(self.cancelled))]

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
                self._cancel(number, PIECES + 1)
