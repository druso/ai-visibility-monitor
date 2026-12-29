"""The assistants that people connect: each registers itself, asks, is allowed by a person (web/connect.py) and then
holds tokens for them. What the assistant itself sees of it is in mcpserver/oauth.py.

Every token is a random string of which the database has only the hash, looked up each time with its connection and its
account: ended, removed or with another role, that counts at the next call.

Functions that write take their locks in one order: accounts, oauth_clients, oauth_requests, oauth_grants, oauth_tokens.
The caller commits."""
import json
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from accounts import roles
from accounts.sessions import hash_of
from storage import db

REQUEST = timedelta(minutes=10)      # for a person to answer
CODE = timedelta(minutes=5)          # to swap the one-time code for tokens
ACCESS = timedelta(hours=1)
REFRESH = timedelta(days=30)         # since it was given, and each use gives a new one
GRACE = timedelta(seconds=60)        # a replaced refresh token still works: the reply that replaced it may be lost
UNUSED = timedelta(days=30)          # a registration without a connection
SEEN_EVERY = timedelta(hours=1)      # how often the use of a connection is written down
# Kept at once, as anyone can make them: registrations without a connection, and requests nobody has answered.
MAX_UNUSED, MAX_REQUESTS = 10_000, 10_000
MAX_NAME = 60                        # characters of an assistant's name that are shown
NAMELESS = "an assistant without a readable name"


@dataclass(frozen=True)
class Pair:
    """What an assistant gets for a code or a refresh token."""
    access: str
    refresh: str

    def __repr__(self):
        return "Pair(…)"


@dataclass(frozen=True)
class Holder:
    """Whose access token it is, as the account is now."""
    username: str
    role: str
    client_id: str
    assistant: str    # its name, as shown() gives it
    resource: str
    expires_at: datetime


def shown(name):
    """The name an assistant gave itself, fit to be shown and logged: plain letters only, so that nothing invisible,
    reversed or drawn like another letter is in it."""
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    return " ".join("".join(c if c.isprintable() else " " for c in plain).split())[:MAX_NAME].strip() or NAMELESS


# ---- Registrations -------------------------------------------------------------------------------------------------

def register(con, client_id, registration):
    """Keep an assistant's registration (JSON). Those without a connection go after UNUSED, the oldest sooner when
    there are too many."""
    now = _now()
    db.lock_table(con, "oauth_clients")
    idle = "NOT EXISTS (SELECT 1 FROM oauth_grants g WHERE g.client_id = oauth_clients.id)"
    con.execute(f"DELETE FROM oauth_clients WHERE last_used_at <= ? AND {idle}", (_at(now - UNUSED),))
    too_many = con.execute(f"SELECT COUNT(*) FROM oauth_clients WHERE {idle}").fetchone()[0] - MAX_UNUSED + 1
    if too_many > 0:
        con.execute(f"DELETE FROM oauth_clients WHERE id IN (SELECT id FROM oauth_clients WHERE {idle} "
                    "ORDER BY last_used_at LIMIT ?)", (too_many,))
    con.execute("INSERT INTO oauth_clients (id, registration, created_at, last_used_at) VALUES (?,?,?,?)",
                (client_id, registration, _at(now), _at(now)))


def registration(con, client_id):
    """The JSON that register() kept, or None."""
    row = con.execute("SELECT registration FROM oauth_clients WHERE id = ?", (client_id,)).fetchone()
    return row and row[0]


# ---- Asking a person -----------------------------------------------------------------------------------------------

def ask(con, client_id, parameters):
    """Keep an assistant's request until a person answers it: returns its id, which can't be read back, or None when
    the assistant is gone. `parameters`: a dict with `redirect_uri` and `state`, and what the code will be checked
    against."""
    now, value = _now(), secrets.token_urlsafe(32)
    if not con.execute("UPDATE oauth_clients SET last_used_at = ? WHERE id = ? RETURNING id",
                       (_at(now), client_id)).fetchone():
        return None
    db.lock_table(con, "oauth_requests")
    con.execute("DELETE FROM oauth_requests WHERE expires_at <= ?", (_at(now),))
    too_many = con.execute("SELECT COUNT(*) FROM oauth_requests").fetchone()[0] - MAX_REQUESTS + 1
    if too_many > 0:
        con.execute("DELETE FROM oauth_requests WHERE id_hash IN "
                    "(SELECT id_hash FROM oauth_requests ORDER BY expires_at LIMIT ?)", (too_many,))
    con.execute("INSERT INTO oauth_requests (id_hash, client_id, parameters, expires_at) VALUES (?,?,?,?)",
                (hash_of(value), client_id, json.dumps(parameters), _at(now + REQUEST)))
    return value


