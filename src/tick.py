"""One "tick" of the pipeline: collection, then the job queue. It starts, works and exits.

On Railway it runs as its own cron service, every 15 minutes (`python src/tick.py`); Railway skips a scheduled run while the
previous one is still going, so a tick must exit. Every tick first records a heartbeat (scheduler_state
`tick_heartbeat`: time, core version, commit, database, which keys it sees), which the dashboard's Pipeline page shows;
while the pipeline is paused (setting `scheduler`, started and paused on that page) it then loads the analyses'
definitions and does what steps 6 and 7 do without spending. A running tick:
1. loads the analyses' definitions, so what it reads is marked for their versions (storage/marks.py);
2. reads the replies stored and not read yet (a tick killed in between: collection/reading.py);
3. opens a collection (collection/replies.py) for every provider with a key whose slot is due (storage/schedule.py): the
   latest whole interval of the rhythm (Configuration › Schedule; default config.SCHEDULE), whatever time the tick
   starts. The collection itself marks its slot as used; a provider without a key opens none, and its slot stays due;
4. sends what is queued, for the first time or again, polls every reply under way for up to TICK["collect_poll_s"],
   and stores and reads those that are ready; later ticks get the rest;
5. looks up Google's redirects among the replies' sources for up to TICK["redirects_s"]; a reply is read once its own
   are done (collection/redirects.py). Then ends the collections with nothing left to wait for, and names, in its
   summary, each engine whose latest ended collection lost its sources or can't be read (storage/health.py);
6. brings the pages' keys to url_key()'s rules when a deploy changed them (collection/reading.remap(); while the
   pipeline is paused too: it calls nothing outside the database). A changed brand, label or rule touches no past
   record: it reads what arrives from then on (analysis/light.py);
7. works on what someone asked again of the past (src/past.py) for up to TICK["requests_s"], never into the next
   collection's time; the next tick goes on where it stopped. Extraction and light analysis run while the pipeline is
   paused too. The LLM analyses they bring wait for a yes (storage/redo_requests.py);
8. queues each task's new items and works the queue until TICK["time_budget_s"] is up (jobqueue.py); the LLM
   tasks come first, and their sync work (a pool of parallel calls) gets at most TICK["llm_sync_s"] each, so
   fetch_page keeps its share of the time;
9. while LLM batches are out on Azure or sync LLM jobs are queued, stays to keep them moving (drain_llm()): each
   round runs the sync jobs until the next batch check is due (TICK["llm_poll_s"]), then collects the finished
   batches and submits the next queued jobs, until nothing is waiting or can run, TICK["llm_drain_s"] is up or the
   next collection is due. Azure's enqueued-token limit lets only ~200K tokens be in batches at once, and a batch takes
   minutes, so without this a run's batches went out one per tick; a week of sync work at ~500 prompts takes one or two
   ticks' drains.

    python src/tick.py            # one tick
    python src/tick.py --force    # even while the pipeline is paused (spends money)
    python src/tick.py --dry-run  # what is due and what would be queued; calls no API, writes only the schema and seeds

Only one tick runs at a time (storage/lock.py: a Postgres advisory lock, or a file lock next to the SQLite file); a
second one, or collect.py, exits at once. Output goes to stdout (Railway's logs) and, whole and with
a summary line, to the `logs` table (storage/logs.py).
"""
import argparse
import json
import os
import time
import traceback
from datetime import datetime, timezone

import config
import connectors
from collection import reading, redirects, replies
from extraction.store import write_coverage
from storage import alerts, config_tables, db, health, logs, marks, redo_requests, schedule, spend
from storage.lock import tick_lock
import jobqueue
import past
import tasks  # (registers the queue tasks)
from tasks import analyse

FAILED = []           # queue tasks that crashed in this tick (tick() carries on with the others)


