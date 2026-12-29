"""Signing in, by password or with Google: the steps that touch the database. The slow ones (hashing, asking Google)
come between them, with no connection open (web/signin.py puts them together).

A step that signs someone in first makes itself the only writer of `accounts`, as a change to people does, then reads
the account again: no session is made for one that was removed, or whose password was reset, in the meantime."""
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from accounts import people, sessions
from accounts.line import Line
from storage import db

MAX_FAILURES, WINDOW = 10, timedelta(minutes=15)   # wrong passwords for one person, then none is looked at
PENDING = timedelta(minutes=10)   # how long Google's page may take
MAX_PENDING = 10_000              # Google sign-ins under way at once: anyone can start one, and each is a row

# Where the service begins a Google sign-in, so that a flood of them takes one of the accounts' connections, not all.
beginning = Line(at_once=1, waiting=10)


class Refused(Exception):
    """No sign-in. The message is for the log: why, without an address and without anything typed."""


# ---- Password ------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Attempt:
    """A try at a password. It counts as a failure from the start, until it proves right: tries at the same moment
    can't pass the limit together."""
    account_id: int | None = None
    password_hash: str | None = None   # None: whatever the password, it is refused
    failure_id: int | None = None
    refused: str = ""                  # why, for the log


def attempt(con, username):
    """The Attempt at this username, as typed. One that is nobody's leaves no row: people type passwords there."""
    now = datetime.now(timezone.utc)
    db.lock_table(con, "accounts")
    account = con.execute("SELECT id, password_hash FROM accounts WHERE username = ?",
                          (username,)).fetchone() if people.USERNAME.fullmatch(username) else None
    if not account:
        return Attempt(refused="no such username")
    if not account["password_hash"]:
        return Attempt(refused=f"{username} has no password")
    con.execute("DELETE FROM signin_failures WHERE at <= ?", (_at(now - WINDOW),))
    failures = con.execute("SELECT COUNT(*) FROM signin_failures WHERE account_id = ?", (account["id"],)).fetchone()[0]
    if failures >= MAX_FAILURES:
        return Attempt(refused=f"too many tries for {username}")
    failure = con.execute("INSERT INTO signin_failures (account_id, at) VALUES (?,?) RETURNING id",
                          (account["id"], _at(now))).fetchone()[0]
    return Attempt(account["id"], account["password_hash"], failure, f"wrong password for {username}")


def with_password(con, tried, former=None):
    """Sign in whoever gave the right password: returns the cookie's value. `former`: the cookie the browser had, whose
    session ends."""
    db.lock_table(con, "accounts")
    account = con.execute("SELECT username, password_hash, password_temporary_until FROM accounts WHERE id = ?",
                          (tried.account_id,)).fetchone()
    if not account or account["password_hash"] != tried.password_hash:
        raise Refused("the account was changed meanwhile")
    until = account["password_temporary_until"]
    if until and until <= _at(datetime.now(timezone.utc)):
        raise Refused(f"the temporary password of {account['username']} has expired")
    value = _signed_in(con, tried.account_id, former, must_choose=bool(until))
    was_right(con, tried)
    return value


def was_right(con, tried):
    """Take back the failure that attempt() counted."""
    con.execute("DELETE FROM signin_failures WHERE id = ?", (tried.failure_id,))


# ---- Google --------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Pending:
    """A sign-in that Google has yet to answer. `state` comes back with the browser and is stored as its hash."""
    state: str
    verifier: str
    nonce: str
    next: str


def begin(con, next_path):
    """A new Pending, to go on to this path. Above MAX_PENDING the oldest go: a flood must not shut everyone out."""
    now = datetime.now(timezone.utc)
    db.lock_table(con, "pending_signins")
    con.execute("DELETE FROM pending_signins WHERE expires_at <= ?", (_at(now),))
    too_many = con.execute("SELECT COUNT(*) FROM pending_signins").fetchone()[0] - MAX_PENDING + 1
    if too_many > 0:
        con.execute("DELETE FROM pending_signins WHERE state_hash IN "
                    "(SELECT state_hash FROM pending_signins ORDER BY expires_at LIMIT ?)", (too_many,))
    new = Pending(secrets.token_urlsafe(32), secrets.token_urlsafe(48), secrets.token_urlsafe(32), next_path)
    con.execute("INSERT INTO pending_signins (state_hash, verifier, nonce, next, expires_at) VALUES (?,?,?,?,?)",
                (sessions.hash_of(new.state), new.verifier, new.nonce, new.next, _at(now + PENDING)))
    return new


def take(con, state):
    """The Pending with this state, which is then gone, so that it works once; or None."""
    row = con.execute("DELETE FROM pending_signins WHERE state_hash = ? RETURNING verifier, nonce, next, expires_at",
                      (sessions.hash_of(state),)).fetchone()
    if not row or row["expires_at"] <= _at(datetime.now(timezone.utc)):
        return None
    return Pending(state, row["verifier"], row["nonce"], row["next"])


def with_google(con, identity, former=None):
    """Sign in the person of this Google account (google.Identity): returns the cookie's value. The first time they are
    found by the email an admin gave, and the account is then theirs by Google's id, whatever its email becomes."""
    db.lock_table(con, "accounts")
    account = con.execute("SELECT id FROM accounts WHERE google_sub = ?", (identity.sub,)).fetchone()
    if not account:
        if not identity.email_verified:
            raise Refused("unknown Google account, whose email Google hasn't verified")
        account = con.execute("SELECT id, google_sub FROM accounts WHERE google_email = ?",
                              (identity.email,)).fetchone()
        if not account:
            raise Refused("unknown Google account")
        if account["google_sub"]:
            raise Refused("another Google account already signs in as the person with this email")
        con.execute("UPDATE accounts SET google_sub = ? WHERE id = ?", (identity.sub, account["id"]))
    return _signed_in(con, account["id"], former)


def _signed_in(con, account_id, former, must_choose=False):
    con.execute("UPDATE accounts SET last_signin_at = ? WHERE id = ?", (_at(datetime.now(timezone.utc)), account_id))
    if former:
        sessions.end(con, former)
    return sessions.start(con, account_id, must_choose)


def _at(moment):
    return moment.isoformat(timespec="seconds")