def asked(con, value):
    """(the assistant's name, the address its answer goes to) of a request that waits for its answer, or None."""
    row = con.execute("SELECT r.parameters, c.registration FROM oauth_requests r JOIN oauth_clients c "
                      "ON c.id = r.client_id WHERE r.id_hash = ? AND r.expires_at > ?",
                      (hash_of(value), _at(_now()))).fetchone()
    return row and (_name(row["registration"]), json.loads(row["parameters"])["redirect_uri"])


def allow(con, session, value):
    """The person of this session allows the request: makes the connection and returns the address to go on to, with
    its one-time code; or None when the request is gone, answered or too old, or the person may not any more."""
    now = _now()
    db.lock_table(con, "accounts")   # no connection for someone removed, reset or changed in the meantime
    person = con.execute("SELECT a.role FROM sessions s JOIN accounts a ON a.id = s.account_id "
                         "WHERE s.id_hash = ? AND s.account_id = ? AND s.must_choose = 0",
                         (session.id_hash, session.account_id)).fetchone()
    if not person or not roles.allows(person["role"], roles.READ):
        return None
    con.execute("UPDATE oauth_clients SET last_used_at = ? WHERE id = "
                "(SELECT client_id FROM oauth_requests WHERE id_hash = ?)", (_at(now), hash_of(value)))
    request = _answered(con, value)
    if not request:
        return None
    client_id, parameters = request
    con.execute("DELETE FROM oauth_grants WHERE last_used_at <= ? AND NOT EXISTS (SELECT 1 FROM oauth_tokens t "
                "WHERE t.grant_id = oauth_grants.id AND t.expires_at > ?)", (_at(now - CODE), _at(now)))
    grant_id = con.execute("INSERT INTO oauth_grants (account_id, client_id, resource, created_at, last_used_at) "
                           "VALUES (?,?,?,?,?) RETURNING id", (session.account_id, client_id, parameters["resource"],
                                                               _at(now), _at(now))).fetchone()[0]
    return _address(parameters, code=_new(con, "code", grant_id, now + CODE, json.dumps(parameters)))


def refuse(con, value):
    """The address to go on to with a no, or None when the request is gone."""
    request = _answered(con, value)
    return request and _address(request[1], error="access_denied", error_description="The person refused.")


def _answered(con, value):
    """(client id, parameters) of a request, which is then gone, so that it is answered once; or None."""
    row = con.execute("DELETE FROM oauth_requests WHERE id_hash = ? RETURNING client_id, parameters, expires_at",
                      (hash_of(value),)).fetchone()
    return (row["client_id"], json.loads(row["parameters"])) if row and row["expires_at"] > _at(_now()) else None


def _address(parameters, **answer):
    """Where the browser goes on to. The addresses that may be registered have no query of their own."""
    if parameters["state"] is not None:
        answer["state"] = parameters["state"]
    return f"{parameters['redirect_uri']}?{urlencode(answer)}"


# ---- Tokens --------------------------------------------------------------------------------------------------------

def token(con, kind, client_id, value):
    """(expiry, resource, the code's parameters) of a code or refresh token of this assistant, used or not; or None."""
    row = con.execute("SELECT t.expires_at, t.parameters, g.resource FROM oauth_tokens t JOIN oauth_grants g "
                      "ON g.id = t.grant_id WHERE t.token_hash = ? AND t.kind = ? AND g.client_id = ? "
                      "AND t.expires_at > ?", (hash_of(value), kind, client_id, _at(_now()))).fetchone()
    return row and (datetime.fromisoformat(row["expires_at"]), row["resource"],
                    row["parameters"] and json.loads(row["parameters"]))


