"""A signed-in browser: a random value in its cookie, of which the table `sessions` has only the hash. Who it belongs
to and their role are read with it each time, so a changed role or a removal counts at the next request."""
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

LIFETIME = timedelta(days=30)       # in all
IDLE = timedelta(days=14)           # without use
SEEN_EVERY = timedelta(hours=1)     # how often a use is written down


@dataclass(frozen=True)
class Session:
    """A live session and its account as it is now."""
    id_hash: str
    csrf: str
    account_id: int
    username: str
    role: str
    must_choose: bool   # signed in with a temporary password: nothing else opens until they choose their own


def start(con, account_id, must_choose=False):
    """Sign this account in: returns the cookie's value, which can't be read back. The caller commits."""
    value, now = secrets.token_urlsafe(32), datetime.now(timezone.utc)
    con.execute("DELETE FROM sessions WHERE expires_at <= ? OR seen_at <= ?", (_at(now), _at(now - IDLE)))
    con.execute("INSERT INTO sessions (id_hash, account_id, csrf, must_choose, created_at, seen_at, expires_at) "
                "VALUES (?,?,?,?,?,?,?)", (hash_of(value), account_id, secrets.token_urlsafe(32), int(must_choose),
                                           _at(now), _at(now), _at(now + LIFETIME)))
    return value


def find(con, value):
    """The Session of a cookie's value, or None: unknown, over, unused for too long, or its account is gone. Its use is
    written down, at most once in SEEN_EVERY; the caller commits."""
    now = datetime.now(timezone.utc)
    row = con.execute("SELECT s.id_hash, s.csrf, a.id, a.username, a.role, s.must_choose, s.seen_at FROM sessions s "
                      "JOIN accounts a ON a.id = s.account_id WHERE s.id_hash = ? AND s.expires_at > ? "
                      "AND s.seen_at > ?", (hash_of(value), _at(now), _at(now - IDLE))).fetchone()
    if not row:
        return None
    if row["seen_at"] <= _at(now - SEEN_EVERY):
        con.execute("UPDATE sessions SET seen_at = ? WHERE id_hash = ?", (_at(now), row["id_hash"]))
    return Session(*row[:5], must_choose=bool(row["must_choose"]))


def end(con, value):
    """End the session of a cookie's value, if there is one."""
    con.execute("DELETE FROM sessions WHERE id_hash = ?", (hash_of(value),))


def end_all(con, account_id, but=None):
    """End a person's sessions, but for the one with this id_hash."""
    con.execute("DELETE FROM sessions WHERE account_id = ? AND id_hash <> ?", (account_id, but or ""))


def hash_of(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _at(moment):
    return moment.isoformat(timespec="seconds")
