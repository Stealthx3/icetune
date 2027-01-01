# SPDX-License-Identifier: GPL-3.0-or-later
"""The client API's addresses: who may call what, what fits, and the answers."""
import asyncio
import contextlib
import hashlib
import io
import json
import logging
import re
import sqlite3
import time
import traceback
import uuid

from aiohttp import web
from aiohttp.web_protocol import RequestHandler

import icetune
from icetune import api, player, sdk
from icetune.api import limits
from icetune.api.catalogue import Catalogue, compact, may, problem_of
from icetune.api.problems import Problem
from icetune.api.store import Client, Config, Register, digest
from icetune.api.streams import CHUNK, Streams, opened
from icetune.runner.launcher import INSTANCE
from icetune.runtime.channel import CallError
from icetune.runtime.files import FileError
from icetune.runtime.gateway import GatewayError

logger = logging.getLogger("icetune.api")

WHOLE = 25  # seconds until an answer has to begin, whatever it waits for
HEALTH = 2  # seconds to look up the token of whoever asks for the health
STARTING = 30  # seconds in which a missing runner isn't a failure yet
KEEP_ALIVE = 75  # seconds a connection may wait for its next request, or for its first
MAX_BODY = 64 * 1024
MAX_ART = 10 * 1024 * 1024
PICTURE_MEMORY = 64 * 1024 * 1024  # of pictures from addresses that are being sent
ART_TIME = 60  # seconds to send one, so that nobody holds its place for ever
STRANGERS = 32  # tokens that IceTune hasn't met since its start, looked up at once
TOKEN = re.compile(r"Bearer +(itk_[A-Za-z0-9_-]{43})", re.IGNORECASE)
ITEM = re.compile(r"[A-Za-z0-9._~-]{1,256}")
ART = re.compile(r"[A-Za-z0-9_-]{16,128}")
JOB = re.compile(r"[A-Za-z0-9_-]{1,64}")
FORMATS = {"original", "flac", "opus", "mp3", "aac"}
FEATURES = ["search", "browse", "resolve", "metadata", "art"]
NOT_BUILT = [  # method, path, scope
    ("GET", "/items/{id}/segments", "catalogue"),
    ("POST", "/imports", "import"), ("GET", "/imports/{job}", "import"),
    *((method, f"/{jobs}{path}", scope) for jobs, scope in (("downloads", "download"), ("recordings", "record"))
      for method, path in (("POST", ""), ("GET", "/{job}"), ("DELETE", "/{job}"), ("GET", "/{job}/file"),
                           ("POST", "/{job}/confirm"))),
    ("POST", "/recordings/{job}/stop", "record"),
]


# What a request may hold


def parameter(request, name: str) -> str | None:
    values = request.query.getall(name, [])
    if len(values) > 1:
        raise Problem("invalid-request", f"{name}: sent more than once")
    return values[0] if values else None


def fitting(name: str, value, pattern):
    if value is not None and not (isinstance(value, str) and pattern.fullmatch(value)):
        raise Problem("invalid-request", f"{name}: doesn't fit")
    return value


def paging(request) -> dict:
    limit = parameter(request, "limit")
    if limit is not None and not (re.fullmatch(r"[0-9]{1,3}", limit) and 1 <= int(limit) <= 200):
        raise Problem("invalid-request", "limit: must be 1 to 200")
    cursor = parameter(request, "cursor")
    if cursor is not None and not 1 <= len(cursor) <= 1024:
        raise Problem("cursor-invalid")
    return {"limit": int(limit or 50), "cursor": cursor}


async def body(request) -> dict:
    """The JSON object in the body; an empty one without a body."""
    def once(pairs):
        if len(dict(pairs)) < len(pairs):
            raise ValueError
        return dict(pairs)

    try:
        data = await request.read()
    except web.RequestPayloadError:
        raise Problem("invalid-request", "the body broke off") from None
    if not data:
        return {}
    try:
        found = json.loads(data, object_pairs_hook=once)
    except (ValueError, RecursionError):
        found = None
    if not isinstance(found, dict):
        raise Problem("invalid-request", "the body must be a JSON object that names nothing twice")
    return found


