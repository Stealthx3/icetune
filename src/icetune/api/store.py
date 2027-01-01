# SPDX-License-Identifier: GPL-3.0-or-later
"""What IceTune keeps on its data volume, in two SQLite files. `config.db` holds what the administrator sets.
`register.db` holds every item id ever given out; it can't be derived again, so nothing that rebuilds data may touch it
and it belongs in the backup."""
import asyncio
import contextlib
import hashlib
import json
import logging
import os
import queue
import secrets
import sqlite3
import threading
import time
from base64 import urlsafe_b64encode
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("icetune.data")

CLOSE = 5  # seconds for the running job when IceTune ends
SCOPES = ("catalogue", "stream", "download", "record", "import")


# The version of both files' tables. Raise it with every change that an older IceTune couldn't work with, and only
# together with an entry in `upgrades` for each file whose existing tables have to change.
VERSION = 2


class DataError(Exception):
    """IceTune can't use its data folder or a file in it; the text says which, and what to do."""


@contextlib.contextmanager
def at_once(db: sqlite3.Connection):
    """All of it or nothing, and nothing by another process, such as the terminal's, in between."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")  # may fail, too, such as on a full disk; others share this connection
    except BaseException:
        if db.in_transaction:  # SQLite ends some failed ones itself
            db.execute("ROLLBACK")
        raise


def connect(path: Path, schema: str, upgrades: dict[int, str] | None = None) -> sqlite3.Connection:
    owner = f"must belong to user {os.getuid()}, who runs IceTune"
    if not os.access(path.parent, os.R_OK | os.W_OK | os.X_OK):
        raise DataError(f"the data folder {path.parent} must exist and {owner.removeprefix('must ')}")
    for file in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if file.exists() and not os.access(file, os.R_OK | os.W_OK):
            raise DataError(f"{file} {owner}")
    try:
        return _connect(path, schema, upgrades or {})
    except sqlite3.Error as err:
        raise DataError(f"{path} can't be opened: {err}") from None


def _connect(path: Path, schema: str, upgrades: dict[int, str]) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=5, autocommit=True, check_same_thread=False)
    try:
        version, = db.execute("PRAGMA user_version").fetchone()
        if version > VERSION:
            raise DataError(f"{path} was written by a newer version of IceTune. Use that version, or restore a "
                            "backup from before it")
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = FULL")
        if version == VERSION:
            run(db, schema)
            return db
        with at_once(db):
            version, = db.execute("PRAGMA user_version").fetchone()  # the terminal's commands may have been first
            for old in range(version, VERSION) if version else ():
                run(db, upgrades.get(old, ""))
            run(db, schema)
            db.execute(f"PRAGMA user_version = {VERSION}")
    except BaseException:
        db.close()
        raise
    return db


def run(db: sqlite3.Connection, script: str):
    """Like executescript, but inside a transaction."""
    for statement in filter(str.strip, script.split(";")):
        db.execute(statement)


class Store:
    """A file, and the one thread that uses it while IceTune serves. A slow disk, or another process that holds the
    file, then stops only whoever waits for an answer. At the start, and in the terminal's commands, there is nobody
    to hold up, and the methods are called directly."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        self.jobs, self.thread, self.closing = queue.SimpleQueue(), None, False

    async def ask(self, job, *args):
        """job(*args) on the thread. Whoever stops waiting takes back a job that hasn't begun. One that has begun runs
        to its end, so what belongs together goes into one job."""
        if not self.thread:
            # A daemon, because Python would otherwise wait for it at the end, however long the disk takes
            self.thread = threading.Thread(target=self._work, name="database", daemon=True)
            self.thread.start()
        future = Future()
        self.jobs.put((future, job, args))
        return await asyncio.wrap_future(future)

    def _work(self):
        while entry := self.jobs.get():
            future, job, args = entry
            if self.closing:
                future.cancel()
            if not future.set_running_or_notify_cancel():
                continue
            try:
                result = job(*args)
            except BaseException as err:
                future.set_exception(err)
            else:
                future.set_result(result)

    def close(self, until: float = 0):
        """Drop the jobs that haven't begun, and wait for the running one until then, or for CLOSE seconds. After that
        it is broken off. SQLite undoes what it hadn't finished, now or when the file is opened again."""
        if self.thread:
            self.closing = True
            self.jobs.put(None)
            self.thread.join(max(0.5, until - time.monotonic()) if until else CLOSE)
            if self.thread.is_alive():
                self.db.interrupt()
                self.thread.join(0.5)
            if self.thread.is_alive():
                logger.error("a database is still busy; what it hasn't finished is undone at the next start")
                return
        self.db.close()


def digest(token: str) -> bytes:
    """Plain SHA-256 is enough: a token is 256 random bits, so there is nothing to guess."""
    return hashlib.sha256(token.encode()).digest()


@dataclass(frozen=True)
class Client:
    id: str
    name: str
    scopes: tuple[str, ...]


