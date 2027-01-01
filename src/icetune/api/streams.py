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
from icetune.runtime.gateway import GatewayError

logger = logging.getLogger("icetune.api")

IDLE = 30 * 60
LIFE = 24 * 3600
MAX_OPEN = 4  # responses at once for one address
MAX_OPEN_CLIENT = 32  # and for all addresses of one client
MAX_OPEN_INSTANCE, MAX_OPEN_OUTSIDE = 64, 256  # from addresses: for one instance, and for all. Each is a connection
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
PART = re.compile(r"bytes ([0-9]{1,18})-([0-9]{1,18})/([0-9]{1,18})")
UNFIT_RANGE = re.compile(r"bytes \*/([0-9]{1,18})")
MEDIA = {"flac": "audio/flac", "ogg": "audio/ogg", "mp4": "audio/mp4", "m4a": "audio/mp4", "mpeg": "audio/mpeg",
         "mp3": "audio/mpeg", "adts": "audio/aac", "aac": "audio/aac", "wav": "audio/wav", "webm": "audio/webm"}
BY_CODEC = {"flac": "audio/flac", "mp3": "audio/mpeg", "aac": "audio/aac", "opus": "audio/ogg", "vorbis": "audio/ogg"}
# What a source may call its audio, and what IceTune then calls it.
SAID = {f"audio/{said}": ours for ours, names in {
    "audio/mpeg": ("mpeg", "mp3", "mpeg3", "x-mpeg", "x-mp3", "x-mpeg-3", "mpg", "mpa"),
    "audio/aac": ("aac", "aacp", "x-aac", "x-hx-aac-adts", "x-scpls-aac"),
    "audio/ogg": ("ogg", "opus", "vorbis", "x-ogg", "x-opus+ogg", "x-vorbis+ogg"),
    "audio/flac": ("flac", "x-flac"), "audio/mp4": ("mp4", "m4a", "x-m4a", "mp4a-latm"),
    "audio/wav": ("wav", "x-wav", "wave", "vnd.wave", "x-pn-wav"), "audio/webm": ("webm",),
}.items() for said in names} | {"application/ogg": "audio/ogg"}
UNSAID = {"", "application/octet-stream", "binary/octet-stream", "application/x-download",
          "application/force-download", "application/unknown"}  # the source doesn't know, so its first bytes count
START = 12  # bytes that tell the kind


def media_type(format: sdk.Format) -> str:
    """Always one of ours: with the connector's own text, it could make IceTune serve a web page."""
    found = MEDIA.get(format.container) if format.container else BY_CODEC.get(format.codec)
    return found or "application/octet-stream"


def sniffed(data: bytes) -> str | None:
    """The kind of audio that begins like this."""
    if data.startswith(b"ID3") or len(data) > 1 and data[0] == 0xff and data[1] & 0xe6 in (0xe2, 0xe4):
        return "audio/mpeg"
    if len(data) > 1 and data[0] == 0xff and data[1] & 0xf6 == 0xf0:
        return "audio/aac"
    for start, kind in ((b"OggS", "audio/ogg"), (b"fLaC", "audio/flac"), (b"\x1a\x45\xdf\xa3", "audio/webm")):
        if data.startswith(start):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    return "audio/mp4" if data[4:8] == b"ftyp" else None


def source_format(format: sdk.Format) -> str:
    return f"{format.codec}/{format.container or '-'}/{format.bitrate or '-'}"


@dataclass(eq=False)
class Response:
    transport: object
    waiting: float | None = None  # since when a piece of at most CHUNK is waiting for the listener to take it
    instance: object = None  # whose connection to a server it holds