class Api:
    def __init__(self, config: Config, register: Register, supervisor):
        self.config, self.register, self.supervisor = config, register, supervisor
        self.catalogue, self.streams = Catalogue(supervisor, register), Streams(config, supervisor)
        self.lists, self.single = limits.Places(limits.LISTS), limits.Places(limits.SINGLE)
        self.pictures = limits.Places(limits.PICTURES, limits.ALL_PICTURES)
        self.holding = 0  # bytes of PICTURE_MEMORY
        self.met, self.strangers = set(), 0  # digests of valid tokens, and how many others are being looked up
        self.began = time.monotonic()

    def app(self) -> web.Application:
        app = web.Application(middlewares=[problems], client_max_size=MAX_BODY)
        app.on_response_prepare.append(common_headers)
        app.router.add_get("/health", self.health)
        v1 = "/api/v1"
        app.router.add_get("/version", self.guarded(self.version, None))
        app.router.add_get(f"{v1}/me", self.guarded(self.me, None))
        app.router.add_get(f"{v1}/connectors", self.guarded(self.connectors))
        app.router.add_get(f"{v1}/search", self.guarded(self.search, places=self.lists))
        app.router.add_get(f"{v1}/browse", self.guarded(self.browse, places=self.lists))
        app.router.add_get(f"{v1}/items/{{id}}", self.guarded(self.item, places=self.single))
        app.router.add_get(f"{v1}/items/{{id}}/metadata", self.guarded(self.metadata, places=self.single))
        app.router.add_post(f"{v1}/items/{{id}}/resolve", self.guarded(self.resolve, "stream", self.single))
        app.router.add_get(f"{v1}/streams/{{stream}}", self.streams.open)
        app.router.add_get(f"{v1}/art/{{art}}", self.guarded(self.art, places=self.pictures))
        for method, path, scope in NOT_BUILT:
            add = app.router.add_get if method == "GET" else lambda p, h, m=method: app.router.add_route(m, p, h)
            add(v1 + path, self.guarded(self.not_built, scope))
        player.add(app)
        return app

    async def client(self, request) -> Client | None:
        values = request.headers.getall("Authorization", [])
        match = TOKEN.fullmatch(values[0].strip()) if len(values) == 1 else None
        if not match:
            return None
        known = digest(match[1])
        stranger = known not in self.met
        if stranger and self.strangers >= STRANGERS:
            raise Problem("rate-limited", "too many unknown tokens", retry_after=1)
        self.strangers += stranger
        try:
            client = await self.config.ask(self.config.client_of, match[1])
        finally:
            self.strangers -= stranger
        if not client or client.id in self.config.out:
            self.met.discard(known)
            return None
        self.met.add(known)
        return client

    def guarded(self, handler, scope: str | None = "catalogue", places: limits.Places | None = None):
        """`handler(request, client)` for clients with the scope, in one of their `places`, and with a limit on the
        whole. It answers, or returns a function that does and may take longer. Operations without a scope don't
        concern a user."""
        async def guard(request):
            async with contextlib.AsyncExitStack() as held:
                answer = await begin(request, held)
                return await answer() if callable(answer) else answer

        async def begin(request, held):
            try:
                async with asyncio.timeout(WHOLE):
                    client = await self.client(request)
                    if not client:
                        raise Problem("token-invalid")
                    if scope and "X-IceTune-User" in request.headers:
                        raise Problem("user-not-allowed")
                    if scope and scope not in client.scopes:
                        raise Problem("scope-missing", f"it needs {scope}")
                    if places:
                        await held.enter_async_context(places.of(client.id))
                    return await handler(request, client)
            except TimeoutError:
                raise Problem("source-failed", f"no answer within {WHOLE} seconds") from None

        return guard

    # Service

    async def health(self, request):
        """An invalid token is treated like none, so that a health check never fails because of its token."""
        runner = "ok" if self.supervisor.launcher else "failed"
        if runner == "failed" and time.monotonic() - self.began < STARTING:
            runner = "starting"
        checks = {"runner": runner}
        for name, instance in self.supervisor.instances.items():
            checks[f"instance:{name}"] = shown_status(instance)
        fine = all(status in ("ok", "disabled") for status in checks.values())
        answer = {"status": runner if runner != "ok" else "ok" if fine else "degraded"}
        with contextlib.suppress(TimeoutError, sqlite3.Error, Problem):
            async with asyncio.timeout(HEALTH):
                if await self.client(request):
                    answer["checks"] = checks
        return web.json_response(answer, status=200 if runner == "ok" else 503)

    async def version(self, _request, _client):
        return web.json_response({"version": icetune.__version__, "api": api.VERSION, "connector_api": sdk.API,
                                  "features": FEATURES})

    async def me(self, _request, client):
        return web.json_response({"id": client.id, "name": client.name, "scopes": list(client.scopes),
                                  "users": "single"})

    async def not_built(self, request, _client):
        fitting("id", request.match_info.get("id"), ITEM)
        fitting("job", request.match_info.get("job"), JOB)
        raise Problem("not-implemented")

    # Catalogue

    async def connectors(self, _request, _client):
        return web.json_response({"connectors": [
            {"instance": name, "connector": it.connector, "name": it.title,
             "version": it.manifest.version if it.manifest else "",
             "capabilities": it.manifest.data["capabilities"] if it.manifest else [],
             "content": it.manifest.data["content"] if it.manifest else [],
             "status": shown_status(it)} for name, it in self.supervisor.instances.items()]})

    async def search(self, request, client):
        q, kinds = parameter(request, "q"), parameter(request, "kind")
        if not q or len(q) > 200 or not q.strip():
            raise Problem("invalid-request", "q: must be 1 to 200 characters")
        instance = fitting("instance", parameter(request, "instance"), INSTANCE)
        return web.json_response(await self.catalogue.search(
            client.id, q, kinds.split(",") if kinds else [], instance, **paging(request)))

    async def browse(self, request, client):
        parent = fitting("parent", parameter(request, "parent"), ITEM)
        instance = fitting("instance", parameter(request, "instance"), INSTANCE)
        if parent and instance:
            raise Problem("invalid-request", "instance: not together with parent")
        return web.json_response(await self.catalogue.browse(client.id, parent, instance, **paging(request)))

    async def item(self, request, _client):
        return web.json_response(await self.catalogue.item(fitting("id", request.match_info["id"], ITEM)))

    async def metadata(self, request, _client):
        return web.json_response(await self.catalogue.metadata(fitting("id", request.match_info["id"], ITEM)))

    async def art(self, request, _client):
        size = parameter(request, "size")  # checked only: IceTune has one size of each image
        if size is not None and not (re.fullmatch(r"[0-9]{2,4}", size) and 32 <= int(size) <= 2048):
            raise Problem("invalid-request", "size: must be 32 to 2048")
        found = await self.register.ask(self.register.art, fitting("art", request.match_info["art"], ART))
        instance = found and self.supervisor.instances.get(found[0])
        if not instance or instance.connector != found[2]:
            raise Problem("not-found")
        place = found[1]
        if place.startswith("/"):
            art = await self.picture_of(instance, place[1:])
            if isinstance(art, sdk.Url):
                return await self.outside_art(request, instance, art)
            place = art.path
        try:
            file, stat = await opened(instance.folder, place)
        except (FileError, OSError):
            raise Problem("source-failed", "the image can't be read", source=instance.name) from None
        whole = False
        try:
            first = await asyncio.to_thread(file.read, CHUNK)
            if stat.st_size > MAX_ART or not (kind := image_type(first)):
                raise Problem("source-failed", "not an image IceTune serves", source=instance.name)
            version = hashlib.sha256(f"{stat.st_ino} {stat.st_size} {stat.st_mtime_ns}".encode())
            response = art_response(request, kind, version, stat.st_size)
            if request.method == "HEAD" or response.status == 304:
                return response
            whole = True
            return lambda: send_art(request, response, file, first)
        except OSError:
            raise Problem("source-failed", "the image can't be read", source=instance.name) from None
        finally:
            if not whole:
                file.close()

    async def picture_of(self, instance, key: str) -> sdk.File | sdk.Url:
        """Where an item's artwork is now, from its connector."""
        try:
            item = await instance.item(key)
        except CallError as err:
            if err.kind in ("gone", "not-found", "no-source"):
                raise Problem("not-found") from None
            raise problem_of(err, instance.name) from None
        if not item.art:
            raise Problem("not-found")
        return item.art

    async def outside_art(self, request, instance, art: sdk.Url):
        """Fetched whole, because only then is it known to be a picture of a fitting size."""
        try:
            data = await instance.line.picture(art.url, art.headers)
        except GatewayError as err:
            instance.log(f"a picture from an address: {err.reason}")
            raise Problem("source-failed", str(err), source=instance.name) from None
        if not (kind := image_type(data)):
            raise Problem("source-failed", "not an image IceTune serves", source=instance.name)
        response = art_response(request, kind, hashlib.sha256(data), len(data))
        if request.method == "HEAD" or response.status == 304:
            return response
        if self.holding + len(data) > PICTURE_MEMORY:
            raise Problem("rate-limited", "too many pictures at once", retry_after=5)

        async def send():
            self.holding += len(data)
            try:
                file = io.BytesIO(data)
                return await send_art(request, response, file, file.read(CHUNK))
            finally:
                self.holding -= len(data)

        return send

    # Playback

    async def resolve(self, request, client):
        id, asked = fitting("id", request.match_info["id"], ITEM), await body(request)
        fitting("instance", asked.get("instance"), INSTANCE)  # a wish only, and an item has one source until F2
        format = asked.get("format", "original")
        if not isinstance(format, str) or format not in FORMATS:
            raise Problem("invalid-request", "format: doesn't fit")
        known = await self.catalogue.known(id)
        if format != "original":
            raise Problem("format-unavailable", "this version serves the original only")
        source = self.catalogue.source(known)
        instance = self.supervisor.instances[source.instance]
        if not may(instance, "resolve"):
            raise Problem("no-source", "its connector can't play")
        stream = await self.catalogue.ask(source, lambda it: it.resolve(source.key))
        shown = compact(stream.format)
        return web.json_response(self.streams.add(client.id, instance, source.key, stream)
                                 | {"source_format": shown, "format": shown})


