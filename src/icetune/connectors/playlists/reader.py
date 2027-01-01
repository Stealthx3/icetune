# SPDX-License-Identifier: GPL-3.0-or-later
"""Reads M3U, PLS and XSPF. Playlists are strangers' files: everything here has a limit, nothing is looked up or opened,
and what can't be read is counted and left out. Where an entry leads is for the connector to judge."""
import codecs
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple
from xml.parsers import expat

MAX_BYTES = 2 * 1024 * 1024  # as much as IceTune fetches for a connector
MAX_ENTRIES = 10_000
MAX_LINE = 8192  # characters
MAX_LINES = 200_000
MAX_DEPTH = 32

# Why entries were left out, as in "Left out: 3 without an address."
EMPTY = "without an address"
LONG = f"with a line of more than {MAX_LINE} characters"
MANY = "over the limits"
BROKEN = "where the file is damaged"

DURATION = re.compile(r"\s*(-?)([0-9]{1,7}(?:\.[0-9]{1,6})?)(?![0-9])")
PLS_LINE = re.compile(r"(File|Title|Length)([0-9]{1,9})\s*=", re.IGNORECASE)
HLS = ("#EXT-X-TARGETDURATION", "#EXT-X-STREAM-INF")
TEXTS = {"location": "place", "title": "title", "creator": "artist", "album": "album"}


class Unreadable(Exception):
    """Not a playlist. The text is for the administrator and holds nothing of the file."""


class Entry(NamedTuple):
    place: str  # as it stands there: an address or a path
    title: str = ""
    artist: str = ""
    album: str = ""
    duration: float | None = None  # seconds
    live: bool = False  # the file says that it has no end
    number: int | None = None  # on its album
    coded: bool = False  # the place is written as in an address, such as a%20song.mp3


@dataclass
class Found:
    title: str = ""
    entries: list[Entry] = field(default_factory=list)
    left: Counter = field(default_factory=Counter)  # reason: how many entries

    def add(self, entry: Entry):
        if not entry.place:
            self.left[EMPTY] += 1
        elif len(entry.place) > MAX_LINE:
            self.left[LONG] += 1
        elif len(self.entries) >= MAX_ENTRIES:
            self.left[MANY] += 1
        else:
            self.entries.append(entry)


def read(data: bytes) -> Found:
    """Raises Unreadable. The content says which kind it is, because names and media types often don't."""
    if len(data) > MAX_BYTES:
        raise Unreadable(f"it is larger than {MAX_BYTES // 1024 // 1024} MiB")
    text = decoded(data)
    if "\0" in text:
        raise Unreadable("it isn't a text file")
    begin = text[:1000].lstrip()
    if begin.startswith("<"):
        found = xspf(data)
    elif begin[:10].lower() == "[playlist]":
        found = pls(lines(text))
    elif begin.startswith(("{", "[{", '["')):
        raise Unreadable("it isn't an M3U, PLS or XSPF playlist")
    else:
        found = m3u(lines(text))
    if not found.entries and not found.left:
        raise Unreadable("it has no entries")
    return found


def decoded(data: bytes) -> str:
    """UTF-8 or UTF-16 by its mark, UTF-8 if it is that, otherwise the old Windows encoding, in which any file can be
    read. A character that is cut in two at the end doesn't count against UTF-8."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    try:
        return codecs.getincrementaldecoder("utf-8-sig")().decode(data)
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def lines(text: str):
    """One at a time: a list of two million empty ones would take more memory than the connector has."""
    for count, line in enumerate(io.StringIO(text, newline=None)):
        if count == MAX_LINES:
            raise Unreadable(f"it has more than {MAX_LINES} lines")
        yield line.strip()


def m3u(lines) -> Found:
    found, about = Found(), {}
    for line in lines:
        name, _, rest = line.partition(":")
        name = name.upper()
        if name in HLS:
            raise Unreadable("it is an HLS stream, not a playlist, which this version can't play")
        if not line.startswith("#"):
            if line:
                found.add(Entry(line, **about))
                about = {}
        elif len(line) > MAX_LINE:
            continue
        elif name == "#EXTINF":
            about |= length(rest) | {"title": after_comma(rest).strip()}
        elif name == "#EXTALB":
            about["album"] = rest.strip()
        elif name == "#EXTART":
            about["artist"] = rest.strip()
        elif name == "#PLAYLIST":
            found.title = rest.strip()
    return found


def after_comma(text: str) -> str:
    """The title comes after the first comma that isn't in quotes: some lists have name="One, two" before it."""
    quoted = False
    for at, c in enumerate(text):
        if c == '"':
            quoted = not quoted
        elif c == "," and not quoted:
            return text[at + 1 :]
    return text.partition(",")[2]


