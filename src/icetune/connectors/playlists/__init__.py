# SPDX-License-Identifier: GPL-3.0-or-later
"""Playlists that the administrator adds: one from an address, or every playlist file of a folder. reader.py reads them;
this module decides where an entry may lead, and gives it a name that lasts."""
import asyncio
import base64
import hashlib
import re
import time
import unicodedata
from collections import Counter
from typing import NamedTuple
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from icetune import sdk
from icetune.connectors.playlists import reader

ADDRESS_AGAIN, FOLDER_AGAIN = 600, 30  # seconds after which a question makes it read again
WAIT = 3  # seconds that such a question waits for that; the next one then sees the new entries
MAX_LISTS = 200
MAX_ALL = 20_000  # entries in one instance: twice as many lie in its memory while it reads again
clock = time.monotonic

# Why entries were left out, as in "Left out: 3 with a Windows path."
HOME = "in your home network (IceTune can't reach it in this version)"
ABSOLUTE = "with an absolute path"
WINDOWS = "with a Windows path"
OUTSIDE = "outside the playlist's folder"
NESTED = "that are playlists themselves or HLS streams"
LOGIN = "with a user name or password in the address"
PORT = "with the port of another service"
SCHEME = "that aren't http or https"
LETTERS = "with a letter in the server's name that IceTune can't write, such as \u00df"
UNFIT = "with an address that can't be used"
REFUSED = {"home": HOME, "login": LOGIN, "port": PORT, "scheme": SCHEME}

KINDS = (".m3u", ".m3u8", ".pls", ".xspf")
FORMATS = {  # by the end of the name; what it doesn't say for certain stays "other"
    "mp3": ("mp3", "mp3", False), "aac": ("aac", "aac", False), "flac": ("flac", "flac", True),
    "opus": ("opus", "ogg", False), "ogg": ("other", "ogg", None), "oga": ("other", "ogg", None),
    "m4a": ("other", "m4a", None), "wav": ("pcm", "wav", True)}
# Parts of a query that are tokens for certain, or say until when one counts. They change, and the entry stays the same.
TOKEN = re.compile(r"(.*[_-])?(token|sig|signature|hmac|jwt|auth|key|apikey|secret|password|session|sid|expires|expiry|"
                   r"exp)", re.IGNORECASE)
WINDOWS_PATH = re.compile(r"[A-Za-z]:[\\/]")
# Python writes a server's name by the rules of 2003, which turn these into others or drop them: another server than the
# one a browser opens.
CHANGED = "\u00df\u1e9e\u03c2\u200c\u200d"
MAX_HOST = 253  # no name is longer, and Python takes very long to write one that is
TURNING = dict.fromkeys(map(ord, "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"))  # the direction of text
WITH_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")


class Left(Exception):
    """An entry that is left out, and why."""


class Track(NamedTuple):
    source: sdk.File | sdk.Url
    title: str
    live: bool
    entry: reader.Entry


class PlaylistsConnector(sdk.Connector):
    async def start(self):
        self.address = self.context.settings.get("source")
        self.folder = "/".join(s for s in self.context.settings.get("folder", "").split("/") if s not in ("", "."))
        self.loading, self.summary = None, ""
        await self.load()

    async def stop(self):
        if self.loading:
            self.loading.cancel()

    # Reading

    async def load(self):
        """Replaces everything at once. An exception leaves it as it was."""
        self.due = clock() + (ADDRESS_AGAIN if self.address else FOLDER_AGAIN)
        reading = Reading()
        if self.address:
            await self.load_address(reading)
        else:
            await self.load_folder(reading)
        self.lists, self.tracks, before = reading.lists, reading.tracks, self.summary
        self.summary = reading.summary()
        self.context.note(self.summary)
        if self.summary != before:
            for line in [self.summary, *reading.said]:
                self.context.log(line)

    async def load_address(self, reading):
        url, headers = without_login(self.address)
        answer = await self.context.fetch(url, headers=headers)
        if answer.status != 200:
            raise sdk.ConnectorError(f"the playlist can't be read: its server answered {answer.status}")
        try:
            found = reader.read(answer.body)
        except reader.Unreadable as err:
            raise sdk.ConnectorError(f"the playlist can't be read: {err}") from None
        reading.add("list:address", found, urlsplit(answer.url).hostname or "Playlist", answer.url, "")

    async def load_folder(self, reading):
        try:
            names = await self.context.list_files(self.folder)
        except sdk.NotFound as err:
            names = []
            if str(err) != "no such file":
                reading.failed.append(f"The folder can't be read: {err}")
        names = [n for n in names if n.lower().endswith(KINDS) and not n.startswith(".")]
        reading.more = max(0, len(names) - MAX_LISTS)
        for name in names[:MAX_LISTS]:
            try:
                found = reader.read(await self.context.read_file(f"{self.folder}/{name}" if self.folder else name))
            except (reader.Unreadable, sdk.NotFound) as err:
                reading.failed.append(f"{name} can't be read: {err}")
                continue
            reading.add(f"list:{name}", found, name.rpartition(".")[0], None, self.folder, name)

    async def again(self):
        try:
            await self.load()
        except Exception as err:
            why = str(err) if isinstance(err, sdk.ConnectorError) else type(err).__name__
            self.context.note(f"{self.summary} It couldn't be read again, so this is how it was before: {why}.")
        finally:
            self.loading = None

    async def fresh(self):
        """Reads again when it is time, but doesn't let a slow server hold up a list."""
        if not self.loading and clock() >= self.due:
            self.loading = asyncio.create_task(self.again())
        if self.loading:
            await asyncio.wait([self.loading], timeout=WAIT)

    # Questions

    async def browse(self, parent, limit, cursor):
        if not cursor:
            await self.fresh()
        if parent is None:
            return sdk.page([playlist(key, title) for key, (title, _) in self.lists.items()], limit, cursor)
        if parent not in self.lists:
            raise sdk.NotFound("this playlist isn't there any more")
        page = sdk.page(self.lists[parent][1], limit, cursor)
        return sdk.Page([item(key, self.tracks[key]) for key in page.items], page.next)

    def track(self, key) -> Track:
        try:
            return self.tracks[key]
        except KeyError:
            raise sdk.NotFound("no playlist has this entry any more") from None

    async def item(self, key):
        return playlist(key, self.lists[key][0]) if key in self.lists else item(key, self.track(key))

    async def metadata(self, key):
        found = await self.item(key)
        return sdk.Metadata(title=found.title, artists=found.artists, album=found.album,
                            track_number=found.track_number)

    async def resolve(self, key):
        track = self.track(key)
        return sdk.Stream(track.source, format_of(track.source) or sdk.Format("other"), live=track.live,
                          duration=track.entry.duration)


