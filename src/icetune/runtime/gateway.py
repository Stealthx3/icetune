# SPDX-License-Identifier: GPL-3.0-or-later
"""The egress gateway: every request that leaves IceTune is made here (docs/EGRESS.md). Connectors have no network. They
ask for a request over their channel (`fetch`); IceTune makes the ones for audio and pictures itself (`content`).

Each layer refuses on its own: the address text and what the manifest declares (`urls.check`), the addresses a name
leads to (`Line.resolve`), and the socket just before it connects (`Gateway.socket`)."""
import asyncio
import base64
import binascii
import contextlib
import errno
import functools
import ipaddress
import logging
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from urllib.parse import urljoin

import aiohttp
from aiohttp.abc import AbstractResolver
from yarl import URL

from icetune.addresses import HOME_NETWORKS
from icetune.manifest import Manifest
from icetune.runtime import results, urls

logger = logging.getLogger("icetune.gateway")

AGENT = "IceTune (+https://github.com/Stealthx3/icetune)"
METHODS = ("GET", "HEAD", "POST")
REDIRECTS, MAX_REDIRECTS = {301, 302, 303, 307, 308}, 5
PIECE = 256 * 1024
READ_AHEAD = 64 * 1024  # of one answer, before it is asked for
MAX_HEADERS, MAX_HEADER, MAX_HEADER_BYTES = 100, 8190, 32 * 1024  # of an answer: how many, each, and all together
CONNECT = 5  # seconds for one round over the addresses of a name
MAX_ADDRESSES = 3  # of one name. aiohttp tries them again with one fewer each time, so this makes 6 connections at most
MAX_CONNECTIONS, SHARE = 32, 16  # to one address at once: from all instances together, and from one
IDLE = 15  # seconds that a connection is kept for the next request. It counts as one of these meanwhile
LOOKUP, LOOKUPS = 5, 2  # seconds for a name, and names looked up at once for each instance

FETCH_TIME, MAX_FETCHES = 15, 64  # seconds in all; at once for IceTune. Each instance has channel.MAX_ASKS of its own
MAX_SENT, MAX_FETCHED = 256 * 1024, 2 * 1024 * 1024

FIRST_BYTE = 25  # as in the client API
SILENCE = 30
SLOWEST, WINDOW = 500, 30  # bytes a second, over so many seconds of waiting for the source
PICTURE_TIME, MAX_PICTURE = 20, 10 * 1024 * 1024
MAX_PICTURES, PICTURES = 4, 2  # at once: for IceTune, and for one instance

OWN_EVERY, OWN_RETRY = 300, 30  # seconds until the home's name is looked up again, and after a failure
UNREACHABLE = "the address can't be reached"
CUT_OFF = "IceTune can't use the network until its administrator has looked at the panel"
UNKNOWN = ("IceTune doesn't know your home's public address. A hostile source could make it open what your router "
           "shows there, such as its own sign-in page or a forwarded port. {} (docs/EGRESS.md). If the address changes "
           "and has no name, this stays possible; then make sure that your router shows nothing there.")
UNSET = UNKNOWN.format("Put that address, or a DynDNS name that leads to it, into ICETUNE_OWN_NETWORKS")
# A range that holds one of these and more is a typing mistake, such as /8 for /12: it would block much of the internet.
LOCAL = [n for n in HOME_NETWORKS if n.version == 4] + [ipaddress.ip_network(n) for n in (
    "127.0.0.0/8", "169.254.0.0/16")]  # pii-scan: allow (everybody's)
WRONG = "wrong setting: ICETUNE_OWN_NETWORKS: must be {}. Until it is right, connectors reach nothing."


class GatewayError(Exception):
    """A request that wasn't made or didn't work. The text is for the connector and callers, and the same for everything
    that could tell them about the home network; `reason` is for IceTune's log, and `at_home` for the administrator."""

    def __init__(self, reason: str, text: str = UNREACHABLE, at_home: bool = False):
        super().__init__(text)
        self.reason, self.at_home = reason, at_home


class Told(OSError):
    """An error of IceTune's own making, whose text names hosts and IP addresses at most."""

    at_home = False

    def leading_home(self, yes: bool) -> "Told":
        self.at_home = yes
        return self


