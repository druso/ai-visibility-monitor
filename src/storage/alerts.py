"""Providers whose calls don't work, for the Pipeline page and the tick summary: a rejected key (HTTP 401/403), a
used-up quota (connectors/retry.py, QuotaExceeded), or Azure out of reach or without room (tasks/llm.py). One
scheduler_state row (task 'key_rejected'), JSON in `version`: {provider: {"first", "since", "last", "error", "reason"}},
reason "key rejected", "quota used up", NOT_REACHABLE or NO_ROOM: `since` is of this reason, `first` of the first
refusal since a call last worked, whatever the reasons. A provider that refuses the account is skipped for the rest of
the tick and tried again by the next one; the first call that works clears its entry.

A second row (task 'links_refused') has the time since when no route could be used for Google's redirects
(collection/redirects.py)."""
import json
from datetime import datetime, timedelta, timezone

TASK = "key_rejected"
NOT_REACHABLE = "not reachable"
NO_ROOM = "no room"
LINKS = "links_refused"
# Refused for this long, the work as old as that is given up: Azure's (tasks/llm.py), the pages that need Oxylabs
# (tasks/fetch_page.py), and the redirects looked up for a request (collection/redirects.py).
GIVE_UP_AFTER = timedelta(days=7)


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rejected_keys(con):
    """{provider: {"first", "since", "last", "error", "reason"}} for the providers refusing the account or out of reach,
    and not yet working again."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = ?", (TASK,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def _save(con, keys):
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES (?, ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (TASK, _now(), json.dumps(keys)))
    con.commit()


def _record(con, provider, reason, error):
    keys = rejected_keys(con)
    old = keys.get(provider, {})
    since = old["since"] if old.get("reason", "key rejected") == reason and "since" in old else _now()
    keys[provider] = {"first": old.get("first", since), "since": since, "last": _now(), "error": str(error)[:300],
                      "reason": reason}
    _save(con, keys)


def key_rejected(con, provider, error):
    """Record that the provider refused the account: `error` is a retry.KeyRejected (its `reason` says whether the key
    or the quota) or a message (a rejected key). Commits (with whatever the caller has pending), so the record
    survives the rollback that follows a jobqueue.Stop."""
    reason = getattr(error, "reason", "key rejected")
    _record(con, provider, reason, error)
    print(f"[{provider}] {reason.capitalize()}: {str(error)[:200]}. Skipped until it works again (check it on the "
          f"Pipeline page).")


def not_reachable(con, provider, error):
    """Record that the provider couldn't be reached (a lost connection, a timeout, HTTP 5xx). Commits."""
    _record(con, provider, NOT_REACHABLE, error)
    print(f"[{provider}] Not reachable: {str(error)[:200]}. Its work waits and is tried again.")


def no_room(con, provider, error):
    """Record that the provider refused a single request for its quota while nothing of ours was open there. Commits."""
    _record(con, provider, NO_ROOM, error)
    print(f"[{provider}] No room: {str(error)[:200]}. Its work waits and is tried again.")


def refused_for(con, provider):
    """How long the provider has refused us, whatever the reasons (a timedelta); None when its last call worked."""
    entry = rejected_keys(con).get(provider)
    return datetime.now(timezone.utc) - datetime.fromisoformat(entry["first"]) if entry else None


def start_again(con, provider=None):
    """The refusals of the provider (of every one without it) count from now: nobody was asking, since the pipeline was
    paused, or the work was held on our side."""
    keys = rejected_keys(con)
    for p in keys if provider is None else keys.keys() & {provider}:
        keys[p]["first"] = _now()
    if keys:
        _save(con, keys)
    if provider is None:
        links_ok(con)


def links_refused(con):
    """No route could be used for Google's redirects: since how long, from the first time on (a timedelta). The caller
    commits."""
    con.execute("INSERT INTO scheduler_state (task, last_started) VALUES (?, ?) ON CONFLICT (task) DO NOTHING",
                (LINKS, _now()))
    since = con.execute("SELECT last_started FROM scheduler_state WHERE task = ?", (LINKS,)).fetchone()[0]
    return datetime.now(timezone.utc) - datetime.fromisoformat(since)


def links_ok(con):
    """A redirect was looked up, or none is left, or nobody was asking (start_again()). The caller commits."""
    con.execute("DELETE FROM scheduler_state WHERE task = ?", (LINKS,))


def key_ok(con, provider):
    """A call to the provider worked: clear its entry, if any (then commits)."""
    keys = rejected_keys(con)
    if provider in keys:
        del keys[provider]
        _save(con, keys)
        print(f"[{provider}] Works again.")
