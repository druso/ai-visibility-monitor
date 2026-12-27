"""Job queue for the data-driven tasks: one `jobs` table, worked by tick.py every 15 minutes.

A task is registered here by the module that implements it (register()); its rules are config.TASKS[name]. For
each task, a tick:
1. sweeps: the task lists the items that are due (e.g. the marks nothing holds: storage/marks.py); they are queued,
   unique per (task, item_key, version). Queued jobs the task no longer wants are skipped, and queued again if it
   wants them later. The LLM tasks work several versions at once, those their queued jobs name;
2. polls (batch mode): jobs `waiting` on an external batch are handed back to the task with the batch's id;
3. works: queued jobs are claimed (`running`, `locked_until` = now + lease) and submitted as a group (batch mode) or
   run through a pool of parallel requests (sync mode, work_pool()), until the tick's time is up, the task's limit
   or the task's own hold (register(hold=): the LLM tasks' monthly limit). Each version has a mode (the task's, or
   its own from register(modes=)): the batch
   versions are worked first, then the sync ones.

A job whose task raises one of its declared `errors` goes back to `queued`, after backoff_s × 2^(attempts - 1),
until max_attempts; then it is `failed`. A task raises Permanent for an error no retry can fix, and Stop for a
configuration problem (a bad key): the job is released without using an attempt and the task stops for this run.
A batch task raises Defer when the service has no room for more now (Azure's enqueued-token limit): what it
submitted stays submitted, the rest of the claim is released without using an attempt, and the task stops claiming
for this run; the next tick tries again. A sync call raises Busy when the service still refuses for its rate limit
after waiting: the job is released without using an attempt and the pool shrinks (work_pool()).
Any other exception is taken for a bug: in sync mode that job is failed; in batch mode the claim is released without
using an attempt (one bad item must not fail 10,000 jobs); either way the task stops for this run, so a bug can't
spend every job's attempts (and API calls) in one go. A batch task guards each item itself (item_failed()): one item
that raises fails only its own job. A poll that raises one of the task's `errors` (a timeout) leaves its batch
waiting and the next batch is polled. A job left `running` by a tick that died is queued again, after the same
wait, once its lock has expired.

Follow-ups need no wiring: a task's sweep reads what other tasks produced, so the next tick queues it.
"""
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as wait_futures
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import config
from storage import db

TASKS = {}   # name -> the task's functions, filled by register()


class Permanent(Exception):
    """An error no retry can fix: the job fails at once."""


class Stop(Exception):
    """A configuration problem: the job is released without using an attempt and the task stops for this run. counts:
    the outcomes that a batch task's submit() would have returned."""

    def __init__(self, message, counts=()):
        super().__init__(message)
        self.counts = Counter(counts)


class Defer(Exception):
    """No room for more now (a quota): the claimed jobs not yet submitted are released without using an attempt and
    the task stops claiming for this run. Raised by a batch task's submit() after committing what it did submit."""


class Busy(Exception):
    """A sync call still refused for the service's rate limit after its waits: the job is released without using an
    attempt and the pool shrinks. last=True (no time left to wait before the deadline): the pool stops claiming."""

    def __init__(self, message, last=False):
        super().__init__(message)
        self.last = last


def register(name, *, version, sweep, wanted=None, later=None, errors=(), setup=None, modes=None, workers=None,
             prepare=None, call=None, finish=None, submit=None, poll=None, hold=None, ended=None):
    """Add a task. version(con) -> the version it works, or a list of them; sweep(con) -> the (item key, version) pairs
    that are due; wanted, later: SQL conditions on a row of jobs: it still wants the job (default: it is of its
    version), the job is worked after the rest; setup() -> a context passed to the others (e.g. an API client), or None
    when the task isn't configured (jobs then stay queued). modes(con) -> {version: "sync" | "batch"} for versions that
    don't use the task's mode. Sync mode (work_pool()) needs prepare(con, ctx, job) -> what the call needs (main thread,
    may touch the database); call(ctx, prepared, deadline, note) -> the result (a worker thread: no database; note(key)
    counts an event, e.g. a rate-limit wait; raises Busy); finish(con, ctx, job, prepared, result) -> output (stored as
    JSON in jobs.output) or None (main thread); workers(con, versions) -> the pool's size (default 1). Batch mode needs
    submit(con, ctx, jobs), which calls wait() (and may return a Counter of outcomes), and poll(con, ctx, external_id,
    jobs) -> Counter of outcomes, which calls complete() or fail() for each finished job. hold(con) -> why no more jobs
    may be claimed now, or None (batches already sent are still polled). ended(con) is called on the main thread at the
    end of each work(), after a Stop or without a configuration too. `errors`: the exception types worth a retry."""
    TASKS[name] = {"version": version, "sweep": sweep, "wanted": wanted, "later": later or "1 = 0",
                   "errors": tuple(errors), "setup": setup or (lambda: True), "modes": modes, "workers": workers,
                   "prepare": prepare, "call": call, "finish": finish, "submit": submit, "poll": poll, "hold": hold,
                   "ended": ended}