def broken(err: Exception, host: str) -> str:
    """For the log. aiohttp's own texts may hold the whole address, with a token that the connector got when it signed
    in and that IceTune can't know."""
    cause = getattr(err, "os_error", err)
    kind = type(err).__name__
    return f"{kind} at {host}: {cause.strerror}" if isinstance(cause, Told) else f"{kind} at {host}"


# Names


def lookup(name: str) -> list[str]:
    """Asks the system's resolver, and blocks. The final dot keeps it from adding a search domain."""
    found = socket.getaddrinfo(name + ".", None, socket.AF_INET, socket.SOCK_STREAM)
    return list(dict.fromkeys(entry[4][0] for entry in found))


async def look_up(ask, name: str, places: asyncio.Semaphore) -> list[str]:
    """A lookup can't be stopped, so each has a thread of its own and keeps its place until that really ends. A name
    server that never answers then costs only the instance that asked."""
    try:
        async with asyncio.timeout(LOOKUP):
            await places.acquire()
            return await asyncio.shield(in_thread(ask, name, places.release))
    except TimeoutError:
        raise Told(errno.ETIMEDOUT, f"no answer about {name} from the name server") from None


def in_thread(work, name: str, done) -> asyncio.Future:
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def settle(result, err):
        done()
        if err:
            future.set_exception(Told(errno.ENOENT, f"{name}: {err}"))
            future.exception()  # seen, even if nobody waits for it any more
        else:
            future.set_result(result)

    def run():
        try:
            outcome = work(name), None
        except Exception as err:
            outcome = None, err
        with contextlib.suppress(RuntimeError):  # IceTune has ended meanwhile
            loop.call_soon_threadsafe(settle, *outcome)

    try:
        threading.Thread(target=run, name="lookup", daemon=True).start()
    except RuntimeError:
        done()
        raise Told(errno.EAGAIN, "no thread left for a lookup") from None
    return future


# The home's own networks


def interfaces(path="/proc/net/route") -> list:
    """The IPv4 networks that IceTune is connected to directly. In a container that is Docker's, not the home's."""
    found = []
    with open(path) as f:
        for line in f.readlines()[1:]:
            _, destination, _, flags, _, _, _, mask, *_ = line.split()
            if int(flags, 16) & 2 or not int(mask, 16):  # behind a router, or the default route
                continue
            # /proc shows the four bytes as one number of this machine
            network, mask = (ipaddress.IPv4Address(socket.ntohl(int(n, 16))) for n in (destination, mask))
            found.append(ipaddress.ip_network(f"{network}/{mask}", strict=False))
    return found


