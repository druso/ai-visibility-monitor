"""Collection runs: plan the jobs (prompt x engine x location x sample) of each provider's run, submit them through
the provider's adapter, poll until the answers are in, store each raw reply, extract it and match brands.

One run per provider per day. A finished day is skipped, an interrupted one resumed, and a day's run lacking jobs
for newly added engines/prompts is topped up. Every run also polls pending jobs from earlier runs.
A provider without a key is skipped. Each finished attempt adds its price to the answer's cost (storage/spend.py).
"""
import gzip
import json
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import config
import connectors
from connectors import retry
from analysis import light, mentions
from collection import brightdata, oxylabs
from common.brands import load_brands
from extraction import store
from storage import alerts, spend

POLL_EVERY_S = 15
POLL_TIMEOUT_S = 4 * 3600   # Bright Data's Google dataset can take ~3 h for 50 prompts

# The adapters, by the name stored in runs.provider: submit(rows) -> [(response id, request id, error)];
# fetch(request id, rows) -> None (still running) | [(response id, raw reply, error)]; a reply with an error was
# delivered (and paid) but is no use, no reply means nothing was delivered.
PROVIDERS = {"oxylabs": oxylabs, "brightdata": brightdata}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def provider_engines(provider):
    """The engines in config.ENGINES that this provider has set up."""
    return [e for e in config.ENGINES if e in connectors.PROVIDERS[provider].ENGINES]


def plan_jobs(con, provider, prompt_numbers):
    q = "SELECT id, number, text FROM prompts WHERE active = 1"
    prompts = con.execute(q).fetchall()
    if prompt_numbers:
        prompts = [p for p in prompts if p["number"] in prompt_numbers]
    return [(p["id"], p["text"], engine, loc, s)
            for p in prompts for engine in provider_engines(provider) for loc in config.LOCATIONS
            for s in range(1, config.SAMPLES_PER_PROMPT + 1)]


def add_jobs(con, run_id, jobs):
    con.executemany("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no) VALUES (?,?,?,?,?)",
                    [(run_id, pid, engine, loc, s) for pid, _, engine, loc, s in jobs])


def describe(e):
    return f"{type(e).__name__}: {e}"[:1000] if isinstance(e, BaseException) else str(e)


def submit_queued(con, run_id, provider):
    """Submit the run's queued jobs. A job the provider refused is failed (an attempt used). A rejected key, a used-up
    quota or an unreachable provider (network error, HTTP 429/5xx) leaves the job queued without using an attempt: a
    later tick sends it. Returns True if the key was rejected or the quota is used up."""
    rows = con.execute("SELECT r.id, r.engine, r.location, p.text FROM responses r JOIN prompts p ON p.id = r.prompt_id "
                       "WHERE r.run_id = ? AND r.status = 'queued'", (run_id,)).fetchall()
    con.commit()   # no transaction while the provider is called (docs/development.md, "Database code")
    results = PROVIDERS[provider].submit(rows)
    engines = {r["id"]: r["engine"] for r in rows}
    n = {"sent": 0, "left": 0, "failed": 0}
    rejected = None
    for rid, request_id, err in results:
        if request_id:
            con.execute("UPDATE responses SET request_id = ?, status = 'pending', submitted_at = ?, error = NULL, "
                        "attempts = attempts + 1 WHERE id = ?", (request_id, now(), rid))
            n["sent"] += 1
        elif isinstance(err, retry.KeyRejected):
            rejected = err
            n["left"] += 1
        elif retry.transient(err):
            con.execute("UPDATE responses SET error = ? WHERE id = ?", (f"submit: {describe(err)}", rid))
            n["left"] += 1
        else:
            con.execute("UPDATE responses SET status = 'failed', error = ?, attempts = attempts + 1 WHERE id = ?",
                        (describe(err), rid))
            spend.charge(con, rid, provider, engines[rid], paid=False)
            n["failed"] += 1
    con.commit()
    print(f"[{provider}] Submitted {n['sent']} of {len(rows)} jobs" + (f", {n['failed']} failed" if n["failed"] else "")
          + (f", {n['left']} left queued for a later tick (" + (rejected.reason if rejected else "provider unreachable")
             + ")" if n["left"] else "") + ".")
    if rejected:
        alerts.key_rejected(con, provider, rejected)
    elif n["sent"]:
        alerts.key_ok(con, provider)
    return rejected is not None


