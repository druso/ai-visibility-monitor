"""The people of an instance: add, change, reset a password, remove; and a person's own new password. The rules are
here, for the web pages and for `src/people.py` alike, and every change is a line in config_changes, without the email
address.

Every function that changes something first makes itself the only writer of `accounts`, then checks, then writes: two
admins at once can't both remove the other. The caller commits."""
import re
from datetime import datetime, timedelta, timezone

from accounts import grants, passwords, roles, sessions
from storage import config_tables, db

CLI = "cli"   # whoever runs src/people.py, in the change log
# Names that the change log and the call log give to something other than a person.
RESERVED = {CLI, "local", "tick"}
USERNAME = re.compile(r"[a-z][a-z0-9_.-]{1,31}")
EMAIL = re.compile(r"[^\s@<>\"',;:\\]+@[^\s@<>\"',;:\\]+\.[^\s@<>\"',;:\\]+")
MAX_EMAIL = 254
TEMPORARY = timedelta(days=7)   # how long a password that an admin gave works

COLUMNS = ("id, username, role, password_hash IS NOT NULL AS has_password, password_temporary_until, google_email, "
           "google_sub IS NOT NULL AS google_bound, last_signin_at")


class Refused(ValueError):
    """A change that a rule forbids: the message says why, for whoever asked."""


def everyone(con):
    """The accounts by username, as dicts, without their hashes."""
    return [dict(zip(r.keys(), r)) for r in con.execute(f"SELECT {COLUMNS} FROM accounts ORDER BY username")]


def find(con, username):
    """One account as everyone() gives it, or None."""
    if not USERNAME.fullmatch(username):
        return None
    row = con.execute(f"SELECT {COLUMNS} FROM accounts WHERE username = ?", (username,)).fetchone()
    return dict(zip(row.keys(), row)) if row else None


def add(con, by, username, role, password_hash=None, google_email=None, reserved=()):
    """A new person, with a temporary password (its hash), a Google email or both. `reserved`: more names that are
    taken, those of the MCP tokens."""
    username, google_email = username.strip().lower(), _email(google_email)
    if not USERNAME.fullmatch(username):
        raise Refused("A username is 2 to 32 characters: a letter, then lowercase letters, digits, and _ . -")
    if username in RESERVED or username in reserved:
        raise Refused(f"{username} is the name of something else in the logs: choose another username.")
    _known(role)
    if not (password_hash or google_email):
        raise Refused("Give a temporary password, a Google email, or both: without one there is no way to sign in.")
    _lock(con, by)
    if find(con, username):
        raise Refused(f"There is already a person named {username}.")
    _free(con, google_email)
    con.execute("INSERT INTO accounts (username, role, password_hash, password_temporary_until, google_email, "
                "created_at) VALUES (?,?,?,?,?,?)",
                (username, role, password_hash, _temporary_until() if password_hash else None, google_email,
                 config_tables.now()))
    _log(con, by, username, None, find(con, username))


def change(con, by, username, role, google_email):
    """Give a person this role and this Google email (empty: no Google). Another email lets go of the Google account
    that signed in with the former one."""
    google_email = _email(google_email)
    _known(role)
    _lock(con, by)
    old = _existing(con, username)
    if not roles.allows(role, roles.PEOPLE):
        _not_the_last(con, old)
    if not (old["has_password"] or google_email):
        raise Refused(f"{username} has no password: without a Google email there is no way to sign in.")
    email_changed = google_email != old["google_email"]
    if email_changed:
        _free(con, google_email)
    con.execute("UPDATE accounts SET role = ? WHERE id = ?", (role, old["id"]))
    if email_changed:
        con.execute("UPDATE accounts SET google_email = ?, google_sub = NULL WHERE id = ?", (google_email, old["id"]))
    if email_changed or role != old["role"]:
        _log(con, by, username, old, find(con, username), **({"google_email": "changed"} if email_changed else {}))


