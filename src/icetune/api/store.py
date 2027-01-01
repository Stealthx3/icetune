# SPDX-License-Identifier: GPL-3.0-or-later
"""What IceTune keeps on its data volume, in two SQLite files. `config.db` holds what the administrator sets.
`register.db` holds every item id ever given out; it can't be derived again, so nothing that rebuilds data may touch it
and it belongs in the backup."""
import hashlib
import json
import os
import secrets
import sqlite3
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from pathlib import Path

SCOPES = ("catalogue", "stream", "download", "record", "import")


# The version of both files' tables. Raise it with every change that an older IceTune couldn't work with, and only
# together with code in `connect` that changes existing tables first: as it is, an old file would only get the number.
VERSION = 1


class DataError(Exception):
    """IceTune can't use its data folder or a file in it; the text says which, and what to do."""


def connect(path: Path, schema: str) -> sqlite3.Connection:
    owner = f"must belong to user {os.getuid()}, who runs IceTune"
    if not os.access(path.parent, os.R_OK | os.W_OK | os.X_OK):
        raise DataError(f"the data folder {path.parent} must exist and {owner.removeprefix('must ')}")
    for file in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if file.exists() and not os.access(file, os.R_OK | os.W_OK):
            raise DataError(f"{file} {owner}")
    try:
        return _connect(path, schema)
    except sqlite3.Error as err:
        raise DataError(f"{path} can't be opened: {err}") from None


def _connect(path: Path, schema: str) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=5, autocommit=True)
    try:
        version, = db.execute("PRAGMA user_version").fetchone()
        if version > VERSION:
            raise DataError(f"{path} was written by a newer version of IceTune. Use that version, or restore a "
                            "backup from before it")
        db.execute("PRAGMA journal_mode = WAL")
        db.execute("PRAGMA synchronous = FULL")
        db.executescript(schema)
        if version < VERSION:
            db.execute(f"PRAGMA user_version = {VERSION}")
    except BaseException:
        db.close()
        raise
    return db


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
    settings: dict


class Config:
    def __init__(self, folder: Path):
        self.db = connect(folder / "config.db", """
            CREATE TABLE IF NOT EXISTS clients (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, digest BLOB NOT NULL UNIQUE, scopes TEXT NOT NULL) STRICT;
            CREATE TABLE IF NOT EXISTS instances (
                position INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, connector TEXT NOT NULL, name TEXT,
                settings TEXT NOT NULL) STRICT;
        """)

    def close(self):
        self.db.close()

    # Clients. Nothing is cached: a client removed by another process is out with its next request.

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
class Known:
    """An item as it was last seen. `item` holds the contract's fields that don't depend on its source being there."""

    id: str
    instance: str
    key: str
    item: dict
    gone: bool


class Register:
    def __init__(self, folder: Path):
        self.db = connect(folder / "register.db", """
            CREATE TABLE IF NOT EXISTS items (
                id TEXT PRIMARY KEY, instance TEXT NOT NULL, key TEXT NOT NULL, item TEXT NOT NULL,
                gone INTEGER NOT NULL DEFAULT 0) STRICT;
            CREATE TABLE IF NOT EXISTS art (
                id TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL) STRICT;
        """)

    def close(self):
        self.db.close()

    def remember(self, instance: str, seen: list[tuple[str, dict, str | None]]) -> list[Known]:
        """Each of `seen` is a source's key, the item and the path of its artwork. Unchanged rows aren't written."""
        known, art = [], []
        for key, item, path in seen:
            if path is not None:
                item = item | {"art": public_id("art", instance, path)}
                art.append((item["art"], instance, path))
            known.append(Known(public_id("item", instance, key), instance, key, item, False))
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.executemany("""
                INSERT INTO items VALUES (?, ?, ?, ?, 0) ON CONFLICT (id) DO UPDATE SET item = excluded.item, gone = 0
                WHERE item <> excluded.item OR gone""",
                [(k.id, k.instance, k.key, json.dumps(k.item, ensure_ascii=False)) for k in known])
            self.db.executemany("INSERT INTO art VALUES (?, ?, ?) ON CONFLICT DO NOTHING", art)
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        return known

    def item(self, id: str) -> Known | None:
        row = self.db.execute("SELECT id, instance, key, item, gone FROM items WHERE id = ?", (id,)).fetchone()
        return row and Known(row[0], row[1], row[2], json.loads(row[3]), bool(row[4]))

    def mark_gone(self, id: str):
        self.db.execute("UPDATE items SET gone = 1 WHERE id = ?", (id,))

    def art(self, id: str) -> tuple[str, str] | None:
        """The connector instance and the path in its folder."""
        return self.db.execute("SELECT instance, path FROM art WHERE id = ?", (id,)).fetchone()
