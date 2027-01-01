# SPDX-License-Identifier: GPL-3.0-or-later
"""What IceTune keeps on its data volume, in two SQLite files. `config.db` holds what the administrator sets.
`register.db` holds every item id ever given out; it can't be derived again, so nothing that rebuilds data may touch it
and it belongs in the backup."""
import asyncio
import contextlib
import hashlib
import itertools
import json
import logging
import os
import queue
import re
import secrets
import shutil
import sqlite3
import threading
import time
from base64 import urlsafe_b64encode
from collections import Counter
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger("icetune.data")
clock = time.monotonic

CLOSE = 5  # seconds for the running job when IceTune ends
SCOPES = ("catalogue", "stream", "download", "record", "import")


# The version of both files' tables. Raise it with every change that an older IceTune couldn't work with, and only
# together with an entry in `upgrades` for each file whose existing tables have to change.
VERSION = 3

# The register's size. An ordinary entry takes about 700 bytes.
MAX_ENTRIES, SLACK = 1_000_000, 20_000  # room is made above the first, and above both nothing new comes in
MAX_BYTES = 2 * 1024 ** 3
EVERY = 5  # seconds between two lines in the log while tables change
ROOM = 3  # how many times a file's size its change needs at most, the copy included (docs/ADMIN.md)
PIECE = 500  # entries removed at once, so that other jobs get in between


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


def connect(path: Path, schema: str, upgrades: dict | None = None) -> sqlite3.Connection:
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


def _connect(path: Path, schema: str, upgrades: dict) -> sqlite3.Connection:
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
        with Progress(path) as progress:
            if version:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            with at_once(db):
                version, = db.execute("PRAGMA user_version").fetchone()  # the terminal's commands may have been first
                if 0 < version < VERSION:
                    progress.at("making a copy")
                    copy(path, version, progress)
                    for old in range(version, VERSION):
                        change = upgrades.get(old, "")
                        change(db, progress) if callable(change) else run(db, change)
                    progress.at("making its indexes")
                run(db, schema)
                db.execute(f"PRAGMA user_version = {VERSION}")
                if progress.step:
                    progress.at("writing it to the disk")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()  # the change may have made it as large as the file
    except BaseException:
        db.close()
        raise
    return db


class Progress:
    """Says in the log how far a change of the tables is. With many entries it takes minutes, and somebody who sees
    nothing would end IceTune half-way."""

    def __init__(self, path: Path):
        self.name, self.step, self.part = path.name, None, ""
        self.over = threading.Event()

    def __enter__(self):
        self.began = clock()
        return self

    def __exit__(self, kind, *_):
        self.over.set()
        if self.step and not kind:
            logger.info("%s is ready, after %.0f seconds", self.name, clock() - self.began)

    def at(self, step: str):
        if not self.step:
            logger.info("%s changes for this version of IceTune. Please let it finish", self.name)
            threading.Thread(target=self.tell, name="progress", daemon=True).start()
        self.step, self.part = step, ""

    def done(self, done: int, total: int):
        self.part = f", {100 * done // max(total, 1)} %"

    def tell(self):
        """On a thread of its own, because one statement can take long."""
        while not self.over.wait(EVERY):
            logger.info("%s: %s%s", self.name, self.step, self.part)


