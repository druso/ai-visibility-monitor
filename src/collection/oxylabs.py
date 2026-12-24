"""Collection through Oxylabs: one async job per answer (connectors/oxylabs.py)."""
import threading
from concurrent.futures import ThreadPoolExecutor

import config
from connectors import oxylabs, retry
from extraction.parsers import oxylabs as parser

GIVE_UP_AFTER = 8   # submits refused in a row, each after its own retries: the rest wait for the next tick


def submit(rows):
    """Start one job per row ({id, engine, text, location}). Returns [(response id, request id, error)], the error
    being the exception. The first row goes alone: if the key is rejected or the quota used up, the others aren't sent
    (they get the same KeyRejected or QuotaExceeded). Nor are the rest once GIVE_UP_AFTER in a row found the provider
    unreachable or failing (retry.transient()): they get the last one's error."""
    lock = threading.Lock()     # the two below are shared by the pool's threads
    refused, last = 0, None     # transient errors since the last accepted submit, and the latest of them

    def one(row):
        nonlocal refused, last
        with lock:
            if refused >= GIVE_UP_AFTER:
                return row["id"], None, last
        try:
            request_id = oxylabs.submit(row["engine"], row["text"], row["location"])
        except Exception as e:
            if retry.transient(e):
                with lock:
                    refused, last = refused + 1, e
            return row["id"], None, e
        with lock:
            refused = 0
        return row["id"], request_id, None
    if not rows:
        return []
    first = one(rows[0])
    if isinstance(first[2], retry.KeyRejected):
        return [first] + [(row["id"], None, first[2]) for row in rows[1:]]
    with ThreadPoolExecutor(8) as pool:
        return [first] + list(pool.map(one, rows[1:]))


def fetch(request_id, rows):
    """None while the job runs, else [(response id, raw reply, error)] for its one row. Raises on failure. A reply to
    collect again (an AI Overview Google hadn't loaded, or showed only part of) comes back with an error (delivered, so
    paid), so --retry-failed requeues it; a truncated one is stored as it is on its last attempt."""
    data = oxylabs.fetch(request_id)
    if data is None:
        return None
    row = rows[0]
    why = parser.incomplete(row["engine"], data)
    if why == parser.TRUNCATED and (row["attempts"] or 0) >= config.MAX_ATTEMPTS:
        why = None
    return [(row["id"], data, why)]
