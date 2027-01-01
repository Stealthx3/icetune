# SPDX-License-Identifier: GPL-3.0-or-later
"""Codes, signed-in browsers and the panel's log, in config.db. Codes and sessions are kept as hashes only."""
import secrets
import time
from dataclasses import dataclass

from icetune.api.store import Config, digest

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # no I, L, O or U, which are misread
CODE_LENGTH = 16  # 80 random bits
CODE_LIFE = 15 * 60
IDLE = 30 * 86400  # since the last use
LIFE = 90 * 86400  # whatever happens
TOUCH = 3600  # seconds after which a use is written down again
LOG_LINES = 1000
WRONG_AGAIN = 3600  # seconds in which only the first wrong code goes into the log, so that others can't flush it
TERMINAL = "terminal"
clock = time.time
TABLES = """
    CREATE TABLE IF NOT EXISTS admin_code (
        one INTEGER PRIMARY KEY CHECK (one = 1), digest BLOB NOT NULL, expires REAL NOT NULL) STRICT;
    CREATE TABLE IF NOT EXISTS admin_sessions (
        id TEXT PRIMARY KEY, digest BLOB NOT NULL UNIQUE, browser TEXT NOT NULL, method TEXT NOT NULL, identity TEXT,
        created REAL NOT NULL, used REAL NOT NULL) STRICT;
    CREATE TABLE IF NOT EXISTS admin_log (
        n INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, who TEXT NOT NULL, what TEXT NOT NULL,
        about TEXT NOT NULL) STRICT;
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

    # Codes. There is one at most, and a new one replaces it.

    def new_code(self, by: str) -> str:
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))
        self.db.execute("INSERT OR REPLACE INTO admin_code VALUES (1, ?, ?)", (digest(code), clock() + CODE_LIFE))
        self.note(by, "made a sign-in code")
        return "-".join(code[n:n + 4] for n in range(0, CODE_LENGTH, 4))

    def sign_in(self, code: str, browser: str) -> str | None:
        """A new session's secret for the right code, which is used up by that. None for a wrong one."""
        wanted = digest(tidy(code))
        if not self.db.execute("SELECT 1 FROM admin_code WHERE digest = ?", (wanted,)).fetchone():
            return None
        # Deleting it decides who was first.
        used = self.db.execute("DELETE FROM admin_code WHERE digest = ? AND expires > ?", (wanted, clock()))
        return self.new_session("code", browser) if used.rowcount else None

    # Sessions. Nothing is cached, so that one ended from the terminal is out with its next request.

    def new_session(self, method: str, browser: str, identity: str | None = None) -> str:
        """`method` and `identity` leave room for signing in through Keycloak: who it was, by issuer and subject."""
        secret, id, now = secrets.token_urlsafe(32), secrets.token_hex(4), clock()
        self.db.execute("INSERT INTO admin_sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (id, digest(secret), browser, method, identity, now, now))
        self.note(id, "signed in", browser)
        return secret

    def sessions(self) -> list[Session]:
        now = clock()
        self.db.execute("DELETE FROM admin_sessions WHERE used <= ? OR created <= ?", (now - IDLE, now - LIFE))
        return [Session(*row) for row in self.db.execute(
            "SELECT id, browser, method, created, used FROM admin_sessions ORDER BY created DESC, id")]

    def session(self, secret: str, use: bool = True) -> Session | None:
        now = clock()
        row = self.db.execute("SELECT id, browser, method, created, used FROM admin_sessions WHERE digest = ? AND "
                              "used > ? AND created > ?", (digest(secret), now - IDLE, now - LIFE)).fetchone()
        if row and use and now - row[4] >= TOUCH:
            self.db.execute("UPDATE admin_sessions SET used = ? WHERE id = ?", (now, row[0]))
        return row and Session(*row)

    def end(self, id: str, by: str) -> bool:
        ended = self.db.execute("DELETE FROM admin_sessions WHERE id = ?", (id,)).rowcount > 0
        if ended:
            self.note(by, "signed out" if by == id else "ended a session", "" if by == id else id)
        return ended

    def end_all(self, by: str) -> int:
        """All but the one that asks. Also the code: whoever could read it could come back."""
        self.db.execute("DELETE FROM admin_code")
        ended = self.db.execute("DELETE FROM admin_sessions WHERE id <> ?", (by,)).rowcount
        self.note(by, "ended all other sessions" if by != TERMINAL else "ended all sessions")
        return ended

    # The log. Never a secret, and never a setting's value.

    def note(self, by: str, what: str, about: str = ""):
        """`by` is a session's id, TERMINAL, or nothing for someone who isn't signed in."""
        self.db.execute("INSERT INTO admin_log (at, who, what, about) VALUES (?, ?, ?, ?)",
                        (clock(), by, what, about[:200]))
        self.db.execute("DELETE FROM admin_log WHERE n <= (SELECT max(n) FROM admin_log) - ?", (LOG_LINES,))

    def note_wrong_code(self):
        last, = self.db.execute("SELECT max(at) FROM admin_log WHERE who = ''").fetchone()
        if last is None or clock() - last >= WRONG_AGAIN:
            self.note("", "entered a wrong code; more within the hour aren't listed")

    def log(self, most: int = 100) -> list[dict]:
        rows = self.db.execute("SELECT at, who, what, about FROM admin_log ORDER BY n DESC LIMIT ?", (most,))
        return [dict(zip(("at", "who", "what", "about"), row, strict=True)) for row in rows]