class Reading:
    """What one round of reading found."""

    def __init__(self):
        self.lists = {}  # key: title and the keys of its entries
        self.tracks = {}
        self.left, self.failed, self.said, self.more = Counter(), [], [], 0

    def add(self, key, found: reader.Found, title, base, folder, name=None):
        """`base` is the address that the playlist came from, if it did. `folder` is where a file's entries may lead."""
        left, good = found.left, []
        for n, entry in enumerate(found.entries, 1):
            try:
                good.append((n, entry, located(entry, base, folder)))
            except Left as why:
                left[str(why)] += 1
        room = max(0, MAX_ALL - sum(len(keys) for _, keys in self.lists.values()))
        if len(good) > room:
            left[reader.MANY] += len(good) - room
            good = good[:room]
        keys = names([source for _, _, source in good], key)
        for key_, (n, entry, source) in zip(keys, good, strict=True):
            # The same address in two playlists is one item, so it has one title.
            self.tracks.setdefault(key_, Track(source, title_of(entry, source, n), live(entry, source), entry))
        self.lists[key] = shown(found.title) or shown(title) or "Playlist", keys
        self.left.update(left)
        if left and name:
            self.said.append(f"{name}: left out: {listed(left)}")

    def summary(self) -> str:
        entries = sum(len(keys) for _, keys in self.lists.values())
        said = [f"{counted(len(self.lists), 'playlist')} with {counted(entries, 'entry', 'entries')}."
                if self.lists else "No playlist can be read." if self.failed else "No playlist in the folder yet."]
        if self.failed:
            rest = f" and {counted(len(self.failed) - 3, 'more file')}" if len(self.failed) > 3 else ""
            said.append("; ".join(self.failed[:3]) + rest + ".")
        if self.more:
            said.append(f"{counted(self.more, 'more file')} over the limit of {MAX_LISTS}.")
        if self.left:
            said.append(f"Left out: {listed(self.left)}.")
        return " ".join(said)


def counted(n: int, one: str, many: str = "") -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def listed(left: Counter) -> str:
    return ", ".join(f"{n} {why}" for why, n in left.most_common())


# Where an entry leads


def located(entry: reader.Entry, base: str | None, folder: str) -> sdk.File | sdk.Url:
    """Raises Left. IceTune checks every address and path again before it uses one."""
    place = entry.place
    if WINDOWS_PATH.match(place) or "\\" in place:
        raise Left(WINDOWS)
    if place[:5].lower() == "file:":
        raise Left(ABSOLUTE)
    if WITH_SCHEME.match(place) or base:
        return web(place, base)
    if entry.coded:
        place = unquote(place)
    if place.startswith("/"):
        raise Left(ABSOLUTE)
    steps = [s for s in place.split("/") if s not in ("", ".")]
    if ".." in steps or "\\" in place:
        raise Left(OUTSIDE)
    path = "/".join([folder, *steps] if folder else steps)
    if not steps or len(path) > 1000 or any(map(control, path)):
        raise Left(UNFIT)
    if path.lower().endswith(KINDS):
        raise Left(NESTED)
    return sdk.File(path)


