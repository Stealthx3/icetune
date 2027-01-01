# SPDX-License-Identifier: GPL-3.0-or-later
"""Writes a register of tables version 2 with 1,000,000 entries, as IceTune made them."""
import json
import sqlite3
import sys

db = sqlite3.connect("/data/register.db", autocommit=True)
db.executescript("""
    PRAGMA journal_mode = WAL;
    CREATE TABLE items (id TEXT PRIMARY KEY, instance TEXT NOT NULL, key TEXT NOT NULL, item TEXT NOT NULL,
                        gone INTEGER NOT NULL DEFAULT 0, cluster TEXT NOT NULL DEFAULT '') STRICT;
    CREATE INDEX items_cluster ON items (cluster);
    CREATE TABLE splits (id TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY (id, part)) STRICT;
    CREATE TABLE art (id TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL) STRICT;
    PRAGMA user_version = 2; BEGIN""")
from icetune.api.store import public_id  # noqa: E402

for n in range(int(sys.argv[1])):
    album, name = n // 10, f"source-{n % 4}"
    id, art = public_id("item", name, str(n)), public_id("art", name, str(album))
    db.execute("INSERT INTO items VALUES (?, ?, ?, ?, 0, ?)", (id, name, f"album-{album}/track-{n}.flac", json.dumps({
        "kind": "track", "title": f"A title of usual length {n}", "duration": 200.5, "live": False, "playable": True,
        "browsable": False, "artists": [{"name": "An artist"}], "album": f"An album {album}",
        "album_artists": [{"name": "An artist"}], "track_number": n % 10, "disc_number": 1, "year": 2026,
        "isrcs": ["ZZZ992601001"], "art": art}), id))
    db.execute("INSERT OR IGNORE INTO art VALUES (?, ?, ?)", (art, name, f"album-{album}/cover.jpg"))
db.execute("COMMIT")
db.close()
