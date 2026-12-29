"""A signed-in browser: a random value in its cookie, of which the table `sessions` has only the hash. Who it belongs
to and their role are read with it each time, so a changed role or a removal counts at the next request."""
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

LIFETIME = timedelta(days=30)


@dataclass(frozen=True)
class Session:
    """A live session and its account as it is now."""
    id_hash: str
    csrf: str
    account_id: int
    username: str
    role: str


def start(con, account_id):
    """Sign this account in: returns the cookie's value, which can't be read back. The caller commits."""
    value, now = secrets.token_urlsafe(32), datetime.now(timezone.utc)
    con.execute("INSERT INTO sessions (id_hash, account_id, csrf, created_at, seen_at, expires_at) "
                "VALUES (?,?,?,?,?,?)",
                (_hash(value), account_id, secrets.token_urlsafe(32), _at(now), _at(now), _at(now + LIFETIME)))
    return value


def find(con, value):
    """The Session of a cookie's value, or None: unknown, over, or its account is gone."""
    row = con.execute("SELECT s.id_hash, s.csrf, a.id, a.username, a.role FROM sessions s "
                      "JOIN accounts a ON a.id = s.account_id WHERE s.id_hash = ? AND s.expires_at > ?",
                      (_hash(value), _at(datetime.now(timezone.utc)))).fetchone()
    return Session(*row) if row else None


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _at(moment):
    return moment.isoformat(timespec="seconds")
