"""Collections and their replies: open a provider's collection with one reply per prompt x engine x location x sample,
send them through the provider's adapter, poll until they are answered, store each raw reply, have it read
(collection/reading.py), and end the collection.

A reply that fails goes straight back to `queued` while it has attempts left (config.MAX_ATTEMPTS), then is `failed`. A
collection is worked until the provider's next one opens: what it hasn't sent by then is `failed`, and only what is under
way is still received. A provider without a key is skipped. Each finished attempt adds its price to the reply's cost
(storage/spend.py). The states: docs/database.md, "Reply"."""
import gzip
import json
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import config
import connectors
from analysis import light
from collection import brightdata, oxylabs, reading, redirects
from connectors import retry
from storage import alerts, spend

POLL_EVERY_S = 15
POLL_TIMEOUT_S = 4 * 3600   # Bright Data's Google dataset can take ~3 h for 50 prompts

# The adapters, by the name stored in collections.provider: submit(rows) -> [(reply id, request id, error)];
# fetch(request id, rows) -> None (still running) | [(reply id, raw reply, error)]; a reply with an error was
# delivered (and paid) and should be collected again, no reply means nothing was delivered.
PROVIDERS = {"oxylabs": oxylabs, "brightdata": brightdata}

# The provider's latest collection: the only one that still sends.
LATEST = "(SELECT MAX(id) FROM collections GROUP BY provider)"
NOT_SENT = "not sent before the next collection"
OPEN = "('queued', 'pending', 'received')"   # the states of a reply that keeps its collection under way


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def provider_engines(provider):
    """The engines in config.ENGINES that this provider has set up."""
    return [e for e in config.ENGINES if e in connectors.PROVIDERS[provider].ENGINES]


def authorize(provider):
    """Set the provider's key on its session. False if it has no key."""
    return connectors.PROVIDERS[provider].authorize()


def _marks(values):
    return ",".join("?" * len(values)) or "NULL"


# ---- Opening and ending ---------------------------------------------------------------------------------------------

def plan(con, provider, prompt_numbers=None):
    """The replies to collect, as (prompt id, engine, location, sample)."""
    prompts = [p["id"] for p in con.execute("SELECT id, number FROM prompts WHERE active = 1 ORDER BY id")
               if not prompt_numbers or p["number"] in prompt_numbers]
    return [(p, engine, loc, s) for p in prompts for engine in provider_engines(provider) for loc in config.LOCATIONS
            for s in range(1, config.SAMPLES_PER_PROMPT + 1)]


def open_collections(con, providers, kind, due_at, prompt_numbers=None, dry_run=False):
    """Open a collection of this kind ('scheduled' or 'manual') for each of the providers with a key, standing for
    `due_at`, and close their older ones (close_older()). A provider that already has it is left alone. Sends nothing,
    and the caller commits. Returns {collection id: provider}."""
    opened = {}
    for provider in providers:
        if not authorize(provider):
            key = connectors.PROVIDERS[provider].KEY
            origin = config.source(key)[1]
            print(f"[{provider}] Key switched {origin}. Skipping." if origin else
                  f"[{provider}] No key: set {key} in .env or the environment. Skipping.")
            continue
        if con.execute("SELECT 1 FROM collections WHERE provider = ? AND kind = ? AND due_at = ?",
                       (provider, kind, due_at)).fetchone():
            continue
        jobs = plan(con, provider, prompt_numbers)
        cost = spend.fmt(provider, sum(config.PROVIDER_PRICES[provider][engine] for _, engine, _, _ in jobs))
        print(f"[{provider}] {len(jobs)} questions ({len({j[0] for j in jobs})} prompts x "
              f"{len(provider_engines(provider))} engines x {len(config.LOCATIONS)} locations x "
              f"{config.SAMPLES_PER_PROMPT} samples), est. {cost}.")
        if not jobs:
            continue
        unsent = con.execute("SELECT COUNT(*) FROM replies r JOIN collections c ON c.id = r.collection_id "
                             "WHERE c.provider = ? AND r.status = 'queued'", (provider,)).fetchone()[0]
        if unsent:
            print(f"[{provider}] This ends an earlier collection's {unsent} questions not sent yet"
                  + (" (they would be marked failed)." if dry_run else ": marked failed."))
        if dry_run:
            continue
        collection_id = con.execute(
            "INSERT INTO collections (provider, due_at, kind, started_at) VALUES (?,?,?,?) RETURNING id",
            (provider, due_at, kind, now())).fetchone()[0]
        con.executemany("INSERT INTO replies (collection_id, prompt_id, engine, location, sample_no) VALUES (?,?,?,?,?)",
                        [(collection_id, *j) for j in jobs])
        close_older(con, provider, collection_id)
        opened[collection_id] = provider
    return opened