@dataclass(frozen=True)
class Whole:
    """What an address led to. Parts of two different files must not be put together."""

    kind: str
    size: int | None
    version: str | None  # the source's own word for it

    @property
    def tag(self) -> str | None:
        """Ours: an app doesn't need to see the source's."""
        if self.version is None:
            return None
        return f'"{hashlib.sha256(self.version.encode("utf-8", "surrogateescape")).hexdigest()[:32]}"'

    def fits(self, part: "Whole") -> bool:
        return (self.kind, self.version) == (part.kind, part.version) and self.size in (None, part.size)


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
    whole: "Whole | None" = None  # the file behind an address, as the app last saw it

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
        self.outside = set()  # those that come from addresses, of all clients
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
        serve = {sdk.Held: self._held, sdk.Url: self._address}.get(type(entry.stream.source), self._file)
        if request.method == "HEAD":
            return await serve(request, entry, None)
        if entry.open >= MAX_OPEN:
            raise Problem("rate-limited", f"{MAX_OPEN} responses are open for this address")
        responses, mine = self.open_of[entry.client], Response(request.transport)
        if len(responses) >= MAX_OPEN_CLIENT:
            self.make_room(responses)
        if serve == self._address:
            mine.instance = entry.instance
            of = sum(r.instance is entry.instance for r in self.outside)
            if of >= MAX_OPEN_INSTANCE or len(self.outside) >= MAX_OPEN_OUTSIDE:
                self.make_room(responses & self.outside, "too many responses from other servers are open")
            self.outside.add(mine)
        entry.open += 1
        responses.add(mine)
        if not self.asking or self.asking.done():
            self.asking = asyncio.create_task(self.keep_asking())
        try:
            return await serve(request, entry, mine)
        finally:
            entry.open -= 1
            responses.discard(mine)
            self.outside.discard(mine)
            entry.used = clock()

    def make_room(self, responses: set[Response], full=f"{MAX_OPEN_CLIENT} responses are open for this client"):
        """End the response whose listener has needed longest for one piece, by taking nothing or very little. Players
        that were left paused would otherwise lock their client out until their addresses end. One that goes on later
        asks again or resolves again."""
        stalled = [r for r in responses if r.waiting is not None and clock() - r.waiting >= STALLED]
        if not stalled:
            raise Problem("rate-limited", full)
        longest = min(stalled, key=lambda r: r.waiting)
        for known in (responses, self.outside, *self.open_of.values()):
            known.discard(longest)
        if longest.transport:
            longest.transport.abort()

    def _headers(self, entry):
        return {"Content-Type": media_type(entry.stream.format), "Referrer-Policy": "no-referrer",
                "X-IceTune-Source-Format": source_format(entry.stream.format),
                "Content-Security-Policy": "default-src 'none'; sandbox"}

    async def _send(self, request, entry, mine, response, pieces, leave=None):
        """Send audio until it ends, the listener leaves or the address ends. A response that isn't complete is cut off,
        so that a player can tell. `leave` stops a source that is silent when the listener has left."""
        try:
            await response.prepare(request)
        except ConnectionError:
            return response  # the listener left before the audio came
        transport = request.transport

        async def watch():
            try:
                while self.allowed(entry):
                    if leave and transport and transport.is_closing():
                        leave()
                        return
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

    async def _address(self, request, entry, mine):
        """One connection to the source for each listener, read only as fast as that listener takes it. Nothing of the
        request goes there but a range, and nothing of the answer comes back but the audio and its size."""
        headers, live = self._headers(entry), entry.stream.live
        if request.method == "HEAD":  # costs the source nothing
            return web.StreamResponse(headers=headers)
        span = None if live else span_of(request)
        condition, whole = request.headers.get("If-Range"), entry.whole
        if condition and not (whole and whole.tag == condition):
            span = None
        try:
            async with contextlib.AsyncExitStack() as held, asyncio.timeout(FIRST_BYTE) as patience:
                try:
                    found = await self._ask(held, entry, span)
                except Changed:
                    if not condition:
                        raise
                    found = await self._ask(held, entry, None)  # the app has said that it then wants all of it
                patience.reschedule(None)
                response = web.StreamResponse(status=206 if found.part else 200, headers=headers)
                response.headers["Content-Type"] = found.whole.kind
                if not live:
                    response.content_length = found.length
                    if found.parts:
                        response.headers["Accept-Ranges"] = "bytes"
                    if found.whole.tag:
                        response.headers["ETag"] = found.whole.tag
                if found.part:
                    start, end = found.part
                    response.headers["Content-Range"] = f"bytes {start}-{end - 1}/{found.whole.size}"
                return await self._send(request, entry, mine, response, found.pieces(), found.leave)
        except GatewayError as err:
            entry.instance.log(f"audio from an address: {err.reason}")
            raise Problem("source-failed", str(err), source=entry.instance.name) from None
        except TimeoutError:
            entry.instance.log(f"audio from an address: none within {FIRST_BYTE} seconds")
            raise Problem("source-failed", "no audio came", source=entry.instance.name) from None

    async def _ask(self, held, entry, span) -> "Found":
        """The source's answer, checked, with its first bytes. `held` closes it. Raises GatewayError and Problem."""
        source = entry.stream.source
        content = await entry.instance.line.content(source.url, source.headers, span and f"bytes={span[0]}-{span[1]}")
        held.callback(content.close)
        if content.status == 416 and span:
            size = UNFIT_RANGE.fullmatch(content.headers.get("Content-Range", ""))
            size = size[1] if size else entry.whole and entry.whole.size
            raise Problem("range-invalid", headers={} if size is None else {"Content-Range": f"bytes */{size}"})
        if content.status not in (200, 206):
            raise GatewayError(f"the source answered {content.status}", f"the source answered {content.status}")
        part, size = None, content.length
        if content.status == 206:
            part, size = part_of(content, span)
        audio = await held.enter_async_context(contextlib.aclosing(content.pieces()))
        first, more = b"", True
        kind = said_kind(content.headers.get("Content-Type", ""))
        from_start = not part or part[0] == 0
        while more and len(first) < (START if from_start and not kind else 1):
            piece = await anext(audio, b"")
            first, more = first + piece, bool(piece)
        if not first:
            raise GatewayError("the source sent nothing", "no audio came")
        if not kind:
            kind = guessed_kind(first, entry) if from_start else entry.whole and entry.whole.kind
            if not kind and not from_start:
                kind = known_kind(entry.stream.format)
        if not kind:
            raise GatewayError("the source sent something that isn't audio", "the source sent no audio")
        whole = Whole(kind, size, content.version)
        if part and entry.whole and not entry.whole.fits(whole):
            content.close()
            raise Changed("the file behind the address has changed", "the source's file has changed")
        if not part or not entry.whole:
            entry.whole = whole
        return Found(entry, whole, part, part[1] - part[0] if part else size, bool(part) or content.parts, first, audio,
                     content)

    async def _file(self, request, entry, mine):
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