def length(text: str) -> dict:
    """-1 stands for a stream without an end, and 0 for "not known"."""
    if not (match := DURATION.match(text)):
        return {"duration": None, "live": False}
    return {"duration": None if match[1] else float(match[2]) or None, "live": bool(match[1])}


def pls(lines) -> Found:
    found, entries = Found(), {}
    for line in lines:
        if not (match := PLS_LINE.match(line[:100])):
            continue
        name, number, value = match[1].lower(), int(match[2]), line[match.end() :].strip()
        if number not in entries:
            if len(entries) >= MAX_ENTRIES:
                found.left[MANY] += name == "file"
                continue
            entries[number] = {"place": ""}
        if name == "file":
            entries[number]["place"] = value
        elif name == "length":
            entries[number] |= length(value)
        elif len(value) <= MAX_LINE:
            entries[number]["title"] = value
    for number in sorted(entries):
        found.add(Entry(**entries[number]))
    return found


def xspf(data: bytes) -> Found:
    """Expat reads it piece by piece and builds no tree. Without a DOCTYPE the file has no entities of its own, which
    could grow without end or name other files."""
    found, path, about, parts = Found(), [], {}, []
    size = 0

    def doctype(*_):
        raise Unreadable("it is a web page, or has a DOCTYPE, which a playlist doesn't need")

    def start(name, _):
        nonlocal size
        path.append(name.rpartition(" ")[2])
        if path[0] != "playlist":
            raise Unreadable("it isn't an M3U, PLS or XSPF playlist")
        if len(path) > MAX_DEPTH:
            raise Unreadable("it is nested too deeply")
        if path == ["playlist", "trackList", "track"]:
            about.clear()
        parts.clear()
        size = 0

    def text(piece):
        nonlocal size
        size += len(piece)
        if size <= MAX_LINE + 1000:  # enough to see that it is too long
            parts.append(piece)

    def end(_):
        value, within = "".join(parts).strip(), path[:-1]
        name = path.pop()
        parts.clear()
        if within == ["playlist"] and name == "title":
            found.title = value[:MAX_LINE]
        elif within == ["playlist", "trackList"] and name == "track":
            found.add(Entry(**{"place": "", "coded": True} | about))
        elif within != ["playlist", "trackList", "track"] or not value:
            return
        elif name in TEXTS:
            about.setdefault(TEXTS[name], value)  # the first of several addresses
        elif name == "trackNum" and re.fullmatch("[0-9]{1,5}", value):
            about["number"] = int(value) or None
        elif name == "duration" and re.fullmatch("[0-9]{1,10}", value):
            about["duration"] = int(value) / 1000 or None

    parser = expat.ParserCreate(namespace_separator=" ")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = doctype
    parser.StartElementHandler, parser.EndElementHandler, parser.CharacterDataHandler = start, end, text
    if not data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        data = data.strip()
    try:
        parser.Parse(data, True)
    except (expat.ExpatError, ValueError, LookupError):  # the last two: an encoding that Python doesn't know
        if not found.entries:
            raise Unreadable("it is damaged, or no playlist") from None
        found.left[BROKEN] += 1
    return found