def copy(path: Path, version: int, progress: Progress):
    """Keeps the file as it is beside it, before its tables change: an older IceTune can't read the new ones. Nobody
    writes meanwhile, because the caller holds the file."""
    kept, new = Path(f"{path}.version-{version}"), Path(f"{path}.version-{version}.new")
    log = Path(f"{path}-wal")
    more = log.stat().st_size if log.exists() else 0
    now = path.stat()
    size = now.st_size + more
    try:
        new.unlink(missing_ok=True)
        # A try before this one may have made the copy already. Nothing has changed since if the file is no younger.
        made = not more and kept.exists() and (kept.stat().st_mtime_ns, kept.stat().st_size) > (now.st_mtime_ns, 0)
        need = ROOM * size - (size if made else 0)
        if shutil.disk_usage(path.parent).free < need:  # the copy, and the change itself
            raise OSError(f"the disk has too little room; it needs {need // 1024 ** 2 + 1} MB")
        if made:
            return
        os.close(os.open(new, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with contextlib.closing(sqlite3.connect(path)) as source, contextlib.closing(sqlite3.connect(new)) as target:
            source.backup(target, pages=2000, progress=lambda _, left, pages: progress.done(pages - left, pages))
        for file in (new, path.parent):
            at = os.open(file, os.O_RDONLY)
            try:
                os.fsync(at)
            finally:
                os.close(at)
            if file == new:
                os.replace(new, kept)
    except (OSError, sqlite3.Error) as err:
        with contextlib.suppress(OSError):
            new.unlink()
        raise DataError(f"{path} has to change for this version of IceTune, and the copy before that can't be made: "
                        f"{err}. Nothing was changed") from None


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
            CREATE TABLE IF NOT EXISTS former (
                id TEXT NOT NULL, connector TEXT NOT NULL, PRIMARY KEY (id, connector)) STRICT;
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
        with at_once(self.db):
            self.db.execute("INSERT OR IGNORE INTO former SELECT id, connector FROM instances WHERE id = ?", (id,))
            return self.db.execute("DELETE FROM instances WHERE id = ?", (id,)).rowcount > 0

    def used_before(self, id: str, connector: str) -> bool:
        """Whether a removed instance of this connector had the id. Its items' ids then work again."""
        return bool(self.db.execute("SELECT 1 FROM former WHERE id = ? AND connector = ?", (id, connector)).fetchone())

    def free_id(self, id: str) -> str:
        """One like it that no instance has or had."""
        base = re.sub(r"-[0-9]+$", "", id)[:55]
        return next(new for n in itertools.count(2) if not self.db.execute(
            "SELECT 1 FROM instances WHERE id = ?1 UNION SELECT 1 FROM former WHERE id = ?1",
            (new := f"{base}-{n}",)).fetchone())


def day() -> int:
    return int(time.time() // 86400)


def public_id(*parts: str) -> str:
    """The same id for the same parts, for good: 192 bits of a hash, in letters an address can hold."""
    return urlsafe_b64encode(hashlib.sha256("\0".join(parts).encode()).digest()[:24]).decode()


@dataclass(frozen=True)
class Source:
    """One connector instance's entry for an item, as it was last seen. `item` holds the contract's fields that don't
    depend on the source being there. The id comes from connector, instance and key alone, so it is the same after a
    rebuild, and an instance id that another connector gets later never leads to that one."""

    id: str
    instance: str
    connector: str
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
    which entries left an item. `seen` is the day a source last named it. `kept` are those that an app has opened, and
    joined ones: they never make room for others."""

    def __init__(self, folder: Path, connectors: dict[str, str] | None = None):
        """`connectors` are the instances' now. Entries from before version 3 get them."""
        def to_3(db, progress):
            progress.at("adding columns")
            run(db, """
                ALTER TABLE items ADD COLUMN connector TEXT NOT NULL DEFAULT '';
                ALTER TABLE items ADD COLUMN art TEXT;
                ALTER TABLE items ADD COLUMN seen INTEGER NOT NULL DEFAULT 0;
                ALTER TABLE items ADD COLUMN kept INTEGER NOT NULL DEFAULT 0;
                ALTER TABLE art ADD COLUMN connector TEXT NOT NULL DEFAULT ''""")
            progress.at("changing its entries")
            whose = json.dumps(connectors or {})
            of = "connector = coalesce((SELECT value FROM json_each(:whose) WHERE key = instance), '')"
            db.execute(f"UPDATE art SET {of}", {"whose": whose})
            last = db.execute("SELECT max(rowid) FROM items").fetchone()[0] or 0
            for at in range(0, last, 10_000):
                db.execute(f"UPDATE items SET kept = 1, art = json_extract(item, '$.art'), {of} "
                           "WHERE rowid > :at AND rowid <= :at + 10000", {"whose": whose, "at": at})
                progress.done(at, last)

        super().__init__(connect(folder / "register.db", """
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY, instance TEXT NOT NULL, key TEXT NOT NULL, item TEXT NOT NULL,
                gone INTEGER NOT NULL DEFAULT 0, cluster TEXT NOT NULL DEFAULT '', connector TEXT NOT NULL DEFAULT '',
                art TEXT, seen INTEGER NOT NULL DEFAULT 0, kept INTEGER NOT NULL DEFAULT 0) STRICT;
            CREATE INDEX IF NOT EXISTS items_cluster ON items (cluster);
            CREATE INDEX IF NOT EXISTS items_art ON items (art);
            CREATE INDEX IF NOT EXISTS items_room ON items (instance, kept, seen);
            CREATE TABLE IF NOT EXISTS splits (
                id TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY (id, part)) STRICT;
            CREATE TABLE IF NOT EXISTS art (
                id TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL,
                connector TEXT NOT NULL DEFAULT '') STRICT;
        """, {1: "ALTER TABLE items ADD COLUMN cluster TEXT NOT NULL DEFAULT ''; UPDATE items SET cluster = id;",
              2: to_3}))
        self.counts = Counter(dict(self.db.execute("SELECT instance, count(*) FROM items GROUP BY instance")))
        self.full = False  # whether new entries are refused, because nothing may make room for them

    def remember(self, instance: str, seen: list[tuple[str, dict, str | None]], connector: str = "") -> list:
        """The items that a source's entries belong to. Each of `seen` is the source's key, the entry and the path of
        its artwork. Unchanged rows are written once a day. New entries that a full register refuses are None."""
        today, rows, art = day(), {}, {}
        ids = []
        for key, item, path in seen:
            picture = None
            if path is not None:
                picture = public_id("art", connector, instance, path)
                item = item | {"art": picture}
            ids.append(id := public_id("item", connector, instance, key))
            rows[id] = (id, instance, key, json.dumps(item, ensure_ascii=False), id, connector, picture, today)
            art[id] = (picture, instance, path, connector)
        with at_once(self.db):
            before = dict(self.db.execute(
                "SELECT id, art FROM items WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(ids),)))
            new = [id for id in rows if id not in before]
            room = MAX_ENTRIES + SLACK - self.counts.total() if self.bytes() <= MAX_BYTES * 1.02 else 0
            refused = new[max(0, room):]
            for id in refused:
                del rows[id], art[id]
            self.db.executemany("""
                INSERT INTO items (id, instance, key, item, cluster, connector, art, seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE
                SET item = excluded.item, art = excluded.art, seen = excluded.seen, gone = 0
                WHERE item <> excluded.item OR gone OR seen < excluded.seen""", rows.values())
            self.db.executemany("INSERT INTO art VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING",
                                [picture for picture in art.values() if picture[0]])
            self._drop_art({old for id, old in before.items() if old != art[id][0]})
        self.counts[instance] += len(new) - len(refused)
        if refused:
            self.full = True
        elif not self.over():
            self.full = False
        return [self.item(id) for id in ids]

    # Its size

    def bytes(self) -> int:
        """What is in use. The file itself doesn't shrink, but the rest of it is used again."""
        pages, free, size = (self.db.execute(f"PRAGMA {name}").fetchone()[0]
                             for name in ("page_count", "freelist_count", "page_size"))
        return (pages - free) * size

    def over(self, part: float = 1) -> bool:
        return self.counts.total() > MAX_ENTRIES * part or self.bytes() > MAX_BYTES * part

    def make_room(self) -> bool:
        """Remove a small piece of what no app has opened: what wasn't seen for longest, from the instance that has
        most, so that one connector can't push out the others' entries. Returns whether to go on."""
        if not self.over(0.99):
            self.full = False
            return False
        for instance, _ in self.counts.most_common():
            found = self.db.execute("SELECT id, art FROM items WHERE instance = ? AND kept = 0 ORDER BY seen, rowid "
                                    "LIMIT ?", (instance, PIECE)).fetchall()
            if found:
                with at_once(self.db):
                    self.db.executemany("DELETE FROM items WHERE id = ?", [(id,) for id, _ in found])
                    self._drop_art({art for _, art in found})
                self.counts[instance] -= len(found)
                self.full = False
                return True
        self.full = self.over()
        return False

    def _drop_art(self, ids: set):
        """Of these, the ones that no entry has any more."""
        self.db.executemany("DELETE FROM art WHERE id = ?1 AND NOT EXISTS (SELECT 1 FROM items WHERE art = ?1)",
                            [(id,) for id in ids if id])

    def item(self, id: str) -> Known | None:
        """The item that this id leads to now."""
        rows = self.db.execute("""
            SELECT id, instance, connector, key, item, gone FROM items
            WHERE cluster = (SELECT cluster FROM items WHERE id = ?) ORDER BY id <> cluster, rowid""", (id,)).fetchall()
        if not rows:
            return None
        parts = self.db.execute("""
            SELECT DISTINCT part.cluster FROM splits JOIN items AS kept ON kept.id = splits.id
            JOIN items AS part ON part.id = splits.part
            WHERE kept.cluster = ?1 AND part.cluster <> ?1 ORDER BY part.cluster""", (rows[0][0],))
        return Known(tuple(Source(*row[:4], json.loads(row[4]), bool(row[5])) for row in rows),
                     tuple(part for part, in parts))

    def open(self, id: str) -> Known | None:
        """The same for an app that wants this one. It may have stored the id, so its entries stay from now on."""
        known = self.item(id)
        if known and self.db.execute("SELECT 1 FROM items WHERE cluster = ? AND NOT kept", (known.id,)).fetchone():
            with contextlib.suppress(sqlite3.OperationalError):  # a full disk mustn't stop anybody from playing
                self.db.execute("UPDATE items SET kept = 1 WHERE cluster = ?", (known.id,))
        return known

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
            self.db.execute("UPDATE items SET cluster = ?1, kept = 1 WHERE cluster IN (?1, ?2)", (first, second))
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

    def art(self, id: str) -> tuple[str, str, str] | None:
        """The connector instance, the path in its folder, and the connector."""
        return self.db.execute("SELECT instance, path, connector FROM art WHERE id = ?", (id,)).fetchone()