def poll_pending(con, run_ids, timeout_s=POLL_TIMEOUT_S):
    """Poll every pending response of these runs ({run_id: provider}) until all are finished or timeout_s has
    passed. Returns (answers finished, jobs still pending)."""
    brands = load_brands(con)
    start, total = time.time(), 0
    marks = ",".join("?" * len(run_ids))
    rejected = set()   # providers whose key was rejected in this call: not polled again
    while True:
        pending = con.execute(
            f"SELECT r.id, r.engine, r.location, r.request_id, r.run_id, r.attempts, r.submitted_at, p.text "
            f"FROM responses r JOIN prompts p ON p.id = r.prompt_id WHERE r.run_id IN ({marks}) "
            f"AND r.status = 'pending'", list(run_ids)).fetchall()
        con.commit()   # no transaction during the polls
        active = [r for r in pending if run_ids[r["run_id"]] not in rejected]
        if not active:
            return total, len(pending)
        if time.time() - start > timeout_s:
            print(f"{len(pending)} jobs still pending after {timeout_s / 60:.0f} min; the next run polls them again.")
            return total, len(pending)
        # One poll per Oxylabs job, one per Bright Data snapshot.
        groups = defaultdict(list)
        for row in active:
            groups[(run_ids[row["run_id"]], row["request_id"])].append(row)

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
                        fail(con, row, provider, f"unanswered: polls still failing {config.POLL_ERROR_GRACE_S // 3600} "
                                                 f"h after submission ({describe(err)})")
                        finished += 1
                    else:
                        unreachable += 1
            elif err is not None:
                for row in rows:
                    fail(con, row, provider, describe(err))
                finished += len(rows)
            elif outcomes is not None:
                answered.add(provider)
                by_id = {row["id"]: row for row in rows}
                for response_id, data, error in outcomes:
                    if error:
                        fail(con, by_id[response_id], provider, error, paid=data is not None)
                    else:
                        store_result(con, response_id, by_id[response_id]["engine"], provider, data, brands)
                finished += len(rows)
            else:
                answered.add(provider)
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


def age_s(ts):
    """Seconds since an ISO timestamp (0 if there is none)."""
    if not ts:
        return 0
    return (datetime.now(timezone.utc) - datetime.fromisoformat(ts)).total_seconds()


def fail(con, row, provider, err, paid=False):
    con.execute("UPDATE responses SET status = 'failed', error = ?, completed_at = ? WHERE id = ?",
                (err, now(), row["id"]))
    spend.charge(con, row["id"], provider, row["engine"], paid)


def store_result(con, response_id, engine, provider, data, brands):
    """Store a finished answer's raw reply, extract it, match brands and run the light analyses. extract() sets the
    answer text and moves the status to no_answer when the reply has none (e.g. no AI Overview). Commits.

    The raw reply is committed first, so it is never lost or bought again. If what follows raises (a parser bug), its
    writes are rolled back and the response is `failed` with error 'parse: …': the tick goes on, --retry-failed
    leaves it alone (it has a reply), and the next parser version bump re-extracts it (store.extract_all())."""
    con.execute("UPDATE responses SET status = 'done', completed_at = ?, raw_json = ?, error = NULL WHERE id = ?",
                (now(), gzip.compress(json.dumps(data, ensure_ascii=False).encode()), response_id))
    spend.charge(con, response_id, provider, engine)
    con.commit()
    try:
        store.extract(con, response_id, engine, provider, data)
        mentions.mentions(con, [response_id], brands)
        mentions.object_brands(con, [response_id], brands)
        light.answer(con, response_id)
    except Exception as e:
        con.rollback()
        traceback.print_exc()
        print(f"[{provider}] Response {response_id}: parse failed ({type(e).__name__}); its reply is kept.")
        con.execute("UPDATE responses SET status = 'failed', error = ? WHERE id = ?",
                    (store.parse_error(e), response_id))
    con.commit()