def close_older(con, provider, collection_id):
    """What the provider's collections before this one still wait for is given up: questions not sent, redirects not
    looked up, whose replies are read without them, and replies that an error kept from being read, after a last try. A
    question already sent is still received. The caller commits."""
    older = [r[0] for r in con.execute("SELECT DISTINCT c.id FROM collections c JOIN replies r ON "
                                       f"r.collection_id = c.id WHERE c.provider = ? AND c.id < ? AND r.status IN {OPEN}",
                                       (provider, collection_id))]
    if not older:
        return
    fail_unsent(con)
    for _ in range(2):   # a reply never read before can turn out to have redirects
        redirects.give_up(con, "not looked up before the next collection", older, last=True)
        reading.read_last(con, older)
    end(con)


def fail_unsent(con):
    """A question still queued in a collection that isn't its provider's latest is never sent: `failed`. Returns how
    many. The caller commits."""
    return con.execute(f"UPDATE replies SET status = 'failed', error = CASE WHEN error IS NULL THEN '{NOT_SENT}' "
                       f"ELSE '{NOT_SENT}; last attempt: ' || error END "
                       f"WHERE status = 'queued' AND collection_id NOT IN {LATEST}").rowcount


def end(con):
    """End every collection that has no reply left to send, to receive or to read. Run after each step that can finish
    one; a reply tried again by hand later doesn't open it again. The caller commits."""
    ended = con.execute("UPDATE collections SET ended_at = ? WHERE ended_at IS NULL AND NOT EXISTS (SELECT 1 FROM "
                        f"replies r WHERE r.collection_id = collections.id AND r.status IN {OPEN}) "
                        "RETURNING id, provider", (now(),)).fetchall()
    for c in ended:
        counts = con.execute("SELECT status, COUNT(*), COALESCE(SUM(cost), 0) FROM replies WHERE collection_id = ? "
                             "GROUP BY status ORDER BY status", (c["id"],)).fetchall()
        print(f"[{c['provider']}] Collection {c['id']} has ended: " + ", ".join(f"{s} {n}" for s, n, _ in counts)
              + f"; its replies cost about {spend.fmt(c['provider'], sum(x[2] for x in counts))}.")
    return [c["id"] for c in ended]


# ---- Sending --------------------------------------------------------------------------------------------------------

def _attempt_failed(con, row, err, paid=False):
    """One attempt of a reply ({id, engine, provider, attempts, latest}; attempts: this one included) gave nothing to
    keep: it is sent again, or `failed` when no attempt is left or its collection is no longer the latest."""
    again = row["latest"] and row["attempts"] < config.MAX_ATTEMPTS
    if not row["latest"]:
        err = f"{err}; not sent again: the next collection has started"
    con.execute("UPDATE replies SET status = ?, error = ? WHERE id = ?", ("queued" if again else "failed", err, row["id"]))
    spend.charge(con, row["id"], row["provider"], row["engine"], paid)