@dataclass(frozen=True)
class InstanceConfig:
    id: str
    connector: str
    name: str | None
    settings: dict = field(repr=False)  # may hold secrets


class Config(Store):
    def __init__(self, folder: Path):
        super().__init__(connect(folder / "config.db", """
            CREATE TABLE IF NOT EXISTS clients (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, digest BLOB NOT NULL UNIQUE, scopes TEXT NOT NULL) STRICT;
            CREATE TABLE IF NOT EXISTS instances (
                position INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, connector TEXT NOT NULL, name TEXT,
                settings TEXT NOT NULL) STRICT;
        """))
        self.out, self.tell = set(), []  # clients removed by this process, and whom to tell about one

    # Clients. Nothing is cached: a client removed by another process is out with its next request. Only an open stream
    # goes on for a while if the disk doesn't answer.

    def add_client(self, name: str, scopes) -> tuple[Client, str]:
        """The new client and its token, which is not kept and can't be shown again."""
        if unknown := set(scopes) - set(SCOPES):
            raise ValueError(f"no such scope: {', '.join(sorted(unknown))}")
        client = Client(secrets.token_hex(8), name, tuple(s for s in SCOPES if s in scopes))
        token = "itk_" + secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO clients VALUES (?, ?, ?, ?)",
                        (client.id, name, digest(token), " ".join(client.scopes)))
        return client, token

    def _clients(self, where="", *args) -> list[Client]:
        rows = self.db.execute(f"SELECT id, name, scopes FROM clients {where}", args)
        return [Client(id, name, tuple(scopes.split())) for id, name, scopes in rows]

    def clients(self) -> list[Client]:
        return self._clients("ORDER BY name, id")

    def client(self, id: str) -> Client | None:
        return next(iter(self._clients("WHERE id = ?", id)), None)

    def client_of(self, token: str) -> Client | None:
        return next(iter(self._clients("WHERE digest = ?", digest(token))), None)

    def streaming(self) -> set[str]:
        """The ids of those that may stream."""
        return {client.id for client in self._clients() if "stream" in client.scopes}

    def shut_out(self, id: str):
        """What this process does about a client it has removed, without asking the disk. On the event loop."""
        self.out.add(id)
        for tell in self.tell:
            tell(id)

    def remove_client(self, id: str) -> bool:
        return self.db.execute("DELETE FROM clients WHERE id = ?", (id,)).rowcount > 0

    # Connector instances, in the administrator's order

    def add_instance(self, id: str, connector: str, name: str | None, settings: dict):
        self.db.execute("INSERT INTO instances (id, connector, name, settings) VALUES (?, ?, ?, ?)",
                        (id, connector, name, json.dumps(settings)))

    def instances(self) -> list[InstanceConfig]:
        rows = self.db.execute("SELECT id, connector, name, settings FROM instances ORDER BY position")
        return [InstanceConfig(id, connector, name, json.loads(settings)) for id, connector, name, settings in rows]

    def change_instance(self, id: str, name: str | None, settings: dict):
        self.db.execute("UPDATE instances SET name = ?, settings = ? WHERE id = ?", (name, json.dumps(settings), id))

    def remove_instance(self, id: str) -> bool:
        return self.db.execute("DELETE FROM instances WHERE id = ?", (id,)).rowcount > 0


def public_id(*parts: str) -> str:
    """The same id for the same parts, for good: 192 bits of a hash, in letters an address can hold."""
    return urlsafe_b64encode(hashlib.sha256("\0".join(parts).encode()).digest()[:24]).decode()


@dataclass(frozen=True)
class Source:
    """One connector instance's entry for an item, as it was last seen. `item` holds the contract's fields that don't
    depend on the source being there. The id comes from instance and key alone, so it is the same after a rebuild."""

    id: str
    instance: str
    key: str
    item: dict
    gone: bool


# These say where a track is on one release, so they only make sense together.
RELEASE = ("album", "album_artists", "track_number", "disc_number", "year")


@dataclass(frozen=True)
class Known:
    """An item: one source, or several that were joined because they are the same thing. Its id is the id of its first
    source, and the ids of the others lead to it as well. So whatever is joined or split, an id always leads to the
    item that its own source is in, and no table of old ids can be lost."""

    sources: tuple[Source, ...]
    split_into: tuple[str, ...] = ()

    @property
    def id(self) -> str:
        return self.sources[0].id

    @property
    def aliases(self) -> tuple[str, ...]:
        return tuple(s.id for s in self.sources[1:])

    @property
    def gone(self) -> bool:
        return all(s.gone for s in self.sources)

    @property
    def item(self) -> dict:
        """What the first source says, and from the others what it doesn't know."""
        item = {}
        for source in self.sources:
            new = {k: v for k, v in source.item.items() if v is not None and k != "format"}
            if "album" in item:
                new = {k: v for k, v in new.items() if k not in RELEASE}
            elif "album" in new:  # never one release's title with another one's number
                item = {k: v for k, v in item.items() if k not in RELEASE}
            item = new | item
        return {"duration": None} | item | {"browsable": any(s.item.get("browsable") for s in self.sources)}