def finish_run(con, run_id, provider):
    counts = dict(con.execute("SELECT status, COUNT(*) FROM responses WHERE run_id = ? GROUP BY status", (run_id,)).fetchall())
    n_failed = counts.get("failed", 0)
    status = "partial" if n_failed or counts.get("pending") or counts.get("queued") else "done"
    con.execute("UPDATE runs SET status = ?, finished_at = ?, n_failed = ? WHERE id = ?", (status, now(), n_failed, run_id))
    con.commit()
    print(f"[{provider}] Run {run_id}: {status}. " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    cost = con.execute("SELECT COALESCE(SUM(cost), 0) FROM responses WHERE run_id = ?", (run_id,)).fetchone()[0]
    print(f"[{provider}] Its answers cost about {spend.fmt(provider, cost)}.")


def estimate(provider, jobs):
    """What these planned jobs would cost, for the log."""
    return spend.fmt(provider, sum(config.PROVIDER_PRICES[provider][j[2]] for j in jobs))


def authorize(provider):
    """Set the provider's key on its session. False if it has no key."""
    return connectors.PROVIDERS[provider].authorize()


def pending_runs(con, providers):
    """Runs of these providers (with a key) that still have jobs pending at the provider: {run_id: provider}."""
    rows = con.execute("SELECT DISTINCT ru.id, ru.provider FROM runs ru JOIN responses r ON r.run_id = ru.id "
                       "WHERE r.status = 'pending'").fetchall()
    return {r["id"]: r["provider"] for r in rows if r["provider"] in providers and authorize(r["provider"])}


def prepare(con, provider, args, today):
    """Start or resume today's run for one provider. Returns its run id, or None if there is nothing to do."""
    if not authorize(provider):
        key = connectors.PROVIDERS[provider].KEY
        origin = config.source(key)[1]
        print(f"[{provider}] Key switched {origin}. Skipping." if origin else
              f"[{provider}] No key: set {key} in .env or the environment. Skipping.")
        return None

    existing = con.execute("SELECT id, status FROM runs WHERE run_date = ? AND provider = ? ORDER BY id DESC LIMIT 1",
                           (today, provider)).fetchone()
    numbers = {int(n) for n in args.prompts.split(",")} if args.prompts else None
    jobs = plan_jobs(con, provider, numbers)

    if existing and not args.force:
        # Top up today's run with jobs it lacks, e.g. an engine or prompt added after it ran.
        have = {tuple(r) for r in con.execute("SELECT prompt_id, engine, location, sample_no FROM responses "
                                              "WHERE run_id = ?", (existing["id"],))}
        missing = [j for j in jobs if (j[0], j[2], j[3], j[4]) not in have]
        if missing:
            print(f"[{provider}] Today's run {existing['id']} lacks {len(missing)} jobs "
                  f"({', '.join(sorted({j[2] for j in missing}))}), est. {estimate(provider, missing)}.")
            if not args.dry_run:
                add_jobs(con, existing["id"], missing)
                con.execute("UPDATE runs SET n_jobs = n_jobs + ?, status = 'running', finished_at = NULL WHERE id = ?",
                            (len(missing), existing["id"]))
                con.commit()
        if existing["status"] == "running" or con.execute(
                "SELECT 1 FROM responses WHERE run_id = ? AND status IN ('queued','pending')", (existing["id"],)).fetchone():
            if args.dry_run:
                print(f"[{provider}] Would resume run {existing['id']}.")
                return None
            print(f"[{provider}] Resuming today's run {existing['id']}.")
            return existing["id"]
        print(f"[{provider}] Today ({today}) already has run {existing['id']} ({existing['status']}). Use --force to run again.")
        return None

    print(f"[{provider}] {len(jobs)} jobs ({len({j[0] for j in jobs})} prompts x {len(provider_engines(provider))} engines x "
          f"{len(config.LOCATIONS)} locations x {config.SAMPLES_PER_PROMPT} samples), est. {estimate(provider, jobs)}.")
    if args.dry_run or not jobs:
        return None

    run_id = con.execute("INSERT INTO runs (run_date, provider, started_at, n_jobs) VALUES (?,?,?,?) RETURNING id",
                         (today, provider, now(), len(jobs))).fetchone()["id"]
    add_jobs(con, run_id, jobs)
    con.commit()
    return run_id


def prepare_retry(con, provider, args):
    """Re-queue the failed jobs of the provider's latest run that have attempts left, and resume that run.
    Never starts a new run. Returns its run id, or None if there is nothing to do. Quiet when there is nothing."""
    if not authorize(provider):
        return None
    latest = con.execute("SELECT id FROM runs WHERE provider = ? ORDER BY id DESC LIMIT 1", (provider,)).fetchone()
    if not latest:
        return None
    run_id = latest["id"]
    # A failed response with a stored reply failed to parse: re-extracted after a parser fix, never bought again.
    retry = "FROM responses WHERE run_id = ? AND status = 'failed' AND attempts < ? AND raw_json IS NULL"
    if args.dry_run:
        n = con.execute(f"SELECT COUNT(*) {retry}", (run_id, config.MAX_ATTEMPTS)).fetchone()[0]
        if n:
            print(f"[{provider}] Would re-queue {n} failed jobs of run {run_id}.")
        return None
    n = con.execute(f"UPDATE responses SET status = 'queued', error = NULL WHERE id IN (SELECT id {retry})",
                    (run_id, config.MAX_ATTEMPTS)).rowcount
    con.commit()
    if n:
        print(f"[{provider}] Re-queued {n} failed jobs of run {run_id}.")
    if con.execute("SELECT 1 FROM responses WHERE run_id = ? AND status IN ('queued','pending')", (run_id,)).fetchone():
        return run_id
    return None


def start(con, args):
    """Start or resume today's run for each provider (with args.retry_failed: re-queue the failed jobs of each
    provider's latest run instead) and submit its queued jobs. Returns {run_id: provider}."""
    today = datetime.now(timezone.utc).date().isoformat()
    run_ids = {}
    for provider in [args.provider] if args.provider else config.PROVIDERS:
        run_id = prepare_retry(con, provider, args) if args.retry_failed else prepare(con, provider, args, today)
        if run_id:
            run_ids[run_id] = provider
    for run_id, provider in run_ids.items():
        submit_queued(con, run_id, provider)
    return run_ids
