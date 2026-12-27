"""Collect by hand: send every active prompt to every engine through each provider, and store and read the replies.

Each provider with a key (Oxylabs, Bright Data; config.PROVIDERS) gets a new collection of its own, `manual`, dated now:
on a scheduled day both are made and both count. Opening it ends what the provider's earlier collection still had to
send (said first). All providers are sent first and then polled together.

    python src/collect.py                       # a new collection
    python src/collect.py --provider brightdata # only this provider
    python src/collect.py --prompts 1,13        # only these prompt numbers (for testing)
    python src/collect.py --dry-run             # show how many questions and their cost, call nothing
    python src/collect.py --resume              # send and poll what is under way, without a new collection

It polls for up to 4 h and sends again what fails, up to config.MAX_ATTEMPTS times, then looks up Google's redirects;
while the pipeline runs, all of it ends when the next scheduled collection is due. What is left then, a later tick or
--resume goes on with: the steps are the tick's (collection/replies.py).

Only one at a time with the tick (storage/lock.py): while a tick runs, collect.py exits.
"""
import argparse
import time
from datetime import datetime, timezone

import config
from collection import reading, redirects, replies
from extraction.store import write_coverage
from storage import config_tables, db, logs, schedule
from storage.lock import tick_lock
from tasks import analyse


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", choices=config.PROVIDERS, help="only this provider (default: all)")
    ap.add_argument("--prompts", help="comma-separated prompt numbers, e.g. 1,13,32")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--resume", action="store_true", help="work on what is under way; opens no collection")
    args = ap.parse_args()
    if args.resume and (args.prompts or args.dry_run):
        ap.error("--resume takes neither --prompts nor --dry-run: it opens no collection")
    with tick_lock() as got:
        if not got:
            print("A tick is running: try again when it has finished (it would send the same questions).")
            return
        con = db.connect()
        collect(con, args)
        con.close()


def collect(con, args):
    n_new = db.seed(con)
    if n_new:
        print(f"Added {n_new} new prompts from {config.PROMPTS_FILE.name}.")
    write_coverage(con)
    providers = [args.provider] if args.provider else config.PROVIDERS
    if args.dry_run:
        replies.open_collections(con, providers, "manual", replies.now(), _numbers(args.prompts), dry_run=True)
        return
    analyse.load_definitions(con)   # what is read below is marked for the versions that are current then
    reading.read_received(con)
    if not args.resume:
        opened = replies.open_collections(con, providers, "manual", replies.now(), _numbers(args.prompts))
        con.commit()
        if not opened:
            return
    until = _deadline(con)
    left = replies.POLL_TIMEOUT_S if until is None else max(0, until - time.time())
    replies.collect(con, [p for p in providers if replies.authorize(p)], min(replies.POLL_TIMEOUT_S, left))
    redirects.resolve(con, None if until is None else max(0, until - time.time()))
    replies.end(con)
    con.commit()
    if n := reading.not_read(con):
        raise SystemExit(f"{n} stored replies met an error while they were read (tracebacks above): the next tick, or "
                         "--resume, reads them again.")


def _deadline(con):
    """When to stop polling and looking up redirects, as a time.time(): collect.py holds the ticks' lock, so it ends when
    a running pipeline's next collection is due, and the tick that opens it goes on with what is left. None when no tick
    would open one: the pipeline is paused, or no provider has a key."""
    now = datetime.now(timezone.utc)
    turns = schedule.turns(con, [p for p in config.PROVIDERS if replies.authorize(p)], now)
    if not turns or not config_tables.scheduler_enabled(con):
        return None
    return (now if any(t.due for t in turns.values()) else schedule.ends_wait(turns)).timestamp()


def _numbers(prompts):
    return {int(n) for n in prompts.split(",")} if prompts else None


if __name__ == "__main__":
    with logs.capture("collect"):   # the whole output, kept in the database (storage/logs.py)
        main()
