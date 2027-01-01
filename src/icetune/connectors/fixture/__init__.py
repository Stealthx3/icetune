# SPDX-License-Identifier: GPL-3.0-or-later
"""The fixture provider: local test files with known tags, described by library.json in its folder (library.py writes
one). It proves IceTune's shared features with no account and no network."""
import asyncio
import json
import time

from icetune import sdk

FOLDERS = {"folder:albums": "Albums", "folder:artists": "Artists", "folder:stations": "Stations"}
AHEAD = 2.0  # seconds of audio a station sends before real time


class FixtureConnector(sdk.Connector):
    async def start(self):
        self.root = self.context.settings.get("path", "fixtures").strip("/")
        library = json.loads(await self.context.read_file(f"{self.root}/library.json"))
        self.tracks = {f"track:{t['file']}": t for t in library["tracks"]}
        self.stations = {f"station:{s['id']}": s for s in library["stations"]}
        self.items = {key: sdk.Item(key, "folder", title, browsable=True) for key, title in FOLDERS.items()}
        self.children = {key: [] for key in FOLDERS}
        for key, t in self.tracks.items():
            album, artist = f"album:{t['artist']}/{t['album']}", f"artist:{t['artist']}"
            self.add("folder:artists", sdk.Item(artist, "artist", t["artist"], browsable=True))
            by = [sdk.Artist(t["artist"])]
            self.add("folder:albums", sdk.Item(album, "album", t["album"], t["artist"], browsable=True, artists=by,
                                               year=t["year"]))
            self.add(artist, self.items[album])
            self.add(album, sdk.Item(key, "track", t["title"], t["artist"], t["duration"], playable=True,
                                     format=sdk.Format(**t["format"]), artists=by, album=t["album"],
                                     album_artists=by, track_number=t["track"], year=t["year"], isrcs=[t["isrc"]]))
        for key, s in self.stations.items():
            self.add("folder:stations", sdk.Item(key, "station", s["title"], s["tagline"], live=True, playable=True,
                                                 format=sdk.Format(**s["format"])))
        self.context.log(f"{len(self.tracks)} tracks, {len(self.stations)} stations")

    def add(self, parent, item):
        self.items.setdefault(item.key, item)
        children = self.children.setdefault(parent, [])
        if item.key not in children:
            children.append(item.key)

    def known(self, key):
        try:
            return self.items[key]
        except KeyError:
            raise sdk.NotFound(key) from None

    async def item(self, key):
        return self.known(key)

    async def browse(self, parent, limit, cursor):
        if parent is not None:
            self.known(parent)
        keys = FOLDERS if parent is None else self.children.get(parent, [])
        return sdk.page([self.items[k] for k in keys], limit, cursor)

    async def search(self, query, kinds, limit, cursor):
        words = query.casefold().split()
        found = []
        for key, item in self.items.items():
            album = self.tracks.get(key, {}).get("album", "")
            text = f"{item.title} {item.subtitle or ''} {album}".casefold()
            if item.kind != "folder" and (not kinds or item.kind in kinds) and all(w in text for w in words):
                found.append(item)
        return sdk.page(found, limit, cursor)

    async def metadata(self, key):
        item = self.known(key)
        t = self.tracks.get(key, {})
        return sdk.Metadata(title=item.title, artists=item.artists, album=item.album, album_artists=item.album_artists,
                            track_number=item.track_number, year=item.year, isrcs=item.isrcs,
                            genres=t.get("genres", []), license=t.get("license"))

    async def resolve(self, key):
        item = self.known(key)
        if not item.playable:
            raise sdk.NoSource(f"{key} can't be played")
        if key in self.stations:
            return sdk.Stream(sdk.Held(), item.format, live=True)
        return sdk.Stream(sdk.File(f"{self.root}/{self.tracks[key]['file']}"), item.format, duration=item.duration)

    async def listen(self, key):
        """A station plays its file round and round, in real time."""
        station = self.stations.get(key)
        if not station:
            raise sdk.NotFound(key)
        data = await self.context.read_file(f"{self.root}/{station['file']}")
        header, audio = data[:44], data[44:]  # the plain WAV files library.py writes
        # An unknown length, which players take as "until it ends".
        yield header[:4] + b"\xff" * 4 + header[8:40] + b"\xff" * 4
        second = int.from_bytes(header[28:32], "little")
        began, sent, at = time.monotonic(), 0, 0
        while True:
            piece = audio[at : at + second // 2]
            at = (at + len(piece)) % len(audio)
            yield piece
            sent += len(piece)
            await asyncio.sleep(max(0, sent / second - AHEAD - (time.monotonic() - began)))