def open_due(con, now, dry_run):
    """Step 3: open the collections whose slot is due, in one transaction with the start of the rhythm when it had none:
    a tick killed in between leaves neither. Returns (a summary line or None, the Turns of the providers with a key)."""
    rhythm = schedule.rhythm(con)
    turns = schedule.turns(con, config.PROVIDERS, now, rhythm)
    keyed = {p: t for p, t in turns.items() if replies.authorize(p)}
    if not any(t.due for t in (keyed or turns).values()):   # without any key, the slot of any provider
        print(f"Next collection: {schedule.next_collection(keyed or turns)}.")
        return None, keyed
    print(f"{now:%Y-%m-%d %H:%M} UTC: a collection is due.")
    opened = {}
    for provider, t in turns.items():   # one without a key too: it says so
        if t.due:
            opened |= replies.open_collections(con, [provider], "scheduled", schedule.iso(t.due), dry_run=dry_run)
    if opened and rhythm.start is None:
        schedule.keep_start(con, now)
    con.commit()
    if not opened and not dry_run:   # no key, or no active prompt
        print("No collection opened: it stays due; the next tick tries again.")
    return f"collection opened ({', '.join(f'{p} {i}' for i, p in opened.items()) or 'none'})", keyed


def tick(con, dry_run):
    FAILED.clear()
    deadline = time.time() + config.TICK["time_budget_s"]
    summary = []
    now = datetime.now(timezone.utc)
    if not dry_run and (n := spend.fill(con)):
        summary.append(f"costs added to {n} rows")
    if not dry_run:
        analyse.load_definitions(con)   # first: what is read below is marked for the versions that are current then

    if not dry_run and (read := reading.read_received(con)):
        summary.append("stored replies read (" + ", ".join(f"{k} {v}" for k, v in read.items()) + ")")

    line, turns = open_due(con, now, dry_run)
    if line:
        summary.append(line)

    if not dry_run:
        providers = [p for p in config.PROVIDERS if replies.authorize(p)]
        for provider in providers:
            replies.submit_queued(con, provider)
        stored, left = replies.poll_pending(con, providers, config.TICK["collect_poll_s"])
        if stored or left:
            summary.append(f"{stored} replies finished, {left} pending")
        looked_up = {}
        try:
            looked_up = redirects.resolve(con, config.TICK["redirects_s"])
            if looked_up:
                summary.append("source redirects (" + ", ".join(f"{k} {v}" for k, v in looked_up.items()) + ")")
        except Exception as e:   # like a queue task below: the tick goes on and ends as an error
            con.rollback()
            traceback.print_exc()
            FAILED.append("redirects")
            summary.append(f"redirects: ERROR {type(e).__name__}: {str(e)[:200]}")
        replies.end(con)
        con.commit()
        if (n := reading.not_read(con)) or looked_up.get("not read"):   # an error, not the replies' own fault
            FAILED.append("reading replies")
            summary.append(f"reading replies: ERROR, {n} wait for the next tick")
        if undeclared := config_tables.undeclared_types(con):   # seed() printed the line that explains it
            summary.append("labels of undeclared types: " + ", ".join(f"{t} {n}" for t, n in undeclared.items()))
        for row in health.alerts(con):   # an engine whose answers lost their sources (storage/health.py)
            print(f"Source health: {health.describe(row)}.")
            summary.append(f"source health: {row['engine']} {row['state']} ({row['provider']} collection "
                           f"{row['collection_id']})")

    if not dry_run and reading.remap_due(con):   # url_key()'s rules changed in a deploy
        if counts := reading.remap(con):
            summary.append("pages' keys (" + ", ".join(f"{k} {v}" for k, v in counts.items()) + ")")
        con.commit()
    if not dry_run:
        until, room = time.time() + config.TICK["requests_s"], schedule.ends_wait(turns)
        summary += work_past(con, min(until, room.timestamp()) if room else until, redo_requests.KINDS)
    for name in jobqueue.TASKS:
        # A task that crashes (a bug, a value the database refuses) must not stop the tasks after it: its work is
        # rolled back, the traceback printed, and the tick goes on; main() then ends the run as an error.
        try:
            n = jobqueue.sweep(con, name, dry_run=dry_run)
            print(f"[{name}] {n} new items{' would be' if dry_run else ''} queued.")
            if dry_run:
                continue
            counts = jobqueue.work(con, name, deadline=deadline,
                                   sync_s=config.TICK["llm_sync_s"] if name in marks.TASKS.values() else None)
        except Exception as e:
            con.rollback()
            traceback.print_exc()
            FAILED.append(name)
            summary.append(f"{name}: ERROR {type(e).__name__}: {str(e)[:200]}")
            continue
        if name == tasks.fetch_page.TASK and (left := tasks.fetch_page.unsettled(con)):   # its errors are printed
            FAILED.append(name)
            summary.append(f"{name}: ERROR, {len(left)} pages' citations wait for the next tick to take their text")
        again = tasks.fetch_page.fetched_again(counts)
        line = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        print(f"[{name}] {line or 'nothing to do'}")
        summary.append(f"{name}: {n} queued" + (f", {line}" if line else "") + (f"; {again}" if again else ""))
    if not dry_run:
        until = time.time() + config.TICK["llm_drain_s"]
        if room := schedule.ends_wait(turns):
            until = min(until, room.timestamp())
        drained = drain_llm(con, until)
        if drained:
            summary.append(drained)
        redo_requests.close(con)
        if rejected := alerts.rejected_keys(con):   # last: the queue work above meets Azure's
            summary.append(", ".join(f"{p} {v.get('reason', 'key rejected')} (since {v['since'][:16]})"
                                     for p, v in rejected.items()))
    return "; ".join(summary) or "nothing to do"


