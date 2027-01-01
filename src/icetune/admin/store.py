# SPDX-License-Identifier: GPL-3.0-or-later
"""Codes, signed-in browsers and the panel's log, in config.db. Codes and sessions are kept as hashes only."""
import re
import secrets
import time
from dataclasses import dataclass

from icetune.api.store import Config, at_once, digest

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # no I, L, O or U, which are misread
CODE_LENGTH = 16  # 80 random bits
CODE = re.compile(f"[{ALPHABET}]{{{CODE_LENGTH}}}")
SECRET = re.compile(r"[A-Za-z0-9_-]{43}")  # what token_urlsafe(32) makes
CODE_LIFE = 15 * 60
IDLE = 30 * 86400  # since the last use
LIFE = 90 * 86400  # whatever happens
TOUCH = 3600  # seconds after which a use is written down again
LOG_LINES = 1000
TERMINAL = "terminal"
clock = time.time
TABLES = """
    CREATE TABLE IF NOT EXISTS admin_code (
        one INTEGER PRIMARY KEY CHECK (one = 1), digest BLOB NOT NULL, expires REAL NOT NULL,
        who TEXT NOT NULL) STRICT;
    CREATE TABLE IF NOT EXISTS admin_sessions (
        id TEXT PRIMARY KEY, cookie BLOB NOT NULL UNIQUE, key BLOB NOT NULL, browser TEXT NOT NULL,
        method TEXT NOT NULL, identity TEXT, created REAL NOT NULL, used REAL NOT NULL) STRICT;
    CREATE TABLE IF NOT EXISTS admin_log (
        n INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, who TEXT NOT NULL, what TEXT NOT NULL,
        about TEXT NOT NULL) STRICT;
    CREATE TABLE IF NOT EXISTS admin_wrong_codes (
        one INTEGER PRIMARY KEY CHECK (one = 1), count INTEGER NOT NULL, since REAL NOT NULL, at REAL NOT NULL) STRICT;
"""


@dataclass(frozen=True)
class Session:
    id: str
    browser: str
    method: str
    created: float
    used: float


def tidy(code: str) -> str:
    """As it was printed, whatever a person made of it."""
    return code.upper().replace("-", "").replace(" ", "").translate(str.maketrans("OIL", "011"))