def art_response(request, kind: str, version, size: int) -> web.StreamResponse:
    """Without the picture: that is missing when the app has this version already."""
    tag = f'"{version.hexdigest()[:32]}"'
    headers = {"ETag": tag, "Cache-Control": "private, max-age=86400", "Content-Security-Policy": "default-src 'none'"}
    asked = [t.strip().removeprefix("W/") for t in request.headers.get("If-None-Match", "").split(",")]
    if tag in asked or asked == ["*"]:
        return web.Response(status=304, headers=headers)
    response = web.StreamResponse(headers=headers | {"Content-Type": kind})
    response.content_length = size
    return response


async def send_art(request, response, file, piece):
    """In pieces, so that many pictures at once take little memory. One that isn't complete is cut off."""
    transport, left = request.transport, response.content_length
    with file:
        try:
            async with asyncio.timeout(ART_TIME):
                await response.prepare(request)
                while piece := piece[:left]:
                    await response.write(piece)
                    left -= len(piece)
                    piece = await asyncio.to_thread(file.read, CHUNK) if left else b""
                if left:
                    raise OSError("the file became shorter")
                await response.write_eof()
        except OSError:  # also when the time is up, or the app left
            if transport:
                transport.abort()
    return response


def shown_status(instance) -> str:
    return "disabled" if instance.status == "stopped" else instance.status