class Register(Store):
    """`items` has a row for each source's entry; `cluster` is the id of the item it belongs to. `splits` remembers
    which entries left an item."""

    def __init__(self, folder: Path):
        super().__init__(connect(folder / "register.db", """
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY, instance TEXT NOT NULL, key TEXT NOT NULL, item TEXT NOT NULL,
                gone INTEGER NOT NULL DEFAULT 0, cluster TEXT NOT NULL DEFAULT '') STRICT;
            CREATE INDEX IF NOT EXISTS items_cluster ON items (cluster);
            CREATE TABLE IF NOT EXISTS splits (
                id TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY (id, part)) STRICT;
            CREATE TABLE IF NOT EXISTS art (
                id TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL) STRICT;
        """, {1: "ALTER TABLE items ADD COLUMN cluster TEXT NOT NULL DEFAULT ''; UPDATE items SET cluster = id;"}))

    def remember(self, instance: str, seen: list[tuple[str, dict, str | None]]) -> list[Known]:
        """The items that a source's entries belong to. Each of `seen` is the source's key, the entry and the path of
        its artwork. Unchanged rows aren't written."""
        rows, art = [], []
        for key, item, path in seen:
            if path is not None:
                item = item | {"art": public_id("art", instance, path)}
                art.append((item["art"], instance, path))
            id = public_id("item", instance, key)
            rows.append((id, instance, key, json.dumps(item, ensure_ascii=False), id))
        with at_once(self.db):
            self.db.executemany("""
                INSERT INTO items VALUES (?, ?, ?, ?, 0, ?) ON CONFLICT (id) DO UPDATE
                SET item = excluded.item, gone = 0 WHERE item <> excluded.item OR gone""", rows)
            self.db.executemany("INSERT INTO art VALUES (?, ?, ?) ON CONFLICT DO NOTHING", art)
        return [self.item(row[0]) for row in rows]

    def item(self, id: str) -> Known | None:
        """The item that this id leads to now."""
        rows = self.db.execute("""
            SELECT id, instance, key, item, gone FROM items
            WHERE cluster = (SELECT cluster FROM items WHERE id = ?) ORDER BY id <> cluster, rowid""", (id,)).fetchall()
        if not rows:
            return None
        parts = self.db.execute("""
            SELECT DISTINCT part.cluster FROM splits JOIN items AS kept ON kept.id = splits.id
            JOIN items AS part ON part.id = splits.part
            WHERE kept.cluster = ?1 AND part.cluster <> ?1 ORDER BY part.cluster""", (rows[0][0],))
        return Known(tuple(Source(*row[:3], json.loads(row[3]), bool(row[4])) for row in rows),
                     tuple(part for part, in parts))

    def items(self, ids) -> list[Known | None]:
        return [self.item(id) for id in ids]

    def mark_gone(self, id: str) -> bool:
        """`id` is a source's entry. The item is gone once all of its sources are; returns whether it is."""
        self.db.execute("UPDATE items SET gone = 1 WHERE id = ?", (id,))
        return bool((known := self.item(id)) and known.gone)

    # Joining and splitting. Nothing does either by itself yet: see docs/ITEMS.md.

    def join(self, one: str, other: str) -> Known:
        """Makes two items one. It keeps the id of the one that IceTune has known for longer."""
        with at_once(self.db):
            items = [self.item(one), self.item(other)]
            if None in items or any(it.gone for it in items):
                raise ValueError("only items that are there can be joined")
            if len({it.item["kind"] for it in items}) > 1:
                raise ValueError("only items of one kind can be joined")
            first, second = sorted((it.id for it in items), key=lambda id: self.db.execute(
                "SELECT rowid FROM items WHERE id = ?", (id,)).fetchone())
            self.db.execute("UPDATE items SET cluster = ? WHERE cluster = ?", (first, second))
        return self.item(first)

    def split(self, id: str, sources: set[str]) -> tuple[Known, Known]:
        """Takes these sources' entries out of an item. Every id stays with its own source. Returns the part with the
        item's old id, and the other one."""
        with at_once(self.db):
            known = self.item(id)
            if not known or not sources <= {s.id for s in known.sources}:
                raise ValueError("these aren't sources of this item")
            taken = [s for s in known.sources if (s.id in sources) != (known.id in sources)]
            if all(s.gone for s in taken) or all(s.gone for s in known.sources if s not in taken):
                raise ValueError("each part needs a source that is there")
            part = taken[0].id
            self.db.executemany("UPDATE items SET cluster = ? WHERE id = ?", [(part, s.id) for s in taken])
            self.db.execute("INSERT OR IGNORE INTO splits VALUES (?, ?)", (known.id, part))
        return self.item(known.id), self.item(part)

    def art(self, id: str) -> tuple[str, str] | None:
        """The connector instance and the path in its folder."""
        return self.db.execute("SELECT instance, path FROM art WHERE id = ?", (id,)).fetchone()
