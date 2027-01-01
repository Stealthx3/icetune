# SPDX-License-Identifier: GPL-3.0-or-later
"""Docker kills IceTune in the middle of the change to tables version 3. Nothing of it may stay, and the next start has
to do it all. The step is held open, so that the kill can't land before or after it."""
import json
import os
import subprocess
import time

NAME, VOLUME = "icetune-image-test-kill", "icetune-image-test_kill"
ENTRIES = 30_000
# The register as IceTune wrote it before.
VERSION_2 = """
import json, sqlite3
db = sqlite3.connect("/data/register.db", autocommit=True)
db.executescript('''
    PRAGMA journal_mode = WAL;
    CREATE TABLE items (id TEXT PRIMARY KEY, instance TEXT NOT NULL, key TEXT NOT NULL, item TEXT NOT NULL,
                        gone INTEGER NOT NULL DEFAULT 0, cluster TEXT NOT NULL DEFAULT '') STRICT;
    CREATE INDEX items_cluster ON items (cluster);
    CREATE TABLE splits (id TEXT NOT NULL, part TEXT NOT NULL, PRIMARY KEY (id, part)) STRICT;
    CREATE TABLE art (id TEXT PRIMARY KEY, instance TEXT NOT NULL, path TEXT NOT NULL) STRICT;
    PRAGMA user_version = 2; BEGIN''')
for n in range(ENTRIES):
    db.execute("INSERT INTO items VALUES (?, 'files', ?, ?, 0, ?)", (f"id-{n}", f"key-{n}", json.dumps(
        {"kind": "track", "title": f"Title {n}", "album": "x" * 300, "art": f"art-{n}"}), f"id-{n}"))
db.execute("COMMIT")
db.close()
""".replace("ENTRIES", str(ENTRIES))
HOLD = """
import runpy, time
from icetune.api import store
done = store.Progress.done
def hold(self, at, total):
    done(self, at, total)
    if self.step.startswith("changing") and at > total // 2:
        time.sleep(600)
store.Progress.done = hold
runpy.run_module("icetune", run_name="__main__")
"""
HELD = "changing the entries of register.db, 66 %"
# Looks at a copy, because opening the file itself would already put it right.
LOOK = """
import json, pathlib, shutil, sqlite3
for file in pathlib.Path("/data").glob("register.db*"):
    shutil.copy(file, "/tmp")
db = sqlite3.connect("/tmp/register.db")
def one(ask):
    return db.execute(ask).fetchone()[0]
new = "kept" in [column[1] for column in db.execute("PRAGMA table_info(items)")]
changed = "SELECT count(*) FROM items WHERE kept = 1 AND size > 300 AND art = 'art-' || substr(id, 4)"
print(json.dumps({
    "version": one("PRAGMA user_version"), "entries": one("SELECT count(*) FROM items"),
    "fine": one("PRAGMA integrity_check"), "new": new, "changed": one(changed) if new else 0,
    "copy": pathlib.Path("/data/register.db.version-2").exists()}))
"""


def test(run, check):
    image, with_volume = os.environ["ICETUNE_IMAGE"], ["-v", f"{VOLUME}:/data"]

    def python(code):
        return run("docker", "run", "--rm", *with_volume, image, "python", "-c", code).decode()

    def waits(wanted, seconds=90):
        end, log = time.monotonic() + seconds, ""
        while wanted not in log and time.monotonic() < end:
            time.sleep(0.25)
            log = subprocess.run(["docker", "logs", NAME], capture_output=True, text=True).stderr
        return wanted in log, log

    try:
        python(VERSION_2)
        run("docker", "run", "-d", "--name", NAME, *with_volume, image, "python", "-c", HOLD)
        reached, log = waits(HELD)
        check("the change to new tables is under way", reached and "is ready" not in log, log)
        written = int(run("docker", "exec", NAME, "python", "-c",
                          "import os; print(os.stat('/data/register.db-wal').st_size)"))
        check("  and has written a part of it", written > 1_000_000, written)
        run("docker", "kill", NAME)
        found = json.loads(python(LOOK))
        check("killed there, the register is as it was", found == {
            "version": 2, "entries": ENTRIES, "fine": "ok", "new": False, "changed": 0, "copy": True}, found)
        run("docker", "rm", NAME)
        run("docker", "run", "-d", "--name", NAME, *with_volume, image)
        reached, log = waits("serving on port")
        check("the next start finishes it", reached and "register.db is ready" in log, log)
        run("docker", "stop", NAME)
        found = json.loads(python(LOOK))
        check("  with every entry", found == {
            "version": 3, "entries": ENTRIES, "fine": "ok", "new": True, "changed": ENTRIES, "copy": True}, found)
    finally:
        run("docker", "rm", "-f", NAME, fine=False)
        run("docker", "volume", "rm", VOLUME, fine=False)