def work_past(con, until, kinds):
    """Step 7: the work of the requests about the past, of these kinds, until then. Returns summary lines."""
    try:
        lines, errors = past.work(con, until, kinds)
        if errors:
            FAILED.append("requests")
        return lines
    except Exception as e:   # like a queue task: the tick goes on, ends as an error, and the next one tries again
        con.rollback()
        traceback.print_exc()
        FAILED.append("requests")
        return [f"requests: ERROR {type(e).__name__}: {str(e)[:200]}"]


def waiting_batches(con, tasks):
    """How many jobs of these tasks are out in a batch (status `waiting`)."""
    marks = ",".join("?" * len(tasks))
    return con.execute(f"SELECT COUNT(*) FROM jobs WHERE task IN ({marks}) AND status = 'waiting'",
                       list(tasks)).fetchone()[0]


def queued_sync(con, tasks):
    """How many queued jobs of these tasks are of a version that runs sync."""
    n = 0
    for name in tasks:
        t, mode = jobqueue.TASKS[name], jobqueue.rules(name)["mode"]
        own = t["modes"](con) if t["modes"] else {}
        vs = [v for v in jobqueue.versions(con, name) if own.get(v, mode) == "sync"]
        if vs:
            n += con.execute(f"SELECT COUNT(*) FROM jobs WHERE task = ? AND status = 'queued' "
                             f"AND version IN ({','.join('?' * len(vs))})", (name, *vs)).fetchone()[0]
    return n


WORKED = ("done", "queued", "failed", "submitted")   # a round's outcomes that moved a job on: not a release, a rate
                                                     # wait, a deferral or a failed poll, which the next round repeats


def add_counts(totals, counts):
    for k, v in counts.items():
        totals[k] = min(totals.get(k, v), v) if k == "pool lowest" else totals.get(k, 0) + v


def drain_llm(con, until, sleep=time.sleep):
    """Step 9: while LLM batches are out or sync LLM jobs are queued, work the LLM tasks in rounds, up to `until` (a
    time.time()). A round with sync work runs it until the next batch check is due (TICK["llm_poll_s"] from the round's
    start), then polls and submits; a round with only batches out waits TICK["llm_poll_s"] first. After a round that
    moved no job on (WORKED) the next one waits too, or, with no batch out, the drain ends. Skips a task that failed
    earlier in this tick. Returns a summary line, or ''."""
    tasks = [t for t in marks.TASKS.values() if t in jobqueue.TASKS and t not in FAILED]

    def left():
        return (waiting_batches(con, tasks), queued_sync(con, tasks)) if tasks else (0, 0)

    out, queued = left()
    if not out and not queued:
        return ""
    rounds, totals, poll_s, stalled = 0, {}, config.TICK["llm_poll_s"], False
    while tasks and (out or queued):
        if queued and not stalled:
            if time.time() >= until:
                break
        else:   # only batches out, or sync jobs none of which could run last round: wait for the next check
            if time.time() + poll_s >= until:
                break
            con.commit()   # no transaction during the wait
            sleep(poll_s)
        next_poll = min(time.time() + poll_s, until) if queued else time.time()
        rounds += 1
        ran = 0
        for name in list(tasks):
            try:
                # Sync jobs until the next batch check (the tasks in turn), then batches polled and submitted.
                counts = jobqueue.work(con, name, deadline=until, sync_s=max(0, next_poll - time.time()))
            except Exception as e:
                con.rollback()
                traceback.print_exc()
                FAILED.append(name)
                tasks.remove(name)
                print(f"[{name}] ERROR while draining: {type(e).__name__}: {str(e)[:200]}")
                continue
            add_counts(totals, counts)
            ran += sum(counts.get(k, 0) for k in WORKED)
        out, queued = left()
        stalled = bool(queued) and not ran   # backoff, a rate limit, the monthly limit, a stopped task: none could run
        if stalled and not out:
            break
    line = ", ".join(f"{k}={v}" for k, v in sorted(totals.items()))
    print(f"LLM queue drained for {rounds} rounds" + (f": {line}" if line else "")
          + f"; {out} jobs still out in batches, {queued} sync jobs still queued.")
    return (f"llm drain: {rounds} rounds" + (f", {line}" if line else "") + (f", {out} still out" if out else "")
            + (f", {queued} sync queued" if queued else ""))


