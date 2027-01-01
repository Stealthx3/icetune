# SPDX-License-Identifier: GPL-3.0-or-later
"""Checks what a connector answers. Nothing else in IceTune sees an answer before it went through here."""
import re
import unicodedata
from dataclasses import dataclass

from icetune import sdk
from icetune.manifest import HEADER_NAME, Manifest
from icetune.runtime import urls

CODECS = {"flac", "opus", "vorbis", "mp3", "aac", "alac", "pcm", "other"}
CONTAINER = re.compile(r"[a-z0-9]{1,20}")  # it ends up in a header of the client API
ISRC = re.compile(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}")
MBID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
MBID_OF = {"recording", "track", "release", "release_group", "artist"}
# What any connector may send, besides the X-… headers that its manifest names. The rest belongs to the connection or to
# IceTune, or could mislead a server behind a proxy.
HEADERS = {"accept", "accept-language", "authorization", "client-id", "content-type", "cookie", "if-modified-since",
           "if-none-match", "origin", "referer", "api-key", "apikey", "token"}


class ResultError(Exception):
    """The answer isn't what the connector API asks for."""


@dataclass
class Page(sdk.Page):
    refused: bool = False  # whether it held entries and none of them was fit


class Checker:
    def __init__(self, manifest: Manifest, settings: dict, secrets: list[str], log=lambda _: None,
                 tokens=()):
        self.manifest, self.settings, self.log = manifest, settings, log
        self.secrets, self.tokens = secrets, tokens

    def item(self, data) -> sdk.Item:
        item, problems = self._item(data)
        if problems:
            self.log(f"left out a part of an item: {problems[0]}")
        return item

    def _item(self, data) -> tuple[sdk.Item, list[ResultError]]:
        """The item, and what was wrong with its artwork and tags, which are then left out."""
        data = mapping(data, "item")
        kind = text(data, "kind", 20)
        if kind not in self.manifest.content:
            raise ResultError("item: its kind is not in the manifest's content")
        art, problems = None, []
        if data.get("art") is not None:
            try:
                art = self.location(data["art"])
            except ResultError as err:
                problems.append(err)
        item = sdk.Item(
            key=key(data.get("key")),
            kind=kind,
            title=text(data, "title", 500),
            subtitle=text(data, "subtitle", 500, None),
            duration=number(data, "duration", 0, 10**7),
            live=flag(data, "live"),
            playable=flag(data, "playable") and "resolve" in self.manifest.capabilities,
            browsable=flag(data, "browsable") and "browse" in self.manifest.capabilities,
            downloadable=flag(data, "downloadable") and "download" in self.manifest.capabilities,
            format=self.format(data["format"]) if data.get("format") is not None else None,
            art=art,
            **tags(data, problems),
        )
        return item, problems

    def page(self, data, limit: int) -> Page:
        data = mapping(data, "page")
        items = data.get("items")
        if not isinstance(items, list) or len(items) > limit:
            raise ResultError(f"page: items must be a list of at most {limit}")
        good, bad, incomplete = [], [], []
        for data_of_one in items:  # a source's list often has a few odd ones, which shouldn't cost the others
            try:
                item, problems = self._item(data_of_one)
            except ResultError as err:
                bad.append(err)
                continue
            good.append(item)
            if problems:
                incomplete.append(problems[0])
        if bad:
            self.log(f"left out {len(bad)} of {len(items)} items; the first: {bad[0]}")
        if incomplete:
            self.log(f"left out parts of {len(incomplete)} items; the first: {incomplete[0]}")
        return Page(good, key(data["next"], "next") if data.get("next") else None, bool(bad) and not good)

    def stream(self, data) -> sdk.Stream:
        data = mapping(data, "stream")
        return sdk.Stream(
            source=self.location(data.get("source"), held=True),
            format=self.format(data.get("format")),
            live=flag(data, "live"),
            duration=number(data, "duration", 0, 10**7),
        )

    def location(self, data, held=False):
        data = mapping(data, "source")
        kind = data.get("type")
        if kind == "file":
            path = data.get("path")
            if not isinstance(path, str) or not 0 < len(path) <= 1000 or path[0] == "/" or ".." in path.split("/"):
                raise ResultError("source: path must be inside the connector's folder")
            if any(unicodedata.category(c) in ("Cc", "Cs") for c in path):  # Cs: half a character; can't be stored
                raise ResultError("source: path must be readable text")
            return sdk.File(path)
        if kind == "url":
            try:
                own = urls.check(self.manifest, data.get("url"), self.settings, self.secrets, self.tokens)
            except urls.UrlError as err:
                raise ResultError(f"source: the URL {err}") from None
            return sdk.Url(data["url"], headers(data.get("headers"), self.manifest.headers) if own else {})
        if kind == "held" and held:
            if "live" not in self.manifest.capabilities:
                raise ResultError("source: a held stream needs the capability live")
            return sdk.Held()
        raise ResultError("source: must be a file or a url")

    @staticmethod
    def format(data) -> sdk.Format:
        data = mapping(data, "format")
        codec = text(data, "codec", 20)
        lossless = data.get("lossless")
        if lossless is not None and not isinstance(lossless, bool):
            raise ResultError("lossless must be true or false")
        container = (text(data, "container", 20, None) or "").lower()
        return sdk.Format(
            codec=codec if codec in CODECS else "other",
            container=container if CONTAINER.fullmatch(container) else None,
            bitrate=whole(data, "bitrate", 1, 100_000),
            sample_rate=whole(data, "sample_rate", 1, 10**7),
            bit_depth=whole(data, "bit_depth", 1, 64),
            channels=whole(data, "channels", 1, 64),
            lossless=lossless,
        )

    @staticmethod
    def metadata(data) -> sdk.Metadata:
        data = mapping(data, "metadata")
        return sdk.Metadata(title=text(data, "title", 500, None), genres=texts(data, "genres"),
                            license=text(data, "license", 300, None), **tags(data))


