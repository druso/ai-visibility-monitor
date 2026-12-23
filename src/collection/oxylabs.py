"""Collection through Oxylabs: one async job per answer (connectors/oxylabs.py)."""
from concurrent.futures import ThreadPoolExecutor

import config
import extraction
from connectors import oxylabs, retry


def submit(rows):
    """Start one job per row ({id, engine, text, location}). Returns [(response id, request id, error)], the error
    being the exception. The first row goes alone: if the key is rejected or the quota used up, the others aren't sent
    (they get the same KeyRejected or QuotaExceeded)."""
    def one(row):
        try:
            return row["id"], oxylabs.submit(row["engine"], row["text"], row["location"]), None
        except Exception as e:
            return row["id"], None, e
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
    why = extraction.incomplete("oxylabs", row["engine"], data)
    if why == extraction.TRUNCATED and (row["attempts"] or 0) >= config.MAX_ATTEMPTS:
        why = None
    return [(row["id"], data, why)]