def submit_queued(con, provider):
    """Send the provider's queued replies: those of its latest collection. A rejected key, a used-up quota or an
    unreachable provider (network error, HTTP 429/5xx) leaves them queued without using an attempt; a question the
    provider refuses uses one. Returns how many used one: sent or refused."""
    rows = con.execute("SELECT r.id, r.engine, r.location, r.attempts + 1 AS attempts, p.text, c.provider, "
                       "1 AS latest FROM replies r JOIN collections c ON c.id = r.collection_id "
                       "JOIN prompts p ON p.id = r.prompt_id WHERE c.provider = ? AND r.status = 'queued' "
                       f"AND c.id IN {LATEST} ORDER BY r.id", (provider,)).fetchall()
    con.commit()   # no transaction while the provider is called (docs/development.md, "Database code")
    if not rows:
        return 0
    results = PROVIDERS[provider].submit(rows)
    by_id = {r["id"]: r for r in rows}
    n, rejected = Counter(), None
    for reply_id, request_id, err in results:
        if request_id:
            con.execute("UPDATE replies SET request_id = ?, status = 'pending', submitted_at = ?, error = NULL, "
                        "attempts = attempts + 1 WHERE id = ?", (request_id, now(), reply_id))
            n["sent"] += 1
        elif isinstance(err, retry.KeyRejected):
            rejected = err
            n["left"] += 1
        elif retry.transient(err):
            con.execute("UPDATE replies SET error = ? WHERE id = ?", (f"submit: {describe(err)}", reply_id))
            n["left"] += 1
        else:
            con.execute("UPDATE replies SET attempts = attempts + 1 WHERE id = ?", (reply_id,))
            _attempt_failed(con, by_id[reply_id], describe(err))
            n["refused"] += 1
    end(con)
    con.commit()
    print(f"[{provider}] Sent {n['sent']} of {len(rows)} questions"
          + (f", {n['refused']} refused" if n["refused"] else "")
          + (f", {n['left']} left for a later tick (" + (rejected.reason if rejected else "provider unreachable") + ")"
             if n["left"] else "") + ".")
    if rejected:
        alerts.key_rejected(con, provider, rejected)
    elif n["sent"]:
        alerts.key_ok(con, provider)
    return n["sent"] + n["refused"]


def describe(e):
    return f"{type(e).__name__}: {e}"[:1000] if isinstance(e, BaseException) else str(e)


# ---- Receiving ------------------------------------------------------------------------------------------------------

def poll_pending(con, providers, timeout_s=POLL_TIMEOUT_S):
    """Poll every pending reply of these providers, whatever its collection, until all are finished or timeout_s has
    passed; then give up those sent too long ago (expire()). Returns (replies finished, still pending)."""
    setup = light.load(con)
    start, total = time.time(), 0
    rejected = set()   # providers whose key was rejected in this call: not polled again
    while True:
        pending = con.execute(
            "SELECT r.id, r.engine, r.location, r.request_id, r.attempts, r.submitted_at, p.text, c.provider, "
            f"CASE WHEN c.id IN {LATEST} THEN 1 ELSE 0 END AS latest FROM replies r "
            "JOIN collections c ON c.id = r.collection_id JOIN prompts p ON p.id = r.prompt_id "
            f"WHERE r.status = 'pending' AND c.provider IN ({_marks(providers)}) ORDER BY r.id",
            list(providers)).fetchall()
        con.commit()   # no transaction during the polls
        active = [r for r in pending if r["provider"] not in rejected]
        if not active or time.time() - start > timeout_s:
            if active:
                print(f"{len(active)} replies still pending after {timeout_s / 60:.0f} min; the next tick polls them.")
            total += expire(con)
            left = con.execute("SELECT COUNT(*) FROM replies r JOIN collections c ON c.id = r.collection_id "
                               f"WHERE r.status = 'pending' AND c.provider IN ({_marks(providers)})",
                               list(providers)).fetchone()[0]
            con.commit()
            return total, left
        # One poll per Oxylabs job, one per Bright Data snapshot.
        groups = defaultdict(list)
        for row in active:
            groups[(row["provider"], row["request_id"])].append(row)

        def one(item):
            (provider, request_id), rows = item
            if provider in rejected:
                return provider, rows, None, None   # treated as still running
            try:
                return provider, rows, PROVIDERS[provider].fetch(request_id, rows), None
            except retry.KeyRejected as e:
                rejected.add(provider)
                return provider, rows, None, e
            except Exception as e:
                return provider, rows, None, e
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(one, groups.items()))

        finished, unreachable, answered = 0, 0, set()
        for provider, rows, outcomes, err in results:
            if isinstance(err, retry.KeyRejected):
                continue   # left pending: the job may well be alive at the provider
            if err is not None and retry.transient(err):
                # The provider is unreachable or failing: still pending, unless it has been so for too long.
                for row in rows:
                    if age_s(row["submitted_at"]) > config.POLL_ERROR_GRACE_S:
                        _attempt_failed(con, row, f"unanswered: polls still failing {config.POLL_ERROR_GRACE_S // 3600} "
                                                  f"h after it was sent ({describe(err)})")
                        finished += 1
                    else:
                        unreachable += 1
            elif err is not None:
                for row in rows:
                    _attempt_failed(con, row, describe(err))
                finished += len(rows)
            elif outcomes is not None:
                answered.add(provider)
                by_id = {row["id"]: row for row in rows}
                for reply_id, data, error in outcomes:
                    received(con, by_id[reply_id], data, error, setup)
                finished += len(rows)
            else:
                answered.add(provider)
        end(con)
        con.commit()
        for provider, err in {p: e for p, _, _, e in results if isinstance(e, retry.KeyRejected)}.items():
            alerts.key_rejected(con, provider, err)
        for provider in answered - rejected:
            alerts.key_ok(con, provider)
        total += finished
        left = len(active) - finished
        print(f"  {finished} finished this round, {left} pending"
              + (f" ({unreachable} polls failed: provider unreachable, tried again)" if unreachable else ""))
        if left:
            con.commit()   # nor during the wait: alerts.key_ok() has read
            time.sleep(POLL_EVERY_S)


