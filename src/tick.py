"""One "tick" of the pipeline: collection, then the job queue. It starts, works and exits.

On Railway it runs as its own cron service, every 15 minutes (`python src/tick.py`); Railway skips a scheduled run while the
previous one is still going, so a tick must exit. Every tick first records a heartbeat (scheduler_state
`tick_heartbeat`: time, core version, commit, database, which keys it sees), which the dashboard's Pipeline page shows;
while the pipeline is paused (setting `scheduler`, started and paused on that page) it then only loads the analyses'
definitions. A running tick:
1. reads the replies stored and not read yet (a tick killed in between: collection/reading.py);
2. opens a collection (collection/replies.py, for every provider with a key) when its slot is due: the interval
   (setting `schedule`, Configuration › Schedule; default config.SCHEDULE) after the current slot, give or take
   SLACK, or at once if there has been none. The slot is kept in scheduler_state and moves forward by whole
   intervals (next_slot()), so late ticks and collections by hand don't shift the schedule; without a key none is
   opened, and the slot stays due for the next tick;
3. sends what is queued, for the first time or again, polls every reply under way for up to TICK["collect_poll_s"],
   and stores and reads those that are ready; later ticks get the rest;
4. looks up Google's redirects among the replies' sources for up to TICK["redirects_s"]; a reply is read once its own
   are done (collection/redirects.py). Then ends the collections with nothing left to wait for, and names, in its
   summary, each engine whose latest ended collection lost its sources or can't be read (storage/health.py);
5. rebuilds what is derived from the answers when a deploy changed a rule (collection/derived.py: mentions, light
   analyses), or when the configuration (brands, domain labels, declared types and words, active prompts:
   storage/config_tables.py) changed; reads stored pages again when the page-extraction rules changed
   (tasks/fetch_page.reextract(), for up to TICK["pages_reextract_s"], later ticks carry on); queues the backfills
   requested in the app. The rebuild runs while the pipeline is paused too (it calls nothing outside the database);
6. queues each task's new items and works the queue until TICK["time_budget_s"] is up (jobqueue.py); the LLM
   tasks come first, and their sync work (a pool of parallel calls) gets at most TICK["llm_sync_s"] each, so
   fetch_page keeps its share of the time;
7. while LLM batches are out on Azure or sync LLM jobs are queued, stays to keep them moving (drain_llm()): each
   round runs the sync jobs until the next batch check is due (TICK["llm_poll_s"]), then collects the finished
   batches and submits the next queued jobs, until nothing is waiting or can run or TICK["llm_drain_s"] is up. Azure's
   enqueued-token limit lets only ~200K tokens be in batches at once, and a batch takes minutes, so without this a
   run's batches went out one per tick; a week of sync work at ~500 prompts takes one or two ticks' drains.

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
from datetime import datetime, timedelta, timezone

import analysis
import config
import connectors
from collection import derived, reading, redirects, replies
from extraction.store import write_coverage
from storage import alerts, config_tables, db, health, logs, spend
from storage.lock import tick_lock
import jobqueue
import tasks  # noqa: F401  (registers the queue tasks)
from llm import definitions
from tasks import analyse, fetch_page

FAILED = []           # queue tasks that crashed in this tick (tick() carries on with the others)
SLACK = timedelta(minutes=10)   # a collection is due this much before its slot: ticks start a few seconds early or late


def last_collection(con):
    """The current collection slot (scheduler_state 'collect'), or None before the first scheduled collection."""
    row = con.execute("SELECT last_started FROM scheduler_state WHERE task = 'collect'").fetchone()
    return datetime.fromisoformat(row["last_started"]) if row else None


def is_due(slot, every, now):
    return slot is None or now >= slot + every - SLACK


def next_slot(slot, every, now):
    """The slot a collection opened at `now` stands for: the first one at once, then the original slot moved forward by
    whole intervals (the latest not after now + SLACK). A late tick doesn't move the weekday or hour; slots missed
    while paused are skipped, not caught up."""
    if slot is None:
        return now
    return slot + max(1, (now + SLACK - slot) // every) * every


def mark_collection(con, when):
    """Commits, with the collections opened for the slot."""
    con.execute("INSERT INTO scheduler_state (task, last_started) VALUES ('collect', ?) "
                "ON CONFLICT(task) DO UPDATE SET last_started = excluded.last_started",
                (when.isoformat(timespec="seconds"),))
    con.commit()


def load_definitions(con):
    """Load analyses/<name>/: a folder edited since the last deploy is a new version. Says which analyses in use are not
    what the folder holds. Queues nothing."""
    try:
        loaded = analyse.sync_definitions(con)
    except Exception as e:   # a bad folder, or a views.sql the database refuses: the tick has other work
        con.rollback()
        what = "" if isinstance(e, definitions.DefinitionError) else f"{type(e).__name__}: "
        print(f"Bad analysis, definitions not loaded (the previous ones stay in use): {what}{e}")
        return
    current = [r[0] for r in con.execute("SELECT name FROM analyses WHERE is_current = 1 ORDER BY name")]
    con.commit()
    differ = [f"{n} (its folder holds an earlier version)" for n, state in loaded.items() if state == "older"]
    differ += [f"{n} (no folder)" for n in current if n not in loaded]
    if differ:
        print(f"Analyses in use that differ from the configuration folder: {', '.join(differ)}.")


def tick(con, dry_run):
    FAILED.clear()
    deadline = time.time() + config.TICK["time_budget_s"]
    summary = []
    now = datetime.now(timezone.utc)
    if not dry_run and (n := spend.fill(con)):
        summary.append(f"costs added to {n} rows")

    if not dry_run and (read := reading.read_received(con)):
        summary.append("stored replies read (" + ", ".join(f"{k} {v}" for k, v in read.items()) + ")")

    slot = last_collection(con)
    every = timedelta(days=config_tables.collect_every_days(con))
    if is_due(slot, every, now):
        print(f"{now:%Y-%m-%d %H:%M} UTC: a collection is due.")
        slot = next_slot(slot, every, now)
        opened = replies.open_collections(con, config.PROVIDERS, "scheduled", slot.isoformat(timespec="seconds"),
                                          dry_run=dry_run)
        summary.append(f"collection opened ({', '.join(f'{p} {i}' for i, p in opened.items()) or 'none'})")
        if opened:
            mark_collection(con, slot)
        elif not dry_run:   # no key: the slot is used only once a collection stands for it
            print("No collection opened: it stays due; the next tick tries again.")
    else:
        print(f"Next collection: {slot + every:%Y-%m-%d %H:%M} UTC.")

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

    if not dry_run and derived.due(con):
        counts = derived.rebuild(con)   # a rule changed in a deploy: past data follows it (configuration too)
        summary.append("rebuilt (" + ", ".join(f"{k} {v}" for k, v in counts.items()) + ")")
    elif not dry_run and analysis.config_changed(con):
        counts = analysis.apply_config(con)   # brands, labels or prompts edited in the app
        summary.append("configuration applied (" + ", ".join(f"{k} {v}" for k, v in counts.items()) + ")")
    if not dry_run and fetch_page.reextract_due(con):
        # the page-extraction rules changed in a deploy: read stored pages again; later ticks do the rest
        counts = fetch_page.reextract(con, seconds=config.TICK["pages_reextract_s"])
        summary.append("pages re-extracted (" + ", ".join(f"{k} {v}" for k, v in counts.items()) + ")")

    if not dry_run:
        load_definitions(con)
    if backfills := analyse.run_backfills(con, dry_run=dry_run):
        summary.append("backfills " + ", ".join(f"#{k}: {analyse.kinds(v)} queued" for k, v in backfills.items()))
    for name in jobqueue.TASKS:
        # A task that crashes (a bug, a value the database refuses) must not stop the tasks after it: its work is
        # rolled back, the traceback printed, and the tick goes on; main() then ends the run as an error.
        try:
            n = jobqueue.sweep(con, name, dry_run=dry_run)
            print(f"[{name}] {n} new items{' would be' if dry_run else ''} queued.")
            if dry_run:
                continue
            counts = jobqueue.work(con, name, deadline=deadline,
                                   sync_s=config.TICK["llm_sync_s"] if name in analyse.ITEM_TASKS.values() else None)
        except Exception as e:
            con.rollback()
            traceback.print_exc()
            FAILED.append(name)
            summary.append(f"{name}: ERROR {type(e).__name__}: {str(e)[:200]}")
            continue
        line = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        print(f"[{name}] {line or 'nothing to do'}")
        summary.append(f"{name}: {n} queued" + (f", {line}" if line else ""))
    if not dry_run:
        drained = drain_llm(con, time.time() + config.TICK["llm_drain_s"])
        if drained:
            summary.append(drained)
        if rejected := alerts.rejected_keys(con):   # last: the queue work above meets Azure's
            summary.append(", ".join(f"{p} {v.get('reason', 'key rejected')} (since {v['since'][:16]})"
                                     for p, v in rejected.items()))
    return "; ".join(summary) or "nothing to do"


def waiting_batches(con, tasks):
    """How many jobs of these tasks are out in a batch (status `waiting`)."""
    marks = ",".join("?" * len(tasks))
    return con.execute(f"SELECT COUNT(*) FROM jobs WHERE task IN ({marks}) AND status = 'waiting'",
                       list(tasks)).fetchone()[0]


def queued_sync(con, tasks):
    """How many queued jobs of these tasks belong to a current version that runs sync."""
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
    """Step 7: while LLM batches are out or sync LLM jobs are queued, work the LLM tasks in rounds, up to `until` (a
    time.time()). A round with sync work runs it until the next batch check is due (TICK["llm_poll_s"] from the round's
    start), then polls and submits; a round with only batches out waits TICK["llm_poll_s"] first. After a round that
    moved no job on (WORKED) the next one waits too, or, with no batch out, the drain ends. Skips a task that failed
    earlier in this tick. Returns a summary line, or ''."""
    tasks = [t for t in analyse.ITEM_TASKS.values() if t in jobqueue.TASKS and t not in FAILED]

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
            load_definitions(con)
        if paused and not (derived.due(con) or spend.due(con) or fetch_page.reextract_due(con)):
            con.close()
            return
        if paused:   # a deploy changed a rule or a price: past data brought up to date, which spends nothing
            with logs.capture("rebuild"):
                print("Paused: bringing past data up to date after a code change.")
                print(f"Costs added to {spend.fill(con)} rows.")
                if derived.due(con):
                    counts = derived.rebuild(con)
                    print("Rebuilt: " + ", ".join(f"{k} {v}" for k, v in counts.items()) + ".")
                if fetch_page.reextract_due(con):
                    counts = fetch_page.reextract(con, seconds=config.TICK["pages_reextract_s"])
                    print("Pages re-extracted: " + ", ".join(f"{k} {v}" for k, v in counts.items()) + ".")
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