def rules(name):
    return {**config.TASK_DEFAULTS, **config.TASKS.get(name, {})}


def now(offset_s=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=offset_s)).isoformat(timespec="seconds")


# ---- Job state changes (the caller commits) ----------------------------------------------------------------------

def versions(con, name):
    """The versions the task works now, as a list."""
    v = TASKS[name]["version"](con)
    return [v] if isinstance(v, str) else list(v)


def enqueue(con, name, items):
    """Queue (item key, version) pairs; one that was skipped starts over, any other job of the same key and version
    stays as it is."""
    con.executemany("INSERT INTO jobs (task, item_key, version) VALUES (?,?,?) ON CONFLICT (task, item_key, version) "
                    "DO UPDATE SET status = 'queued', attempts = 0, run_after = NULL, last_error = NULL, "
                    "created_at = excluded.created_at, updated_at = excluded.updated_at WHERE jobs.status = 'skipped'",
                    [(name, str(key), version) for key, version in items])


def claim(con, name, version, n):
    """Up to n queued jobs of the version (or list of versions) that are due and still wanted, marked running; each
    claim counts as an attempt. Commits."""
    vs = [version] if isinstance(version, str) else list(version)
    if not vs:
        return []
    wanted = f"AND {TASKS[name]['wanted']} " if TASKS[name]["wanted"] else ""
    skip_locked = " FOR UPDATE SKIP LOCKED" if db.is_postgres() else ""
    rows = con.execute(
        "UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_until = ?, updated_at = ? "
        f"WHERE id IN (SELECT id FROM jobs WHERE task = ? AND version IN ({','.join('?' * len(vs))}) "
        f"AND status = 'queued' {wanted}AND (run_after IS NULL OR run_after <= ?) "
        f"ORDER BY CASE WHEN {TASKS[name]['later']} THEN 1 ELSE 0 END, id LIMIT ?{skip_locked}) RETURNING *",
        (now(config.TICK["lease_s"]), now(), name, *vs, now(), n)).fetchall()
    con.commit()
    return sorted(rows, key=lambda r: r["id"])


def wait(con, job_ids, external_id, model=None):
    """The jobs were sent to an external batch: poll() gets them back with its id."""
    con.executemany("UPDATE jobs SET status = 'waiting', external_id = ?, model = COALESCE(?, model), "
                    "locked_until = NULL, updated_at = ? WHERE id = ?",
                    [(external_id, model, now(), i) for i in job_ids])


def still_waiting(con, jobs):
    """Those of these jobs that still wait on their external batch, held until the caller commits: another process may
    have collected it meanwhile."""
    return [j for j in jobs if con.execute("UPDATE jobs SET updated_at = updated_at WHERE id = ? AND status = 'waiting' "
                                           "AND external_id = ?", (j["id"], j["external_id"])).rowcount]


def complete(con, job, output=None):
    con.execute("UPDATE jobs SET status = 'done', output = ?, last_error = NULL, locked_until = NULL, updated_at = ? "
                "WHERE id = ?", (output, now(), job["id"]))


def fail(con, job, error, permanent=False):
    """Queue the job again after its backoff, or give up after max_attempts. Returns the new status."""
    r = rules(job["task"])
    status = "failed" if permanent or job["attempts"] >= r["max_attempts"] else "queued"
    run_after = now(r["backoff_s"] * 2 ** max(job["attempts"] - 1, 0)) if r["backoff_s"] else None
    con.execute("UPDATE jobs SET status = ?, last_error = ?, run_after = ?, locked_until = NULL, updated_at = ? "
                "WHERE id = ?", (status, str(error)[:2000], run_after, now(), job["id"]))
    return status