def received(con, row, data, error, setup):
    """A poll's outcome for one reply ({id, engine, provider, attempts, latest}). A reply to collect again (`error`) is
    kept when it isn't sent again: it was paid for, and what can be read of it counts. The raw reply is committed before
    it is read, so it is never lost or bought again, whatever happens next. Commits."""
    if error and (data is None or row["latest"] and row["attempts"] < config.MAX_ATTEMPTS):
        _attempt_failed(con, row, error, paid=data is not None)
        return
    con.execute("UPDATE replies SET status = 'received', received_at = ?, raw_json = ?, error = NULL WHERE id = ?",
                (now(), gzip.compress(json.dumps(data, ensure_ascii=False).encode()), row["id"]))
    spend.charge(con, row["id"], row["provider"], row["engine"])
    con.commit()
    reading.read(con, row, setup)
    con.commit()


def expire(con):
    """What ends whether its provider can be asked or not. A reply it hasn't given config.REPLY_WAIT_S after it was sent
    counts as a failed attempt; a question queued again by hand while the next collection opened fails (fail_unsent()).
    Commits. Returns how many."""
    rows = [r for r in con.execute(
        "SELECT r.id, r.engine, r.attempts, r.submitted_at, c.provider, "
        f"CASE WHEN c.id IN {LATEST} THEN 1 ELSE 0 END AS latest "
        "FROM replies r JOIN collections c ON c.id = r.collection_id WHERE r.status = 'pending'").fetchall()
        if age_s(r["submitted_at"]) > config.REPLY_WAIT_S]
    for row in rows:
        _attempt_failed(con, row, f"no reply {config.REPLY_WAIT_S // 3600} h after it was sent")
    if rows:
        print(f"{len(rows)} replies given up: nothing {config.REPLY_WAIT_S // 3600} h after they were sent.")
    unsent = fail_unsent(con)
    end(con)
    con.commit()
    return len(rows) + unsent


def age_s(ts):
    """Seconds since an ISO timestamp."""
    return (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds()


def collect(con, providers, timeout_s=POLL_TIMEOUT_S):
    """Send and poll until nothing is left to send or to wait for, or timeout_s has passed: what fails is sent again
    while it has attempts left."""
    until = time.time() + timeout_s
    while True:
        tried = sum([submit_queued(con, p) for p in providers])
        _, pending = poll_pending(con, providers, max(0, until - time.time()))
        if pending or not tried:
            return
