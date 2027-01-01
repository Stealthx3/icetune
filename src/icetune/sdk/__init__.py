# SPDX-License-Identifier: GPL-3.0-or-later
"""The connector SDK, connector API 0.1 (docs/CONNECTOR-API.md). Standard library only.

A connector is a subclass of `Connector`. IceTune makes one object per instance, in a process of its own, and calls
only the operations the manifest's `capabilities` name, plus `item` and `metadata`. Every method is a coroutine;
several may run at once. A blocking call, such as `time.sleep` or a synchronous download, freezes all of them: run it
with `await asyncio.to_thread(...)`.
"""
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from icetune import addresses

API = "0.1"


# What can go wrong. Anything else a method raises counts as a fault in the connector.


class ConnectorError(Exception):
    """The source failed."""

    kind = "failed"
    retry_after: float | None = None


class NotFound(ConnectorError):
    """The source doesn't know this key."""

    kind = "not-found"


class Gone(ConnectorError):
    """The source says that this was removed for good. Clients may delete it, so be certain."""

    kind = "gone"


class NoSource(ConnectorError):
    """The item exists but can't be played now."""

    kind = "no-source"


class RateLimited(ConnectorError):
    """The source asks to wait."""

    kind = "rate-limited"

    def __init__(self, message: str = "", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


# What a connector returns


@dataclass
class Format:
    codec: str  # flac, opus, vorbis, mp3, aac, alac, pcm or other
    container: str | None = None
    bitrate: int | None = None  # kbit/s
    sample_rate: int | None = None
    bit_depth: int | None = None
    channels: int | None = None
    lossless: bool | None = None


@dataclass
class File:
    """A file in the connector's own folder; IceTune opens it. `path` is relative to that folder."""

    path: str


@dataclass
class Url:
    """An address IceTune fetches. Headers are used on the manifest's own hosts only."""

    url: str
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Held:
    """A live stream that the connector holds open itself: IceTune calls `listen`. Needs the capability `live`."""


@dataclass
class Artist:
    name: str
    mbid: str | None = None


@dataclass
class Item:
    """What the source doesn't say stays out: None or empty means "not known", so never fill in 0 or "Unknown"."""

    key: str  # the source's own name for it, stable for good
    kind: str
    title: str
    subtitle: str | None = None
    duration: float | None = None  # seconds; None when unknown
    live: bool = False
    playable: bool = False
    browsable: bool = False
    downloadable: bool = False
    format: Format | None = None
    art: File | Url | None = None
    # As in Metadata. Give what the source's list has anyway; an app then needs no request for each entry.
    artists: list[Artist] = field(default_factory=list)
    album: str | None = None
    album_artists: list[Artist] = field(default_factory=list)
    track_number: int | None = None
    disc_number: int | None = None
    year: int | None = None
    isrcs: list[str] = field(default_factory=list)
    mbid: dict[str, str] = field(default_factory=dict)


@dataclass
class Page:
    items: list[Item]
    next: str | None = None  # passed back as `cursor` for the next page


@dataclass
class Stream:
    source: File | Url | Held
    format: Format
    live: bool = False
    duration: float | None = None


@dataclass
class Metadata:
    title: str | None = None
    artists: list[Artist] = field(default_factory=list)  # each on its own, in the source's order
    album: str | None = None  # the release's title
    album_artists: list[Artist] = field(default_factory=list)
    track_number: int | None = None  # on its disc, from 1
    disc_number: int | None = None
    year: int | None = None  # when this release came out, not the first one
    isrcs: list[str] = field(default_factory=list)
    mbid: dict[str, str] = field(default_factory=dict)  # by entity: recording, track, release, release_group, artist
    genres: list[str] = field(default_factory=list)
    license: str | None = None


@dataclass
class Response:
    """What `Context.fetch` brings. Any status counts as an answer, 404 and 500 too."""

    status: int
    url: str  # after redirects
    headers: dict[str, str]  # names in lower case
    body: bytes


def refusal(url: str) -> str | None:
    """Why IceTune would refuse to play from this address, as far as its text says: unfit (no address, or too long),
    scheme, login (a user name or password in it), port (another service's), home (the home network) or special
    (this machine, and others that aren't public). None if nothing speaks against it; where a name leads shows only
    when it is used."""
    try:
        addresses.fit(url)
    except addresses.UrlError as err:
        return err.why
    return None


def page(items: list[Item], limit: int, cursor: str | None) -> Page:
    """One page of a list the connector already has in full."""
    start = int(cursor) if cursor and cursor.isdecimal() else 0
    end = start + limit
    return Page(items[start:end], str(end) if end < len(items) else None)


class Context:
    """What an instance gets: its id, its settings (secrets included), its folder and a log."""

    def __init__(self, instance: str, settings: dict, session):
        self.instance, self.settings, self._session = instance, settings, session

    async def read_file(self, path: str) -> bytes:
        """A file of at most 512 KiB from the connector's own folder. Raises NotFound."""
        return await self._session.read_file(path)

    async def list_files(self, path: str = "") -> list[str]:
        """The names in a folder; those of folders end in a slash. Raises NotFound."""
        return await self._session.list_files(path)

    async def fetch(self, url: str, method: str = "GET", headers: dict[str, str] | None = None,
                    body: bytes | None = None) -> Response:
        """A request to one of the manifest's `hosts` or `setting:` addresses, made by IceTune: GET, HEAD or POST, with
        an answer of at most 2 MiB within 15 seconds. Raises ConnectorError."""
        return await self._session.fetch(method, url, headers or {}, body)

    def log(self, text: str) -> None:
        """A line in IceTune's log."""
        self._session.log(text)

    def note(self, text: str | None) -> None:
        """What the administrator sees beside this instance in the panel while it runs, in place of the last note:
        something to know or to put right, in at most 1000 characters. None removes it."""
        self._session.note(text)


class Connector:
    def __init__(self, context: Context):
        self.context = context

    async def start(self) -> None:
        """Called once before anything else. An exception here ends the instance; IceTune tries again later."""

    async def stop(self) -> None:
        """Called when IceTune closes the channel. The process is ended 2 seconds later, or at once without this."""

    async def item(self, key: str) -> Item:
        raise NotFound(key)

    async def metadata(self, key: str) -> Metadata:
        return Metadata()

    async def search(self, query: str, kinds: list[str], limit: int, cursor: str | None) -> Page:
        raise NotImplementedError

    async def browse(self, parent: str | None, limit: int, cursor: str | None) -> Page:
        raise NotImplementedError

    async def resolve(self, key: str) -> Stream:
        raise NotImplementedError

    def listen(self, key: str) -> AsyncIterator[bytes]:
        """The audio of a stream that `resolve` answered with Held(), as an asynchronous generator. IceTune asks for
        more as it is heard, so a generator that waits is the normal case."""
        raise NotImplementedError