class Own:
    """Networks that are never reached although their addresses may be public: IceTune's own interfaces', and what the
    administrator names in ICETUNE_OWN_NETWORKS as addresses, networks or host names."""

    def __init__(self, networks=(), names=(), problem: str | None = None, ask=lookup, connected=interfaces):
        self.networks, self.names, self.problem = list(networks), list(names), problem
        self.ask, self.connected = ask, connected
        self.found, self.at = {}, {}  # of each name: its addresses, and the ones before; when it was looked up
        self.failing = set()
        self.near, self.next, self.unread = [], 0.0, None
        self.places, self.lock = asyncio.Semaphore(LOOKUPS), asyncio.Lock()

    @classmethod
    def of(cls, env, **more) -> "Own":
        networks, names = [], []
        for part in env.get("ICETUNE_OWN_NETWORKS", "").replace(",", " ").split():
            try:
                network = ipaddress.ip_network(part, strict=False)
                networks.append(network)
                if network.version == 4 and network.prefixlen and any(
                        local != network and local.subnet_of(network) for local in LOCAL):
                    return cls(problem=WRONG.format(f"your own networks, but {part} holds private addresses and public "
                                                    "ones. Its size may be a typing mistake"), **more)
            except ValueError:
                if not urls.NAME.fullmatch(part.lower()):
                    return cls(problem=WRONG.format("addresses, networks or host names, separated by commas"), **more)
                names.append(part.lower())
        if any(network.prefixlen == 0 for network in networks):
            return cls(problem=WRONG.format("your networks, not every address"), **more)
        return cls(networks, names, **more)

    def cut_off(self) -> str | None:
        """Why connectors reach nothing at all, for the administrator."""
        if self.problem or self.unread:
            return self.problem or self.unread
        missing = [name for name in self.names if name not in self.found]
        if missing and self.next:
            return (f"ICETUNE_OWN_NETWORKS: {missing[0]} has no address right now. Until it has one, connectors reach "
                    "nothing.")
        return None

    def home(self) -> list[dict]:
        """The public IPv4 addresses that are taken for the home's. IceTune can't notice an old or wrong one, but a
        person can."""
        shown = [{"address": str(address), "name": name, "at": self.at[name]} for name, (now, _) in self.found.items()
                 for address in sorted(now, key=str) if address.version == 4 and urls.public(address)]
        return shown + [{"address": str(network).removesuffix("/32"), "name": None, "at": None}
                        for network in self.networks if network.version == 4 and urls.public(network.network_address)]

    def warning(self) -> str | None:
        """For the administrator: that, or why the home isn't protected yet. Only a public IPv4 address protects it."""
        if why := self.cut_off():
            return why
        if self.home():
            return None
        led = {name: self.found[name][0] for name in self.names if name in self.found}
        if not self.networks and not self.names:
            return UNSET
        for name in self.names:
            if name not in led:
                return UNKNOWN.format(f"It hasn't looked up {name} yet, which takes a few seconds after a start")
            return UNKNOWN.format(
                f"ICETUNE_OWN_NETWORKS has no public IPv4 address: {name} leads to {', '.join(map(str, led[name]))}. "
                "Your own name server may answer that only at home; add the public address, or a name that it doesn't "
                "know")
        return UNKNOWN.format("ICETUNE_OWN_NETWORKS has no public IPv4 address. Add yours, or a DynDNS name that leads "
                              "to it")

    async def keep(self):
        """Look the names up from the start on, and again and again, so that no request finds them missing."""
        while self.names and not self.problem:
            with contextlib.suppress(GatewayError):
                await self.refresh()
            await asyncio.sleep(max(self.next - time.monotonic(), 0) or OWN_RETRY)

    async def refresh(self):
        """Before every request. Raises GatewayError while it isn't known what must not be reached."""
        if self.problem:
            raise GatewayError(self.problem, CUT_OFF)
        async with self.lock:
            if time.monotonic() >= self.next:
                try:
                    self.near = self.connected()
                    self.unread = None
                except (OSError, ValueError) as err:
                    self.unread = f"IceTune can't read its own networks, so connectors reach nothing: {err}"
                    raise GatewayError(self.unread, CUT_OFF) from None
                answers = await asyncio.gather(*(look_up(self.ask, name, self.places) for name in self.names),
                                               return_exceptions=True)
                failed = False
                for name, answer in zip(self.names, answers, strict=True):
                    if isinstance(answer, OSError):
                        if name not in self.failing:
                            logger.warning("ICETUNE_OWN_NETWORKS: %s", answer.strerror)
                        self.failing.add(name)
                        failed = True
                    elif isinstance(answer, BaseException):
                        raise answer
                    else:
                        new = {ipaddress.ip_address(a) for a in answer}
                        self.found[name], self.at[name] = (new, self.found.get(name, (new,))[0]), time.time()
                        self.failing.discard(name)
                self.next = time.monotonic() + (OWN_RETRY if failed else OWN_EVERY)
        if missing := [name for name in self.names if name not in self.found]:
            raise GatewayError(f"ICETUNE_OWN_NETWORKS: {missing[0]} has no address yet", CUT_OFF)

    def holds(self, address) -> bool:
        return (any(address in network for network in [*self.near, *self.networks])
                or any(address in addresses for pair in self.found.values() for addresses in pair))


# Requests