def web(place: str, base: str | None) -> sdk.Url:
    try:
        parts = urlsplit(urljoin(base, place) if base else place)
        host = parts.netloc
        if not host.isascii() and "@" not in host:
            name, colon, port = host.partition(":")
            if len(name) > MAX_HOST:
                raise Left(UNFIT)
            if any(c in name for c in CHANGED):
                raise Left(LETTERS)
            host = name.encode("idna").decode() + colon + port
        # Written as browsers write it: people put spaces and umlauts into playlists.
        url = urlunsplit((parts.scheme, host, quote(parts.path, safe="/%:@!$&'()*+,;=~"),
                          quote(parts.query, safe="/%:@!$&'()*+,;=~?"), ""))
    except ValueError:  # UnicodeError is one
        raise Left(UNFIT) from None
    if why := sdk.refusal(url):
        raise Left(REFUSED.get(why, UNFIT))
    if parts.path.lower().endswith(KINDS):
        raise Left(NESTED)
    return sdk.Url(url)


def without_login(url: str) -> tuple[str, dict]:
    """The user name and password go into a header, and only to the address's own host."""
    parts = urlsplit(url)
    login, at, host = parts.netloc.rpartition("@")
    user, _, password = login.partition(":")
    login = f"{unquote(user)}:{unquote(password)}".encode()
    headers = {"Authorization": f"Basic {base64.b64encode(login).decode()}"} if at else {}
    return urlunsplit((parts.scheme, host, parts.path, parts.query, "")), headers


# Names that last


def names(sources: list, playlist: str) -> list[str]:
    """A key for each entry, from where it leads and not from its place in the list, so that another order changes
    nothing. Hashed, because an address may hold a token. Known tokens don't count, so that a new one doesn't make a new
    item, unless nothing else tells two addresses of the list apart. But then the playlist counts: another one's token
    may be somebody else's."""
    plain = [without_tokens(s.url) if isinstance(s, sdk.Url) else s.path for s in sources]
    forms = {}
    for source, short in zip(sources, plain, strict=True):
        forms.setdefault(short, set()).add(source.url if isinstance(source, sdk.Url) else short)
    seen, keys = Counter(), []
    for source, short in zip(sources, plain, strict=True):
        kind, text = "file", short
        if isinstance(source, sdk.Url):
            kind = "url"
            if len(forms[short]) > 1:
                text = source.url
            if source.url != short:
                text += f" {playlist}"  # no address holds a space
        key = f"entry:{hashlib.sha256(f'{kind} {text}'.encode()).hexdigest()[:40]}"
        seen[key] += 1
        keys.append(key if seen[key] == 1 else f"{key}:{seen[key]}")  # the same address twice
    return keys


def without_tokens(url: str) -> str:
    """The same text if there are none."""
    parts = urlsplit(url)
    pairs = parts.query.split("&")
    kept = [pair for pair in pairs if not TOKEN.fullmatch(pair.partition("=")[0])]
    return urlunsplit(parts._replace(query="&".join(kept))) if len(kept) < len(pairs) else url


# What people see


def control(c: str) -> bool:
    return unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp")


def readable(text: str) -> str:
    """Without control characters and those that turn text round, and nothing at all if nobody could see it. Others that
    don't show stay: Persian and some emoji need them."""
    text = " ".join("".join(" " if control(c) else c for c in text.translate(TURNING)).split())
    return text if any(c.isprintable() for c in text) else ""


def shown(text: str) -> str:
    """Nothing if there is an address in it, which may hold a token."""
    text = readable(text)
    return "" if "://" in text else text


def title_of(entry: reader.Entry, source, n: int) -> str:
    if title := shown(entry.title):
        return title
    if isinstance(source, sdk.Url):
        return f"{urlsplit(source.url).hostname} ({n})"
    name = source.path.rpartition("/")[2]
    return readable(name.rpartition(".")[0]) or readable(name) or "File"


def format_of(source) -> sdk.Format | None:
    path = source.path if isinstance(source, sdk.File) else urlsplit(source.url).path
    found = FORMATS.get(path.rpartition(".")[2].lower())
    return sdk.Format(found[0], found[1], lossless=found[2]) if found else None


def live(entry: reader.Entry, source) -> bool:
    """A file has an end. Of an address the playlist says it, or its name does, as in song.mp3."""
    if isinstance(source, sdk.File) or entry.duration:
        return False
    return entry.live or not format_of(source)


def playlist(key: str, title: str) -> sdk.Item:
    return sdk.Item(key, "playlist", title, browsable=True)


def item(key: str, track: Track) -> sdk.Item:
    entry = track.entry
    artist = shown(entry.artist)
    return sdk.Item(key, "station" if track.live else "track", track.title, artist or None, entry.duration,
                    live=track.live, playable=True, format=format_of(track.source),
                    artists=[sdk.Artist(artist)] if artist else [], album=shown(entry.album) or None,
                    track_number=entry.number)