def release(con, job_ids):
    """Back to the queue without using an attempt (the claim counted one): a config stop, a deferral, a quota."""
    con.executemany("UPDATE jobs SET status = 'queued', attempts = attempts - 1, locked_until = NULL, updated_at = ? "
                    "WHERE id = ?", [(now(), i) for i in job_ids])
    return len(job_ids)


def put_off(con, job_id, seconds):
    """release() a job that this run can't do, so that this run doesn't claim it again: not for `seconds`."""
    release(con, [job_id])
    con.execute("UPDATE jobs SET run_after = ? WHERE id = ?", (now(seconds), job_id))


def skip(con, job):
    """The task no longer wants this job: sweep() may queue it again."""
    con.execute("UPDATE jobs SET status = 'skipped', locked_until = NULL, updated_at = ? WHERE id = ?",
                (now(), job["id"]))


def item_failed(con, job, stage, e):
    """One item of a batch failed (a bug or bad data in that item only): print its traceback and fail its job with
    '<stage>: <Type>: <message>' (an attempt is used: failed after max_attempts).
    Returns the new status. The caller commits."""
    traceback.print_exception(e)
    print(f"[{job['task']}] Job {job['id']} ({job['item_key']}): {stage} failed: {type(e).__name__}: {str(e)[:200]}")
    return fail(con, job, f"{stage}: {type(e).__name__}: {e}")


def add_usage(con, job_id, input_tokens=0, output_tokens=0, cost=0):
    con.execute("UPDATE jobs SET input_tokens = input_tokens + ?, output_tokens = output_tokens + ?, cost = cost + ? "
                "WHERE id = ?", (input_tokens, output_tokens, cost, job_id))


def release_stale(con, name):
    """Jobs whose tick died while running them: queued again (their attempt counts), or failed if none are left."""
    n = 0
    for job in con.execute("SELECT * FROM jobs WHERE task = ? AND status = 'running' AND locked_until < ?",
                           (name, now())).fetchall():
        fail(con, job, "the run working on this job stopped before it finished")
        n += 1
    con.commit()
    return n


def waiting_retries(con, name):
    """(how many queued jobs wait for their next try, when the last of them is due)."""
    return tuple(con.execute("SELECT COUNT(*), MAX(run_after) FROM jobs WHERE task = ? AND status = 'queued' "
                             "AND run_after > ?", (name, now())).fetchone())


# ---- Sweep and work ----------------------------------------------------------------------------------------------

def sweep(con, name, dry_run=False):
    """Skip the queued jobs the task no longer wants, and queue its items that are due. Returns how many."""
    t = TASKS[name]
    wanted, params = (t["wanted"], []) if t["wanted"] else ("version = ?", [t["version"](con)])
    con.execute("UPDATE jobs SET status = 'skipped', updated_at = ? WHERE task = ? AND status = 'queued' "
                f"AND NOT ({wanted})", (now(), name, *params))
    items = t["sweep"](con)
    if dry_run:
        con.rollback()
        return len(items)
    enqueue(con, name, items)
    con.commit()
    return len(items)


