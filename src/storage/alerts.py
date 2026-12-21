"""Providers that refuse the account: a rejected key (HTTP 401/403) or a used-up quota (connectors/retry.py,
QuotaExceeded), for the Pipeline page and the tick summary. One scheduler_state row (task 'key_rejected'), JSON in
`version`: {provider: {"since", "last", "error", "reason"}}, reason "key rejected" or "quota used up". A refused
provider is skipped for the rest of the tick and tried again by the next one; the first call that works clears its
entry."""
import json
from datetime import datetime, timezone

TASK = "key_rejected"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def rejected_keys(con):
    """{provider: {"since", "last", "error", "reason"}} for the providers refusing the account and not yet working
    again."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = ?", (TASK,)).fetchone()
    return json.loads(row[0]) if row and row[0] else {}


def _save(con, keys):
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES (?, ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (TASK, _now(), json.dumps(keys)))
    con.commit()


def key_rejected(con, provider, error):
    """Record that the provider refused the account: `error` is a retry.KeyRejected (its `reason` says whether the key
    or the quota) or a message (a rejected key). Commits (with whatever the caller has pending), so the record
    survives the rollback that follows a jobqueue.Stop."""
    keys = rejected_keys(con)
    since = keys.get(provider, {}).get("since") or _now()
    reason = getattr(error, "reason", "key rejected")
    keys[provider] = {"since": since, "last": _now(), "error": str(error)[:300], "reason": reason}
    _save(con, keys)
    print(f"[{provider}] {reason.capitalize()}: {str(error)[:200]}. Skipped until it works again (check it on the "
          f"Pipeline page).")


def key_ok(con, provider):
    """A call with the provider's key worked: clear its rejection, if any (then commits)."""
    keys = rejected_keys(con)
    if provider in keys:
        del keys[provider]
        _save(con, keys)
        print(f"[{provider}] Key works again.")
