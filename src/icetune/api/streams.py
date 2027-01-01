# SPDX-License-Identifier: GPL-3.0-or-later
"""Stream addresses and the audio behind them. An address is a random id that stands for one source of one item; whoever
has it can listen, so it ends by itself and never appears in a log."""
import asyncio
import contextlib
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from aiohttp import web

from icetune import sdk
from icetune.api.catalogue import problem_of
from icetune.api.problems import Problem
from icetune.runtime.channel import CallError
from icetune.runtime.files import FileError

logger = logging.getLogger("icetune.api")

IDLE = 30 * 60
LIFE = 24 * 3600
MAX_OPEN = 4  # responses at once for one address
MAX_OPEN_CLIENT = 32  # and for all addresses of one client
STALLED = 60  # seconds for one piece of at most CHUNK, after which a response makes room for a new one
MAX_STREAMS = 1000  # addresses for each client; the one unused for longest goes first
FIRST_BYTE = 25
CHUNK = 256 * 1024
CHECK = 1  # seconds between two looks at whether an open response may go on
PATIENCE = 2  # seconds to ask whether a client may still listen, before the last answer counts
OLD = 30  # seconds that it counts while the disk doesn't answer: a busy one mustn't stop the sound
clock = time.monotonic
ID = re.compile(r"[A-Za-z0-9_-]{22,64}")
RANGE = re.compile(r"bytes=([0-9]{0,18})-([0-9]{0,18})")
MEDIA = {"flac": "audio/flac", "ogg": "audio/ogg", "mp4": "audio/mp4", "m4a": "audio/mp4", "mpeg": "audio/mpeg",
         "mp3": "audio/mpeg", "adts": "audio/aac", "aac": "audio/aac", "wav": "audio/wav", "webm": "audio/webm"}
BY_CODEC = {"flac": "audio/flac", "mp3": "audio/mpeg", "aac": "audio/aac", "opus": "audio/ogg", "vorbis": "audio/ogg"}


def media_type(format: sdk.Format) -> str:
    """Always one of ours: with the connector's own text, it could make IceTune serve a web page."""
    found = MEDIA.get(format.container) if format.container else BY_CODEC.get(format.codec)
    return found or "application/octet-stream"


def source_format(format: sdk.Format) -> str:
    return f"{format.codec}/{format.container or '-'}/{format.bitrate or '-'}"


@dataclass(eq=False)
class Response:
    transport: object
    waiting: float | None = None  # since when a piece of at most CHUNK is waiting for the listener to take it


@dataclass(eq=False)
class Entry:
    client: str
    instance: object
    key: str
    stream: sdk.Stream
    idle: float | None  # seconds without use after which it ends; None when only its full life counts
    made: float
    used: float
    open: int = 0

    def ends(self) -> float:
        """When it ends if nothing opens it from now on, on the monotonic clock."""
        end = self.made + LIFE
        return end if self.open or self.idle is None else min(end, self.used + self.idle)


def open_file(folder, path):
    file = os.fdopen(folder.open(path), "rb", buffering=0)
    return file, os.fstat(file.fileno())


async def opened(folder, path):
    """open_file() on a thread. A file that nobody waits for any more is closed."""
    job = asyncio.get_running_loop().run_in_executor(None, open_file, folder, path)
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        job.add_done_callback(lambda job: job.cancelled() or job.exception() or job.result()[0].close())
        raise


