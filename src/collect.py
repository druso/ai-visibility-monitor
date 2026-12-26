"""Collect by hand: send every active prompt to every engine through each provider, and store and read the replies.

Each provider with a key (Oxylabs, Bright Data; config.PROVIDERS) gets a new collection of its own, `manual`, dated now:
on a scheduled day both are made and both count. Opening it ends what the provider's earlier collection still had to
send (said first). All providers are sent first and then polled together.

    python src/collect.py                       # a new collection
    python src/collect.py --provider brightdata # only this provider
    python src/collect.py --prompts 1,13        # only these prompt numbers (for testing)
    python src/collect.py --dry-run             # show how many questions and their cost, call nothing
    python src/collect.py --resume              # send and poll what is under way, without a new collection

It polls for up to 4 h, or until the next scheduled collection of a running pipeline is due, and sends again what
fails, up to config.MAX_ATTEMPTS times. What is left then, a later tick or --resume goes on with: the steps are the
tick's (collection/replies.py).

Only one at a time with the tick (storage/lock.py): while a tick runs, collect.py exits.
"""
import argparse
from datetime import datetime, timezone

import config
from collection import reading, redirects, replies
from extraction.store import write_coverage
from storage import config_tables, db, logs, schedule
from storage.lock import tick_lock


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
    reading.read_received(con)
    if not args.resume:
        opened = replies.open_collections(con, providers, "manual", replies.now(), _numbers(args.prompts))
        con.commit()
        if not opened:
            return
    replies.collect(con, [p for p in providers if replies.authorize(p)], _room(con))
    redirects.resolve(con)
    replies.end(con)
    con.commit()
    if n := reading.not_read(con):
        raise SystemExit(f"{n} stored replies met an error while they were read (tracebacks above): the next tick, or "
                         "--resume, reads them again.")


def _room(con):
    """How many seconds to poll for: collect.py holds the ticks' lock, so it ends when a running pipeline's next
    collection is due, and the tick that opens it goes on with what is left."""
    if not config_tables.scheduler_enabled(con):
        return replies.POLL_TIMEOUT_S
    now = datetime.now(timezone.utc)
    turns = schedule.turns(con, [p for p in config.PROVIDERS if replies.authorize(p)], now)
    if not turns or any(t.due for t in turns.values()):
        return 0
    return min(replies.POLL_TIMEOUT_S, max(0, (schedule.ends_wait(turns) - now).total_seconds()))


def _numbers(prompts):
    return {int(n) for n in prompts.split(",")} if prompts else None


if __name__ == "__main__":
    with logs.capture("collect"):   # the whole output, kept in the database (storage/logs.py)
        main()