def work(con, name, deadline=None, mode=None, limit=None, workers=None, sync_s=None):
    """Poll the task's waiting batches, then submit the queued jobs of its batch versions and run those of its sync
    versions through the pool, until `deadline` (a time.time()), its limit or its hold. mode: "sync" runs
    every version sync (by hand: llm_analysis.py --sync); "batch" every version that can (a sync-only one stays sync).
    workers: the pool's size (default: the task's). sync_s: the sync versions get at most this many seconds.
    Returns a Counter of outcomes."""
    t, r = TASKS[name], rules(name)
    limit = limit or r["limit"]
    counts = Counter()
    if n := release_stale(con, name):
        print(f"[{name}] {n} jobs left running by an earlier run were released.")
    ctx = t["setup"]()
    if ctx is None:
        print(f"[{name}] Not configured; jobs stay queued.")
        if t["ended"]:
            t["ended"](con)
        return counts
    claimed = []
    try:
        if t["poll"] and mode != "sync":
            for (external_id,) in con.execute("SELECT DISTINCT external_id FROM jobs WHERE task = ? AND "
                                              "status = 'waiting' ORDER BY 1", (name,)).fetchall():
                jobs = con.execute("SELECT * FROM jobs WHERE task = ? AND status = 'waiting' AND external_id = ?",
                                   (name, external_id)).fetchall()
                con.commit()   # no transaction while the service is asked
                try:
                    counts.update(t["poll"](con, ctx, external_id, jobs))
                    con.commit()
                except t["errors"] as e:   # a timeout, a 5xx: the batch stays waiting, the next one is polled
                    con.rollback()
                    print(f"[{name}] Poll of batch {external_id} failed ({type(e).__name__}: {str(e)[:200]}); "
                          f"it stays waiting.")
                    counts["poll failed"] += 1
        own = t["modes"](con) if t["modes"] else {}

        def mode_of(v):
            return "sync" if "sync" in (mode, own.get(v)) else (mode or own.get(v) or r["mode"])

        vs = versions(con, name)   # after the polls, which queue jobs again
        batch_vs, sync_vs = [v for v in vs if mode_of(v) == "batch"], [v for v in vs if mode_of(v) == "sync"]
        if batch_vs:
            submit_batches(con, name, ctx, batch_vs, deadline, limit, counts, claimed)
        if sync_vs:
            until = deadline if sync_s is None else min(deadline or float("inf"), time.time() + sync_s)
            size = workers or (t["workers"](con, sync_vs) if t["workers"] else 1)
            work_pool(con, name, ctx, sync_vs, until, limit, size, counts, claimed)
    except Stop as e:
        con.rollback()
        release(con, [j["id"] for j in still_running(con, claimed)])
        con.commit()
        print(f"[{name}] Stopped: {e}")
        counts["stopped"] += 1
    if t["ended"]:
        t["ended"](con)
    return counts


def _room(con, name, deadline, limit, claimed):
    """How many more jobs may be claimed now (0: none): the deadline, the limit, the task's hold."""
    if deadline is not None and time.time() >= deadline:
        return 0
    if limit is not None and len(claimed) >= limit:
        return 0
    if TASKS[name]["hold"] and (why := TASKS[name]["hold"](con)):
        print(f"[{name}] {why}")
        return 0
    return (limit - len(claimed)) if limit is not None else 1_000_000


def submit_batches(con, name, ctx, vs, deadline, limit, counts, claimed):
    """Claim the queued jobs of the versions `vs` by batch_size and hand each group to the task's submit()."""
    t, r = TASKS[name], rules(name)
    while room := _room(con, name, deadline, limit, claimed):
        jobs = claim(con, name, vs, min(r["batch_size"], room))
        if not jobs:
            break
        claimed += [j["id"] for j in jobs]
        try:
            counts.update(t["submit"](con, ctx, jobs) or {})
            counts["submitted"] += len(jobs)
        except Stop as e:
            counts.update(e.counts)
            raise
        except Defer as e:
            con.rollback()
            left = [j["id"] for j in still_running(con, [j["id"] for j in jobs])]
            counts["submitted"] += len(jobs) - len(left)
            counts["deferred"] += release(con, left)
            con.commit()
            print(f"[{name}] {e}")
            break
        except (Permanent, *t["errors"]) as e:
            con.rollback()
            print(f"[{name}] {type(e).__name__}: {str(e)[:300]}")
            for job in still_running(con, [j["id"] for j in jobs]):
                counts[fail(con, job, e, permanent=isinstance(e, Permanent))] += 1
        except Exception as e:   # a bug in the task, not in one item: the claim is released (work()), the task stops
            con.rollback()
            traceback.print_exc()
            raise Stop(f"unexpected {type(e).__name__}: {str(e)[:200]}; the claim is released without using an "
                       f"attempt") from e
        con.commit()


@contextmanager
def _rollback_on_error(con):
    """Inside the pool's `with`: leaving a pool waits for its calls, so an error rolls back first."""
    try:
        yield
    except BaseException:
        con.rollback()
        raise