def reset(con, by, username, password_hash, keep=None):
    """Replace a person's password with a temporary one (its hash). Their sessions and the connections of their
    assistants end, and their failed tries are forgotten. `keep`: the id_hash of the session that asks. When it is
    their own it stays, but opens nothing else until they choose a password."""
    _lock(con, by)
    old = _existing(con, username)
    con.execute("UPDATE accounts SET password_hash = ?, password_temporary_until = ? WHERE id = ?",
                (password_hash, _temporary_until(), old["id"]))
    sessions.end_all(con, old["id"], keep)
    con.execute("UPDATE sessions SET must_choose = 1 WHERE account_id = ?", (old["id"],))
    con.execute("DELETE FROM signin_failures WHERE account_id = ?", (old["id"],))
    grants.end_all(con, old["id"])
    _log(con, by, username, old, find(con, username), password="reset")


def check_new_password(con, session, current, new):
    """Refused unless this may be the person's new password, given that `current` is the one they have."""
    if len(new) < passwords.MIN_LENGTH:
        raise Refused(f"A password has {passwords.MIN_LENGTH} characters or more.")
    if new.strip().lower() == session.username:
        raise Refused("Your password can't be your username.")
    person = find(con, session.username)
    if person and person["password_temporary_until"] and new == current:
        raise Refused("Choose a password other than the temporary one.")


def choose_password(con, session, former_hash, password_hash):
    """The password a person chose (its hash), once they have given the one they had, whose hash was `former_hash`.
    Their other sessions end."""
    db.lock_table(con, "accounts")
    account = con.execute("SELECT password_hash, password_temporary_until FROM accounts WHERE id = ?",
                          (session.account_id,)).fetchone()
    if not account or account["password_hash"] != former_hash:
        raise Refused("Your account was changed meanwhile. Sign in again.")
    until = account["password_temporary_until"]
    if until and until <= datetime.now(timezone.utc).isoformat(timespec="seconds"):
        raise Refused("Your temporary password has expired. Ask an admin for a new one.")
    con.execute("UPDATE accounts SET password_hash = ?, password_temporary_until = NULL WHERE id = ?",
                (password_hash, session.account_id))
    sessions.end_all(con, session.account_id, session.id_hash)
    con.execute("UPDATE sessions SET must_choose = 0 WHERE account_id = ?", (session.account_id,))
    person = find(con, session.username)
    _log(con, session.username, session.username, person, person, password="chosen")


def remove(con, by, username):
    """Delete a person's account, with its sessions and the connections of its assistants. Their name stays in the
    change log."""
    _lock(con, by)
    old = _existing(con, username)
    _not_the_last(con, old)
    con.execute("DELETE FROM accounts WHERE id = ?", (old["id"],))
    _log(con, by, username, old, None)


def ways(person):
    """How this person can sign in."""
    return [name for name, there in (("password", person["has_password"]), ("google", person["google_email"])) if there]


def _lock(con, by):
    """The only writer from here on; and whoever asks may still do so, now that no other change can come between."""
    db.lock_table(con, "accounts")
    if by != CLI:
        asking = find(con, by)
        if not (asking and roles.allows(asking["role"], roles.PEOPLE)):
            raise Refused("You may not manage people any more: someone changed your account.")


def _existing(con, username):
    person = find(con, username)
    if not person:
        raise Refused(f"There is no person named {username}.")
    return person


def _not_the_last(con, person):
    """Refuse to take the `people` permission from the only account that has it."""
    if roles.allows(person["role"], roles.PEOPLE) and not any(
            roles.allows(p["role"], roles.PEOPLE) for p in everyone(con) if p["id"] != person["id"]):
        raise Refused(f"{person['username']} is the last one who can manage people: give someone else that role first.")


def _known(role):
    if role not in roles.ROLES:
        raise Refused(f"Choose a role: {', '.join(roles.ROLES)}.")


def _email(value):
    value = (value or "").strip().lower()
    if value and (len(value) > MAX_EMAIL or not value.isprintable() or not EMAIL.fullmatch(value)):
        raise Refused("That is not an email address.")
    return value or None


def _free(con, google_email):
    if google_email and con.execute("SELECT 1 FROM accounts WHERE google_email = ?", (google_email,)).fetchone():
        raise Refused("Another person has that Google email.")


def _temporary_until():
    return (datetime.now(timezone.utc) + TEMPORARY).isoformat(timespec="seconds")


def _log(con, by, username, old, new, **more):
    def facts(person):
        return person and {"role": person["role"], "sign_in": ways(person)}
    config_tables.log(con, by, "accounts", username, facts(old), facts(new) and {**facts(new), **more})