class Gateway:
    """One for IceTune. What it holds is shared by all instances; each has a `Line` of its own."""

    def __init__(self, own: Own | None = None, ask=lookup):
        self.own, self.ask = own or Own(), ask
        self.fetches, self.pictures = asyncio.Semaphore(MAX_FETCHES), asyncio.Semaphore(MAX_PICTURES)
        self.sockets = []  # (address, line, socket) of every connection

    @functools.cached_property
    def tls(self) -> ssl.SSLContext:
        context = ssl.create_default_context()
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return context

    def line(self, manifest: Manifest, settings: dict, secrets: list[str], tokens=()) -> "Line":
        return Line(self, manifest, settings, secrets, tokens)

    def permitted(self, address: str, port: int) -> bool:
        """IPv6 is off: a home's prefix is public and changes, and a provider's own way of carrying IPv4 inside IPv6
        can't be told from other addresses."""
        try:
            address = ipaddress.ip_address(address)
        except ValueError:
            return False
        return (address.version == 4 and urls.public(address) and port not in urls.BLOCKED_PORTS
                and not self.own.holds(address))

    def at_home(self, addresses: list[str]) -> bool:
        """Whether one of them is in the home network, as far as IceTune knows it."""
        for text in addresses:
            with contextlib.suppress(ValueError):  # not an address at all
                address = ipaddress.ip_address(text)
                if urls.at_home(address) or self.own.holds(address):
                    return True
        return False

    def passing(self, addresses: list[str], port: int) -> list[str]:
        """Of a name's addresses. Dropping the others is enough, because the connection goes to one of these."""
        return [address for address in addresses if self.permitted(address, port)][:MAX_ADDRESSES]

    def socket(self, info, line) -> socket.socket:
        """aiohttp calls this with the address it is about to connect to, also for one written as numbers."""
        family, kind, protocol, _, (address, port, *_) = info
        if family != socket.AF_INET or not self.permitted(address, port):
            raise Told(errno.EPERM, f"{address} port {port} must not be reached").leading_home(self.at_home([address]))
        self.sockets = [entry for entry in self.sockets if entry[2].fileno() >= 0]
        of = [owner for at, owner, _ in self.sockets if at == address]
        if len(of) >= MAX_CONNECTIONS or of.count(line) >= SHARE:
            raise Told(errno.EAGAIN, f"{len(of)} connections to {address} are open, {of.count(line)} of this connector")
        made = socket.socket(family, kind, protocol)
        self.sockets.append((address, line, made))
        return made


@dataclass(frozen=True)
class Wish:
    """What a connector asks for, checked."""

    method: str
    url: str
    headers: dict
    body: bytes | None

    @classmethod
    def of(cls, args, named=()) -> "Wish":
        def unfit(text):
            return GatewayError(text, text)

        if not isinstance(args, dict) or args.get("method") not in METHODS:
            raise unfit(f"the method must be one of {', '.join(METHODS)}")
        try:
            headers = results.headers(args.get("headers"), named)
        except results.ResultError as err:
            raise unfit(str(err)) from None
        body = args.get("body")
        if body is not None:
            if args["method"] != "POST":
                raise unfit("only POST has a body")
            try:
                body = base64.b64decode(body, validate=True)
            except (TypeError, ValueError, binascii.Error):
                raise unfit("the body isn't readable") from None
            if len(body) > MAX_SENT:
                raise unfit(f"the body is over {MAX_SENT // 1024} KiB")
        return cls(args["method"], args.get("url"), headers, body)