def work_pool(con, name, ctx, vs, deadline, limit, size, counts, claimed):
    """Run the queued jobs of the versions `vs` through `size` parallel calls. The worker threads only run the
    task's call(); this thread claims, prepares, finishes and fails jobs, on its one connection. It claims one job per
    free slot, so nothing sits claimed but not started, and stops claiming at the deadline, the limit, the hold, an
    empty queue or a Stop; then it waits for the calls in flight (each bounded by the client's timeout) and finishes
    them. A Busy releases its job without using an attempt and halves the pool; every config.LLM_SYNC["grow_after"]
    successes in a row it grows by one again, up to `size`. A Busy at a pool of 1, or one with no time left to wait,
    stops the claiming for this run (the next round or tick tries again). Raises the Stop, if any, once nothing is in
    flight."""
    t = TASKS[name]
    lock = threading.Lock()

    def note(key, n=1):
        with lock:
            counts[key] += n

    current, lowest, streak, stop, empty, halted = size, size, 0, None, False, False
    inflight = {}   # future -> (job, prepared)

    def fail_job(job, e, permanent=False):
        con.rollback()
        print(f"[{name}] Job {job['id']}: {type(e).__name__}: {str(e)[:300]}")
        counts[fail(con, job, e, permanent=permanent)] += 1
        con.commit()

    def unexpected(job, e):
        traceback.print_exception(e)
        fail_job(job, f"{type(e).__name__}: {e}", permanent=True)
        return Stop(f"unexpected {type(e).__name__}; the job is failed, see the traceback above")

    with ThreadPoolExecutor(size) as pool, _rollback_on_error(con):
        while True:
            while stop is None and not empty and not halted and len(inflight) < current:
                room = _room(con, name, deadline, limit, claimed)
                jobs = claim(con, name, vs, min(current - len(inflight), room)) if room else []
                if not jobs:
                    empty = True   # nothing more this run (or no room left)
                    break
                claimed += [j["id"] for j in jobs]
                for i, job in enumerate(jobs):
                    if stop is not None:   # a Stop while preparing: the rest of the claim goes back
                        counts["released"] += release(con, [j["id"] for j in jobs[i:]])
                        con.commit()
                        break
                    try:
                        prepared = t["prepare"](con, ctx, job)
                        con.commit()
                    except Stop as e:
                        con.rollback()
                        release(con, [job["id"]])
                        con.commit()
                        stop = e
                        continue
                    except (Permanent, *t["errors"]) as e:
                        fail_job(job, e, permanent=isinstance(e, Permanent))
                        continue
                    except Exception as e:
                        stop = unexpected(job, e)
                        continue
                    inflight[pool.submit(t["call"], ctx, prepared, deadline, note)] = (job, prepared)
            if not inflight:
                break
            con.commit()   # no transaction while the calls run (the hold reads what was spent)
            finished, _ = wait_futures(inflight, return_when=FIRST_COMPLETED)
            for future in finished:
                job, prepared = inflight.pop(future)
                try:
                    result = future.result()
                    output = t["finish"](con, ctx, job, prepared, result)
                    complete(con, job, output)
                    con.commit()
                except Busy as e:
                    con.rollback()
                    counts["released (rate limit)"] += release(con, [job["id"]])
                    con.commit()
                    halted = halted or e.last or current == 1
                    current, streak = max(1, current // 2), 0
                    lowest = min(lowest, current)
                    empty = False   # the job is queued again
                    print(f"[{name}] {e}; " + ("no more claims in this run." if halted else
                                               f"the pool shrinks to {current}."))
                    continue
                except Stop as e:
                    con.rollback()
                    release(con, [job["id"]])
                    con.commit()
                    stop = stop or e
                    continue
                except (Permanent, *t["errors"]) as e:
                    fail_job(job, e, permanent=isinstance(e, Permanent))
                    streak = 0
                    continue
                except Exception as e:
                    stop = stop or unexpected(job, e)
                    continue
                counts["done"] += 1
                streak += 1
                if current < size and streak >= config.LLM_SYNC["grow_after"]:
                    current, streak = current + 1, 0
    if lowest < size:
        counts["pool lowest"] = min(counts.get("pool lowest", lowest), lowest)
    if stop is not None:
        raise stop


def still_running(con, ids):
    """The jobs of these that this run claimed and that are not done, failed, released or skipped."""
    if not ids:
        return []
    return con.execute(f"SELECT * FROM jobs WHERE status = 'running' AND id IN ({','.join('?' * len(ids))}) "
                       "ORDER BY id", ids).fetchall()
