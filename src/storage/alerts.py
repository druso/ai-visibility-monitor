"""Providers whose calls don't work, for the Pipeline page and the tick summary: a rejected key (HTTP 401/403), a
used-up quota (connectors/retry.py, QuotaExceeded), or Azure out of reach (tasks/llm.py). One scheduler_state row (task
'key_rejected'), JSON in `version`: {provider: {"since", "last", "error", "reason"}}, reason "key rejected", "quota used
up" or NOT_REACHABLE. A provider that refuses the account is skipped for the rest of the tick and tried again by the
next one; the first call that works clears its entry."""
import json
from datetime import datetime, timezone

TASK = "key_rejected"
NOT_REACHABLE = "not reachable"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rejected_keys(con):
    """{provider: {"since", "last", "error", "reason"}} for the providers refusing the account or out of reach, and not
    yet working again."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = ?", (TASK,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def _save(con, keys):
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES (?, ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (TASK, _now(), json.dumps(keys)))
    con.commit()


def _record(con, provider, reason, error):
    """`since` stays while the reason does."""
    keys = rejected_keys(con)
    old = keys.get(provider, {})
    since = old["since"] if old.get("reason", "key rejected") == reason and "since" in old else _now()
    keys[provider] = {"since": since, "last": _now(), "error": str(error)[:300], "reason": reason}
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


def key_ok(con, provider):
    """A call to the provider worked: clear its entry, if any (then commits)."""
    keys = rejected_keys(con)
    if provider in keys:
        del keys[provider]
        _save(con, keys)
        print(f"[{provider}] Works again.")