class Streams:
    def __init__(self, config, supervisor):
        self.config, self.supervisor, self.entries = config, supervisor, {}
        self.open_of = defaultdict(set)  # each client's responses
        self.may = {}  # when each client was last known to be allowed to stream
        self.asking = None  # the task that keeps this up to date while responses are open
        config.tell.append(self.drop)

    def add(self, client: str, instance, key: str, stream: sdk.Stream) -> dict:
        now = self.may[client] = clock()  # it has just resolved
        live = stream.live or isinstance(stream.source, sdk.Held)
        idle = IDLE if live else None if stream.duration is None else max(IDLE, stream.duration)
        self.entries = {id: e for id, e in self.entries.items() if e.ends() > now}
        mine = [id for id, e in self.entries.items() if e.client == client and not e.open]
        if len(mine) >= MAX_STREAMS:
            del self.entries[min(mine, key=lambda id: self.entries[id].used)]
        id, entry = secrets.token_urlsafe(24), Entry(client, instance, key, stream, idle, now, now)
        self.entries[id] = entry
        wall = datetime.now(UTC).replace(microsecond=0)

        def at(moment):
            return (wall + timedelta(seconds=moment - now)).isoformat().replace("+00:00", "Z")

        return {"url": f"/api/v1/streams/{id}", "live": live, "duration": stream.duration, "instance": instance.name,
                "expires_at": at(entry.ends()), "ends_at": at(entry.made + LIFE)}

    def known(self, client: str) -> bool:
        """Whether the client may stream, as far as IceTune knows without asking the disk."""
        return client not in self.config.out and clock() - self.may.get(client, -OLD) < OLD

    def allowed(self, entry: Entry) -> bool:
        return (entry.ends() > clock() and self.known(entry.client)
                and self.supervisor.instances.get(entry.instance.name) is entry.instance)

    async def ask(self):
        """Who may stream now."""
        began = clock()
        there = await self.config.ask(self.config.streaming)
        self.may = dict.fromkeys(there, began)

    async def keep_asking(self):
        """One question for everybody, however many responses are open."""
        said = False
        while any(self.open_of.values()):
            try:
                await self.ask()
                said = False
            except Exception:
                if not said:
                    logger.exception("couldn't check who may stream; the last answer counts for %d seconds", OLD)
                said = True
            await asyncio.sleep(CHECK)

    def drop(self, client: str):
        """Falls silent at once: this process has removed it."""
        for response in list(self.open_of[client]):
            if response.transport:
                response.transport.abort()
        self.entries = {id: e for id, e in self.entries.items() if e.client != client}

    async def open(self, request: web.Request) -> web.StreamResponse:
        id = request.match_info["stream"]
        if not ID.fullmatch(id):
            raise Problem("not-found")
        entry, answered = self.entries.get(id), False
        if entry:
            with contextlib.suppress(TimeoutError, sqlite3.Error):
                async with asyncio.timeout(PATIENCE):
                    await self.ask()
                answered = True
            if not answered and entry.client not in self.config.out and not self.known(entry.client):
                raise Problem("source-failed", "IceTune's database doesn't answer")  # it may go on later
        if not entry or not self.allowed(entry):
            self.entries.pop(id, None)
            raise Problem("stream-ended", "resolve the item again")
        serve = self._held if isinstance(entry.stream.source, sdk.Held) else self._file
        if request.method == "HEAD":
            return await serve(request, entry, None)
        if entry.open >= MAX_OPEN:
            raise Problem("rate-limited", f"{MAX_OPEN} responses are open for this address")
        responses, mine = self.open_of[entry.client], Response(request.transport)
        if len(responses) >= MAX_OPEN_CLIENT:
            self.make_room(responses)
        entry.open += 1
        responses.add(mine)
        if not self.asking or self.asking.done():
            self.asking = asyncio.create_task(self.keep_asking())
        try:
            return await serve(request, entry, mine)
        finally:
            entry.open -= 1
            responses.discard(mine)
            entry.used = clock()

    @staticmethod
    def make_room(responses: set[Response]):
        """End the response whose listener has needed longest for one piece, by taking nothing or very little. Players
        that were left paused would otherwise lock their client out until their addresses end. One that goes on later
        asks again or resolves again."""
        stalled = [r for r in responses if r.waiting is not None and clock() - r.waiting >= STALLED]
        if not stalled:
            raise Problem("rate-limited", f"{MAX_OPEN_CLIENT} responses are open for this client")
        longest = min(stalled, key=lambda r: r.waiting)
        responses.discard(longest)
        if longest.transport:
            longest.transport.abort()

    def _headers(self, entry):
        return {"Content-Type": media_type(entry.stream.format), "Referrer-Policy": "no-referrer",
                "X-IceTune-Source-Format": source_format(entry.stream.format),
                "Content-Security-Policy": "default-src 'none'; sandbox"}

    async def _send(self, request, entry, mine, response, pieces):
        """Send audio until it ends, the listener leaves or the address ends. A response that isn't complete is cut off,
        so that a player can tell."""
        try:
            await response.prepare(request)
        except ConnectionError:
            return response  # the listener left before the audio came
        transport = request.transport

        async def watch():
            try:
                while self.allowed(entry):
                    await asyncio.sleep(CHECK)
            except Exception:  # without an answer, the response must not go on
                logger.exception("couldn't check a stream of %s", entry.instance.name)
            if transport:
                transport.abort()

        watcher = asyncio.create_task(watch())
        try:
            async for piece in pieces:
                mine.waiting = clock()
                await response.write(piece)
                mine.waiting = None
            await response.write_eof()
        except ConnectionError:
            pass  # the listener left, or the address ended
        except Exception as err:
            if not isinstance(err, CallError | OSError):
                logger.exception("a stream of %s broke off", entry.instance.name)
            if transport:
                transport.abort()
        finally:
            watcher.cancel()
        return response

    async def _held(self, request, entry, mine):
        headers = self._headers(entry)
        if request.method == "HEAD":
            return web.StreamResponse(headers=headers)
        try:
            async with contextlib.aclosing(entry.instance.listen(entry.key)) as audio:
                async with asyncio.timeout(FIRST_BYTE):
                    first = await anext(audio)

                async def pieces():
                    yield first
                    async for piece in audio:
                        yield piece

                return await self._send(request, entry, mine, web.StreamResponse(headers=headers), pieces())
        except CallError as err:
            raise problem_of(err, entry.instance.name) from None
        except (TimeoutError, StopAsyncIteration):
            raise Problem("source-failed", "no audio came", source=entry.instance.name) from None

    async def _file(self, request, entry, mine):
        if not isinstance(entry.stream.source, sdk.File):
            raise Problem("source-failed", "this version can't fetch from addresses yet", source=entry.instance.name)
        try:
            file, stat = await opened(entry.instance.folder, entry.stream.source.path)
        except (FileError, OSError):
            raise Problem("source-failed", "the file can't be read", source=entry.instance.name) from None
        with file:
            size = stat.st_size
            version = hashlib.sha256(f"{stat.st_ino} {size} {stat.st_mtime_ns}".encode())
            tag = f'"{version.hexdigest()[:32]}"'
            part = wanted(request, tag, size)
            start, end = part or (0, size)
            headers = self._headers(entry) | {"ETag": tag, "Accept-Ranges": "bytes"}
            if part:
                headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"
            response = web.StreamResponse(status=206 if part else 200, headers=headers)
            response.content_length = end - start
            if request.method == "HEAD":
                return response
            file.seek(start)

            async def read(left):
                data = await asyncio.to_thread(file.read, min(CHUNK, left))
                if not data and left:
                    raise OSError("the file became shorter")
                return data

            try:
                async with asyncio.timeout(FIRST_BYTE):
                    first = await read(end - start)
            except OSError:  # a timeout is one, too
                raise Problem("source-failed", "the file can't be read", source=entry.instance.name) from None

            async def pieces():
                piece, left = first, end - start
                while left:
                    yield piece
                    left -= len(piece)
                    piece = await read(left)

            return await self._send(request, entry, mine, response, pieces())


def wanted(request, tag: str, size: int) -> tuple[int, int] | None:
    """The part of the file a Range header asks for, as start and end; None for all of it. A header that isn't one range
    of bytes is ignored, as HTTP allows."""
    match = RANGE.fullmatch(request.headers.get("Range", "").strip())
    if not match or match[1] == match[2] == "" or request.headers.get("If-Range", tag) != tag:
        return None
    if match[1] == "":
        start, end = max(0, size - int(match[2])), size
    else:
        start, end = int(match[1]), min(size, int(match[2]) + 1 if match[2] else size)
        if match[2] and int(match[2]) < start:
            return None
    if start >= end:
        raise Problem("range-invalid", headers={"Content-Range": f"bytes */{size}"})
    return start, end