REQUIRED = object()


def tags(data, problems: list | None = None) -> dict:
    """The tags that a list entry and the metadata share. With `problems`, one that doesn't fit is left out and noted
    there: a strange year shouldn't cost a whole entry."""
    found = {}
    for name, read in {
        "artists": lambda: artists(data, "artists"), "album": lambda: text(data, "album", 500, None),
        "album_artists": lambda: artists(data, "album_artists"),
        "track_number": lambda: whole(data, "track_number", 0, 10**5) or None,  # sources send 0 for "not known"
        "disc_number": lambda: whole(data, "disc_number", 0, 10**4) or None,
        "year": lambda: whole(data, "year", 0, 9999) or None,
        "isrcs": lambda: isrcs(data), "mbid": lambda: mbids(data),
    }.items():
        try:
            found[name] = read()
        except ResultError as err:
            if problems is None:
                raise
            problems.append(err)
    return found


def artists(data, name) -> list[sdk.Artist]:
    values = data.get(name) or []
    if not isinstance(values, list) or len(values) > 100:
        raise ResultError(f"{name} must be a list of at most 100 artists")
    found = [(text(mapping(v, name), "name", 500, None), identifier(v.get("mbid"), MBID, str.lower)) for v in values]
    return [sdk.Artist(name, mbid) for name, mbid in found if name]


def identifier(value, form, tidy) -> str | None:
    """A badly written one is the same as none: nothing could be matched by it."""
    value = tidy(value.strip()) if isinstance(value, str) else ""
    return value if form.fullmatch(value) else None


def isrcs(data) -> list[str]:
    found = (identifier(v, ISRC, lambda v: v.upper().replace("-", "")) for v in texts(data, "isrcs"))
    return list(dict.fromkeys(filter(None, found)))


def mbids(data) -> dict[str, str]:
    values = mapping(data.get("mbid") or {}, "mbid")
    if not all(isinstance(v, str) for v in values.values()):
        raise ResultError("mbid must hold texts")
    return {k: good for k in sorted(MBID_OF & values.keys()) if (good := identifier(values[k], MBID, str.lower))}


def mapping(data, name) -> dict:
    if not isinstance(data, dict):
        raise ResultError(f"{name} must be an object")
    return data


def clean(value: str) -> str:
    """Text for people: sources put anything in a title, so control characters become spaces rather than errors."""
    value = "".join(" " if unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") else c for c in value)
    return " ".join(value.split())


def text(data, name, most, default=REQUIRED):
    value = data.get(name)
    if value is None and default is not REQUIRED:
        return default
    if not isinstance(value, str) or (not (value := clean(value[: most * 4])[:most]) and default is REQUIRED):
        raise ResultError(f"{name} must be text")
    return value or default


def texts(data, name) -> list[str]:
    values = data.get(name) or []
    if not isinstance(values, list) or len(values) > 100 or not all(isinstance(v, str) for v in values):
        raise ResultError(f"{name} must be a list of at most 100 texts")
    return [v for value in values if (v := clean(value[:2000])[:500])]


def key(value, name="key") -> str:
    """Keys go back to the connector unchanged, so these are refused rather than cleaned."""
    if not isinstance(value, str) or not 1 <= len(value) <= 1000 or not value.isprintable():
        raise ResultError(f"{name} must be 1 to 1000 printable characters")
    return value


def flag(data, name) -> bool:
    value = data.get(name, False)
    if not isinstance(value, bool):
        raise ResultError(f"{name} must be true or false")
    return value


def number(data, name, low, high):
    value = data.get(name)
    if value is None:
        return None
    if type(value) not in (int, float) or not low <= value <= high:
        raise ResultError(f"{name} must be a number from {low} to {high}")
    return value


def whole(data, name, low, high):
    value = number(data, name, low, high)
    if value is not None and value != int(value):
        raise ResultError(f"{name} must be a whole number")
    return None if value is None else int(value)


def headers(data, named=()) -> dict[str, str]:
    """`named` are the manifest's, in lower case."""
    data = mapping(data or {}, "headers")
    if len(data) > 20:
        raise ResultError("headers: at most 20")
    for name, value in data.items():
        if not HEADER_NAME.fullmatch(name):
            raise ResultError("headers: a name isn't allowed")
        low = name.lower()
        if low not in HEADERS and low not in named:
            more = "; the manifest has to name it under headers" if low.startswith("x-") else ""
            raise ResultError(f"headers: {name} isn't allowed{more}")
        if not isinstance(value, str) or not re.fullmatch(r"[\x20-\x7e]{0,2000}", value):
            raise ResultError("headers: a value isn't allowed")
    if len({name.lower() for name in data}) < len(data) or sum(len(n) + len(v) for n, v in data.items()) > 8192:
        raise ResultError("headers: at most 8 KiB, and each name once")
    return dict(data)