class Line(AbstractResolver):
    """One instance's way out: its own connections, its own lookups, and what its manifest declares."""

    def __init__(self, gateway: Gateway, manifest: Manifest, settings: dict, secrets: list[str], tokens=()):
        self.gateway, self.manifest, self.settings = gateway, manifest, settings
        self.secrets, self.tokens = secrets, tokens
        self.places, self.pictures = asyncio.Semaphore(LOOKUPS), asyncio.Semaphore(PICTURES)
        self.client = None
        # Whether the last request failed because it leads into the home network: of the connector, and for an app.
        self.at_home = self.content_at_home = False

    def session(self) -> aiohttp.ClientSession:
        if not self.client:
            self.client = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(
                    resolver=self, use_dns_cache=False, family=socket.AF_INET, ssl=self.gateway.tls,
                    socket_factory=lambda info: self.gateway.socket(info, self), happy_eyeballs_delay=None, limit=0,
                    keepalive_timeout=IDLE),
                cookie_jar=aiohttp.DummyCookieJar(), trust_env=False, read_bufsize=READ_AHEAD,
                max_line_size=MAX_HEADER, max_field_size=MAX_HEADER, max_headers=MAX_HEADERS,
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=CONNECT))
        return self.client

    async def close(self):
        if self.client:
            await self.client.close()

    async def resolve(self, host, port=0, family=socket.AF_INET):
        """aiohttp's question for a name's addresses. It connects to one of these and never asks again."""
        found = await look_up(self.gateway.ask, host, self.places)
        good = self.gateway.passing(found, port)
        if not good:
            led = ", ".join(found[:5]) or "no address"
            raise Told(errno.EPERM, f"{host} leads to {led}, which must not be reached").leading_home(
                self.gateway.at_home(found))
        return [{"hostname": host, "host": address, "port": port, "family": socket.AF_INET, "proto": 0,
                 "flags": socket.AI_NUMERICHOST} for address in good]

    def _check(self, url, content: bool) -> tuple[urls.Address, bool]:
        """The address taken apart, and whether the connector may send headers there."""
        try:
            own = urls.check(self.manifest, url, self.settings, self.secrets, self.tokens)
        except urls.UrlError as err:
            raise GatewayError(f"the address {err}", at_home=err.why == "home") from None
        if not own and not content:
            raise GatewayError("the address is not on one of the manifest's hosts")
        return urls.split(url), own

    async def _open(self, method, url, headers: dict, body, content: bool, extra: dict):
        """The answer, after redirects, and its address. Each one is checked like a new request."""
        try:
            at, own = self._check(url, content)
        except GatewayError as err:  # the connector's own mistake, which it may know
            raise GatewayError(err.reason, err.reason, err.at_home) from None
        headers = headers if own else {}
        for _ in range(MAX_REDIRECTS + 1):
            await self.gateway.own.refresh()
            response = await self._send(method, at, headers | extra, body, not content)
            location = response.headers.get("Location")
            if response.status not in REDIRECTS or location is None:
                return response, url
            response.close()
            try:
                url = urljoin(url, location)
            except ValueError:
                raise GatewayError(f"a redirect from {at.host} to something that is no address") from None
            before, (at, _) = at, self._check(url, content)
            opened = self.manifest.open_hosts
            plain = content and opened and "http" in opened.schemes
            if before.scheme == "https" and at.scheme == "http" and not plain:
                raise GatewayError("a redirect from https to http")
            if response.status == 303 and method != "HEAD" or response.status in (301, 302) and method == "POST":
                method, body = "GET", None
                headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
            if (at.scheme, at.host, at.port) != (before.scheme, before.host, before.port):
                headers = {}  # for good, even if a later one leads back
                if method == "POST":
                    raise GatewayError("a redirect would take the body to another place")
        raise GatewayError(f"more than {MAX_REDIRECTS} redirects")

    async def _send(self, method, at: urls.Address, headers, body, unpack) -> aiohttp.ClientResponse:
        # Built from the parts that were checked, so that nobody can read the text differently.
        port = None if at.port == urls.DEFAULT_PORTS[at.scheme] else at.port
        if ":" in at.host:
            raise GatewayError("IPv6 addresses must not be reached")
        try:
            address = URL.build(scheme=at.scheme, host=at.host, port=port, path=at.path, query_string=at.query,
                                encoded=True)
            response = await self.session().request(
                method, address, headers={"User-Agent": AGENT, "Accept-Encoding": "gzip, deflate"} | headers, data=body,
                allow_redirects=False, auto_decompress=unpack)
        except Exception as err:  # some of aiohttp's own checks fail with errors of any kind
            led = getattr(getattr(err, "os_error", err), "at_home", False)
            raise GatewayError(broken(err, at.host), at_home=led) from None
        if sum(len(name) + len(value) for name, value in response.raw_headers) > MAX_HEADER_BYTES:
            response.close()
            raise GatewayError(f"the answer's headers are over {MAX_HEADER_BYTES // 1024} KiB")
        return response

    async def fetch(self, args, piece) -> dict:
        """A connector's request. The body goes to `piece` as it arrives, so that IceTune never holds much of it."""
        self.at_home = False
        try:
            return await self._fetch(Wish.of(args, self.manifest.headers), piece)
        except GatewayError as err:
            self.at_home = err.at_home
            raise

    async def _fetch(self, wish: Wish, piece) -> dict:
        response = None
        try:
            async with asyncio.timeout(FETCH_TIME), self.gateway.fetches:
                response, url = await self._open(wish.method, wish.url, wish.headers, wish.body, False, {})
                size = 0
                async for part in response.content.iter_chunked(PIECE):
                    size += len(part)
                    if size > MAX_FETCHED:
                        text = f"the answer is over {MAX_FETCHED // 1024 // 1024} MiB"
                        raise GatewayError(text, text)
                    await piece(part)
                headers = {}
                for name, value in response.headers.items():
                    name = name.lower()
                    headers[name] = f"{headers[name]}, {value}" if name in headers else value
                return {"status": response.status, "url": url, "headers": headers}
        except TimeoutError:
            text = f"no whole answer within {FETCH_TIME} seconds"
            raise GatewayError(text, text if response else UNREACHABLE) from None
        except (aiohttp.ClientError, OSError) as err:
            raise GatewayError(broken(err, response.url.host if response else "?"), "the answer broke off") from None
        finally:
            if response:
                response.close()  # one that wasn't read to its end can't be used again

    async def content(self, url: str, headers: dict, span: str | None = None) -> "Content":
        """What is behind an address that a connector returned. `span` is a Range header. Close it after use."""
        self.content_at_home = False
        try:
            return await self._content(url, headers, span)
        except GatewayError as err:
            self.content_at_home = err.at_home
            raise

    async def _content(self, url, headers, span) -> "Content":
        extra = {"Accept-Encoding": "identity"} | ({"Range": span} if span else {})
        try:
            async with asyncio.timeout(FIRST_BYTE):
                response, _ = await self._open("GET", url, headers, None, True, extra)
        except TimeoutError:
            raise GatewayError(f"no answer within {FIRST_BYTE} seconds") from None
        if response.headers.get("Content-Encoding", "identity").strip().lower() not in ("", "identity"):
            response.close()
            raise GatewayError("the answer is packed, which IceTune didn't ask for", "the answer can't be read")
        return Content(response)

    async def picture(self, url: str, headers: dict) -> bytes:
        try:
            async with asyncio.timeout(PICTURE_TIME), self.pictures, self.gateway.pictures:
                with contextlib.closing(await self.content(url, headers)) as found:
                    if found.status != 200:
                        raise GatewayError(f"the source answered {found.status}", "there is no picture")
                    data = bytearray()
                    async for piece in found.pieces():
                        data += piece
                        if len(data) > MAX_PICTURE:
                            raise GatewayError("the picture is over 10 MB", "the picture is too large")
                    return bytes(data)
        except TimeoutError:
            raise GatewayError(f"no whole picture within {PICTURE_TIME} seconds") from None