class Changed(GatewayError):
    """A part belongs to another file than what the app has."""


@dataclass
class Found:
    """What an address answered, once it is known to be audio."""

    entry: Entry
    whole: Whole
    part: tuple[int, int] | None  # start and end
    length: int | None
    parts: bool  # whether the source can send parts
    first: bytes
    audio: object
    content: object
    left: bool = False  # whether the listener has

    def leave(self):
        self.left = True
        self.content.close()

    def log(self, text):
        if not self.left:
            self.entry.instance.log(f"audio from an address: {text}")

    async def pieces(self):
        """As many bytes as the source announced. Fewer are an error, and more aren't passed on."""
        left, piece = self.length, self.first
        try:
            while piece:
                if left is not None:
                    piece = piece[:left]
                    left -= len(piece)
                yield piece
                if left == 0:
                    return
                piece = await anext(self.audio, b"")
        except GatewayError as err:
            self.log(err.reason)
            raise OSError("the source failed") from None
        if left:
            self.log(f"it ended {left} bytes too early")
            raise OSError("the source sent too little")


def said_kind(said: str) -> str | None:
    """What the source calls it, in IceTune's words; None if it doesn't know. Raises GatewayError if it isn't audio."""
    said = said.partition(";")[0].strip().lower()
    if said in UNSAID:
        return None
    if said not in SAID:
        shown = said if re.fullmatch(r"[a-z0-9.+-]{1,40}/[a-z0-9.+-]{1,60}", said) else "something odd"
        raise GatewayError(f"the source sent {shown}, not audio that IceTune knows", "the source sent no audio")
    return SAID[said]


def known_kind(format: sdk.Format) -> str | None:
    found = media_type(format)
    return None if found == "application/octet-stream" else found


def guessed_kind(first: bytes, entry: Entry) -> str | None:
    """By its first bytes, else by what the connector said, unless it is text such as a web page or a playlist."""
    if first.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] in (b"<", b"#", b"{", b"["):
        return None
    return sniffed(first) or known_kind(entry.stream.format)


def span_of(request) -> tuple[str, str] | None:
    """The one range of bytes that a request asks for. Anything else is ignored, as HTTP allows."""
    match = RANGE.fullmatch(request.headers.get("Range", "").strip())
    if not match or match[1] == match[2] == "" or match[1] and match[2] and int(match[2]) < int(match[1]):
        return None
    return match[1], match[2]


def part_of(content, span) -> tuple[tuple[int, int], int]:
    """Start and end of the part that the source sent, and the size of the whole. Raises GatewayError unless it is what
    was asked for; a shorter one is allowed."""
    said = content.headers.getall("Content-Range", [])
    match = PART.fullmatch(said[0].strip()) if len(said) == 1 and span else None
    if match:
        start, end, size = int(match[1]), int(match[2]) + 1, int(match[3])
        asked = int(span[0]) if span[0] else max(0, size - int(span[1]))
        last = min(size, int(span[1]) + 1) if span[0] and span[1] else size
        if start == asked and start < end <= last and content.length in (None, end - start):
            return (start, end), size
    raise GatewayError("the source sent another part than IceTune asked for", "the source sent a wrong part")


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