def image_type(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return "image/webp" if data[:4] == b"RIFF" and data[8:12] == b"WEBP" else None


@web.middleware
async def problems(request, handler):
    """Turn everything that goes wrong into the contract's documents."""
    try:
        return await handler(request)
    except Problem as problem:
        return problem.response()
    except web.HTTPMethodNotAllowed as err:
        return Problem("method-not-allowed", headers={"Allow": ", ".join(sorted(err.allowed_methods))}).response()
    except web.HTTPNotFound:
        return Problem("not-found", "no such address").response()
    except web.HTTPException as err:
        return Problem("invalid-request", err.reason).response()
    except ConnectionError:
        raise
    except Exception:
        occurrence = f"urn:uuid:{uuid.uuid4()}"
        # The route, not the address: that may hold a stream's id.
        route = request.match_info.route.resource
        logger.error("%s at %s %s:\n%s", occurrence, request.method, route and route.canonical, traceback.format_exc())
        return Problem("internal-error", occurrence=occurrence).response()


async def common_headers(_request, response):
    add_headers(response)


def add_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Server"] = "IceTune"
    response.headers.setdefault("Cache-Control", "no-store")
    return response


# Below the API. aiohttp answers some requests before any of the above sees them, in plain text, and quotes them in its
# answer or the log. They can hold a token.


class Connection(RequestHandler):
    __slots__ = ()

    def handle_error(self, request, status=500, exc=None, message=None):
        if status >= 500:
            logger.error("outside the API:", exc_info=exc)
        else:
            logger.debug("a malformed request: %s", type(exc).__name__)
        if request.writer.output_size > 0:
            raise ConnectionError("part of another answer was sent already")
        problem = Problem("internal-error") if status >= 500 else Problem("invalid-request", "not a valid HTTP request")
        response = add_headers(problem.response())
        response.force_close()
        return response


class Connections(web.Server):
    def __call__(self):
        return Connection(self, loop=self._loop, **self._kwargs)


class Runner(web.AppRunner):
    """Serves the app. Without an access log: a stream's address is a key to it."""

    def __init__(self, app, **kwargs):
        super().__init__(app, **{"access_log": None, "keepalive_timeout": KEEP_ALIVE} | kwargs)

    async def _make_server(self):
        made = await super()._make_server()

        async def handle(request):
            if request.headers.get("Expect", "100-continue").lower() != "100-continue":
                return add_headers(Problem("invalid-request", "Expect: only 100-continue is known").response())
            return await made.request_handler(request)

        return Connections(handle, request_factory=made.request_factory, loop=made._loop,
                           handler_cancellation=made.handler_cancellation, **made._kwargs)