class Content:
    def __init__(self, response: aiohttp.ClientResponse):
        self.response, self.status, self.headers = response, response.status, response.headers

    def close(self):
        self.response.close()

    @property
    def length(self) -> int | None:
        """Of this answer's body, if the source says it."""
        return None if "Transfer-Encoding" in self.headers else self.response.content_length

    @property
    def parts(self) -> bool:
        return self.headers.get("Accept-Ranges", "").strip().lower() == "bytes"

    @property
    def version(self) -> str | None:
        """Something that changes with the file. A weak ETag may stay the same when a few bytes change."""
        tag = self.headers.get("ETag", "").strip()
        return tag if tag and not tag.startswith("W/") else self.headers.get("Last-Modified")

    async def pieces(self):
        """The body, as fast as the caller takes it. A source that sends nothing or almost nothing is given up; the time
        that the caller takes doesn't count."""
        loop, got, waited = asyncio.get_running_loop(), 0, 0.0
        while True:
            began = loop.time()
            try:
                async with asyncio.timeout(SILENCE):
                    piece = await self.response.content.read(PIECE)
            except TimeoutError:
                raise GatewayError(f"nothing came for {SILENCE} seconds", "the source went silent") from None
            except (aiohttp.ClientError, OSError) as err:
                raise GatewayError(broken(err, self.response.url.host), "the source broke off") from None
            if not piece:
                return
            got, waited = got + len(piece), waited + loop.time() - began
            if waited > WINDOW:
                if got < waited * SLOWEST:
                    raise GatewayError(f"only {got} bytes came in {waited:.0f} seconds", "the source is too slow")
                got, waited = 0, 0.0
            yield piece