KEYS = {**{p: connectors.PROVIDERS[p].KEY for p in config.PROVIDERS}, "azure_endpoint": "AZURE_OPENAI_ENDPOINT",
        "azure_key": "AZURE_API_KEY"}


def heartbeat(con, enabled):
    """Record that a tick ran, where, and with which keys (names only: never a value)."""
    beat = {"at": jobqueue.now(), "core_version": config.core_version(),
            "commit": os.environ.get("RAILWAY_GIT_COMMIT_SHA"),   # hosted: the instance repository's
            "service": os.environ.get("RAILWAY_SERVICE_NAME"), "database": db.location(),
            "keys": {name: bool(config.secret(env)) for name, env in KEYS.items()}, "enabled": enabled}
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES ('tick_heartbeat', ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (beat["at"], json.dumps(beat)))
    con.commit()


def while_paused(con):
    """What a paused tick still does, since it spends nothing: the costs of a new price, the pages' keys after a deploy
    changed their rules, and what was asked again of the past, but for LLM analyses. Returns the summary."""
    FAILED.clear()
    print(f"Costs added to {spend.fill(con)} rows.")
    if reading.remap_due(con):
        counts = reading.remap(con)
        con.commit()
        print("Pages' keys: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "none moved") + ".")
    lines = work_past(con, time.time() + config.TICK["requests_s"], past.FREE)
    summary = "; ".join(["paused", *lines])
    print(f"Paused: {'; '.join(lines) or 'nothing asked of the past'}.")
    if FAILED:
        raise SystemExit(summary)
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true", help="run even while the pipeline is paused")
    ap.add_argument("--dry-run", action="store_true", help="show what is due; call no API, write only the schema and seeds")
    args = ap.parse_args()
    con = db.connect()
    try:
        db.seed(con)
    except config_tables.ConfigError as e:
        raise SystemExit(f"Nothing loaded, the configuration folder has problems:\n{e}")
    write_coverage(con)
    enabled = config_tables.scheduler_enabled(con)
    if not args.dry_run:
        heartbeat(con, enabled)
    paused = not (enabled or args.force or args.dry_run)
    with tick_lock() as got:
        if not got:
            print("Another tick is running; exiting.")
            return
        if paused:
            print("Paused (start the pipeline on the dashboard's Pipeline page): no collection or queue work.")
            analyse.load_definitions(con)
        if paused:
            if reading.remap_due(con) or spend.due(con) or redo_requests.next_one(con, past.FREE):
                con.commit()
                with logs.capture("tick") as log:
                    log.summary = while_paused(con)
            con.close()
            return
        if args.dry_run:
            print(f"Tick done: {tick(con, True)}")
            return
        with logs.capture("tick") as log:
            summary = tick(con, False)
            log.summary = summary
            print(f"Tick done: {summary}")
            if FAILED:
                raise SystemExit(f"Tasks that crashed: {', '.join(FAILED)} (tracebacks above).")
        con.close()


if __name__ == "__main__":
    main()