class Admins:
    def __init__(self, config: Config):
        self.db = config.db
        self.db.executescript(TABLES)

    def at_once(self):
        return at_once(self.db)

    # Codes. There is one at most, and a new one replaces it.

    def new_code(self, by: str) -> str:
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        self.db.execute("INSERT OR REPLACE INTO admin_code VALUES (1, ?, ?, ?)",
                        (digest(code), clock() + CODE_LIFE, by))
        self.note(by, "made a sign-in code")
        return "-".join(code[n:n + 4] for n in range(0, CODE_LENGTH, 4))

    def sign_in(self, code: str, browser: str) -> tuple[str, str] | None:
        """A new session's cookie and key for the right code, which is used up by that. None for a wrong one."""
        if not CODE.fullmatch(code := tidy(code)):
            return None
        wanted = digest(code)
        if not self.db.execute("SELECT 1 FROM admin_code WHERE digest = ?", (wanted,)).fetchone():
            return None
        with self.at_once():
            # Deleting it decides who was first.
            used = self.db.execute("DELETE FROM admin_code WHERE digest = ? AND expires > ?", (wanted, clock()))
            return self.new_session("code", browser) if used.rowcount else None

    # Sessions. Nothing is cached, so that one ended from the terminal is out with its next request.

    def new_session(self, method: str, browser: str, identity: str | None = None) -> tuple[str, str]:
        """Its cookie and its key. Browsers send a cookie to every port of a server, so over plain HTTP its other
        services get it, too. The key is kept where only this port's page can read it, and only both together count.
        `method` and `identity` leave room for signing in through Keycloak: who it was, by issuer and subject."""
        cookie, key = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        id, now = secrets.token_hex(4), clock()
        self.db.execute("INSERT INTO admin_sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (id, digest(cookie), digest(key), browser, method, identity, now, now))
        self.note(id, "signed in", browser)
        return cookie, key

    def sessions(self) -> list[Session]:
        now = clock()
        self.db.execute("DELETE FROM admin_sessions WHERE used <= ? OR created <= ?", (now - IDLE, now - LIFE))
        return [Session(*row) for row in self.db.execute(
            "SELECT id, browser, method, created, used FROM admin_sessions ORDER BY created DESC, id")]

    def session(self, cookie: str, key: str, use: bool = True) -> Session | None:
        if not SECRET.fullmatch(cookie) or not SECRET.fullmatch(key):
            return None
        now = clock()
        row = self.db.execute("SELECT id, browser, method, created, used FROM admin_sessions WHERE cookie = ? AND "
                              "key = ? AND used > ? AND created > ?",
                              (digest(cookie), digest(key), now - IDLE, now - LIFE)).fetchone()
        if row and use and now - row[4] >= TOUCH:
            self.db.execute("UPDATE admin_sessions SET used = ? WHERE id = ?", (now, row[0]))
        return row and Session(*row)

    def end(self, id: str, by: str) -> bool:
        """Also the code it made: whoever had this browser could come back with it."""
        with self.at_once():
            ended = self.db.execute("DELETE FROM admin_sessions WHERE id = ?", (id,)).rowcount > 0
            if ended:
                self.db.execute("DELETE FROM admin_code WHERE who = ?", (id,))
                self.note(by, "signed out" if by == id else "ended a session", "" if by == id else id)
        return ended

    def end_all(self, by: str) -> int:
        """All but the one that asks. Also the code: whoever could read it could come back."""
        with self.at_once():
            self.db.execute("DELETE FROM admin_code")
            ended = self.db.execute("DELETE FROM admin_sessions WHERE id <> ?", (by,)).rowcount
            self.note(by, "ended all other sessions" if by != TERMINAL else "ended all sessions")
        return ended

    # The log. Never a secret, and never a setting's value.

    def note(self, by: str, what: str, about: str = ""):
        """`by` is a session's id or TERMINAL."""
        self.db.execute("INSERT INTO admin_log (at, who, what, about) VALUES (?, ?, ?, ?)",
                        (clock(), by, what, about[:200]))
        self.db.execute("DELETE FROM admin_log WHERE n <= (SELECT n FROM admin_log ORDER BY n DESC LIMIT 1 OFFSET ?)",
                        (LOG_LINES,))  # by their count, because `note_again` leaves gaps

    def note_again(self, by: str, what: str, id: str):
        """One line for each session and instance, with their number, so that tries push nothing out of the log."""
        with self.at_once():
            before = self.db.execute("DELETE FROM admin_log WHERE who = ? AND what = ? AND (about = ? OR about LIKE ?) "
                                     "RETURNING about", (by, what, id, f"{id}, % times")).fetchall()
            count = 1 + sum(int(about.split()[1]) if " " in about else 1 for about, in before)
            self.note(by, what, f"{id}, {count} times" if before else id)

    def note_wrong_code(self):
        """Counted in one place of their own, because anybody can enter them: they push nothing out of the log."""
        self.db.execute("INSERT INTO admin_wrong_codes VALUES (1, 1, ?1, ?1) "
                        "ON CONFLICT DO UPDATE SET count = count + 1, at = excluded.at", (clock(),))

    def log(self, most: int = 100) -> list[dict]:
        """The newest first. All wrong codes are one line, with `count` and `since`, at the time of the last."""
        rows = self.db.execute("SELECT at, who, what, about FROM admin_log ORDER BY n DESC LIMIT ?", (most,))
        lines = [dict(zip(("at", "who", "what", "about"), row, strict=True)) for row in rows]
        for count, since, at in self.db.execute("SELECT count, since, at FROM admin_wrong_codes"):
            lines.append({"at": at, "who": "", "what": "entered a wrong code", "about": "", "count": count,
                          "since": since})
        return sorted(lines, key=lambda line: -line["at"])