def swap(con, kind, client_id, value):
    """A new Pair for a code or a refresh token, or None. One used before ends its whole connection, as it may be in
    two hands: a code at once, a refresh token after GRACE."""
    now, value_hash = _now(), hash_of(value)
    con.execute("UPDATE oauth_clients SET last_used_at = ? WHERE id = ?", (_at(now), client_id))
    # The connection's row first: whatever else would use or end it waits here.
    grant = con.execute("UPDATE oauth_grants SET last_used_at = ? WHERE client_id = ? AND id = (SELECT grant_id FROM "
                        "oauth_tokens WHERE token_hash = ? AND kind = ?) RETURNING id",
                        (_at(now), client_id, value_hash, kind)).fetchone()
    if not grant:
        return None
    if not con.execute("UPDATE oauth_tokens SET used_at = ? WHERE token_hash = ? AND used_at IS NULL "
                       "AND expires_at > ? RETURNING kind", (_at(now), value_hash, _at(now))).fetchone():
        used = con.execute("SELECT used_at FROM oauth_tokens WHERE token_hash = ? AND expires_at > ?",
                           (value_hash, _at(now))).fetchone()
        if not used:
            return None
        if kind == "code" or used["used_at"] < _at(now - GRACE):
            con.execute("DELETE FROM oauth_grants WHERE id = ?", (grant["id"],))
            return None
    con.execute("DELETE FROM oauth_tokens WHERE grant_id = ? AND expires_at <= ?", (grant["id"], _at(now)))
    return Pair(_new(con, "access", grant["id"], now + ACCESS), _new(con, "refresh", grant["id"], now + REFRESH))


def holder(con, value):
    """The Holder of an access token, or None. The use of its connection is written down, at most once in SEEN_EVERY."""
    now = _now()
    row = con.execute("SELECT t.expires_at, g.id, g.last_used_at, g.client_id, g.resource, c.registration, a.username, "
                      "a.role FROM oauth_tokens t JOIN oauth_grants g ON g.id = t.grant_id "
                      "JOIN oauth_clients c ON c.id = g.client_id JOIN accounts a ON a.id = g.account_id "
                      "WHERE t.token_hash = ? AND t.kind = 'access' AND t.expires_at > ?",
                      (hash_of(value), _at(now))).fetchone()
    if not row:
        return None
    if row["last_used_at"] <= _at(now - SEEN_EVERY):
        con.execute("UPDATE oauth_grants SET last_used_at = ? WHERE id = ?", (_at(now), row["id"]))
    return Holder(row["username"], row["role"], row["client_id"], _name(row["registration"]), row["resource"],
                  datetime.fromisoformat(row["expires_at"]))


def _new(con, kind, grant_id, expires_at, parameters=None):
    value = secrets.token_urlsafe(32)
    con.execute("INSERT INTO oauth_tokens (token_hash, kind, grant_id, parameters, expires_at) VALUES (?,?,?,?,?)",
                (hash_of(value), kind, grant_id, parameters, _at(expires_at)))
    return value


# ---- Connections ---------------------------------------------------------------------------------------------------

LIVE = "EXISTS (SELECT 1 FROM oauth_tokens t WHERE t.grant_id = g.id AND t.expires_at > ?)"


def of(con, account_id):
    """A person's connections, the last made first: dicts with `id`, `assistant`, `created_at`, `last_used_at`."""
    rows = con.execute("SELECT g.id, c.registration, g.created_at, g.last_used_at FROM oauth_grants g JOIN "
                       f"oauth_clients c ON c.id = g.client_id WHERE g.account_id = ? AND {LIVE} ORDER BY g.id DESC",
                       (account_id, _at(_now())))
    return [{"id": r["id"], "assistant": _name(r["registration"]), "created_at": r["created_at"],
             "last_used_at": r["last_used_at"]} for r in rows]


def counts(con):
    """{account id: how many connections}, for who has any."""
    return {r[0]: r[1] for r in con.execute(f"SELECT g.account_id, COUNT(*) FROM oauth_grants g WHERE {LIVE} "
                                            "GROUP BY g.account_id", (_at(_now()),))}


def end(con, account_id, grant_id):
    """End one connection of this person, if it is theirs."""
    con.execute("DELETE FROM oauth_grants WHERE id = ? AND account_id = ?", (grant_id, account_id))


def end_all(con, account_id):
    con.execute("DELETE FROM oauth_grants WHERE account_id = ?", (account_id,))


def end_of(con, client_id, value):
    """End the connection of this token of the assistant's, access or refresh."""
    con.execute("DELETE FROM oauth_grants WHERE client_id = ? AND id = (SELECT grant_id FROM oauth_tokens "
                "WHERE token_hash = ?)", (client_id, hash_of(value)))


def _name(registration):
    return shown(json.loads(registration).get("client_name"))


def _now():
    return datetime.now(timezone.utc)


def _at(moment):
    return moment.isoformat(timespec="seconds")
