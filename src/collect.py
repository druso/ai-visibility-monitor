"""Collection run: send every active prompt to every engine through each provider and store the answers.

Each provider (Oxylabs, Bright Data; see config.PROVIDERS) gets its own run per day. All providers are
submitted first and then polled together, so their answers are collected at about the same time.

    python src/collect.py                       # today's runs (resumes any that were interrupted)
    python src/collect.py --provider brightdata # only this provider
    python src/collect.py --dry-run             # show job count and cost, call nothing
    python src/collect.py --prompts 1,13        # only these prompt numbers (for testing)
    python src/collect.py --force               # allow a second run on the same day
    python src/collect.py --retry-failed        # resubmit the latest run's failed jobs; never starts a new run

--retry-failed works on each provider's most recent run, whatever its date, and gives each job at most
config.MAX_ATTEMPTS submissions in all.

By hand, collect.py submits and then polls for up to 4 h. tick.py uses the same steps (collection/runs.py: start(),
poll_pending()) but polls only a few minutes and leaves the rest to the next tick. Jobs still pending from earlier runs (a provider
job that outlived the poll window) are polled again on every run, so their answers are stored under the day they
were asked.

Only one at a time with the tick (storage/lock.py): while a tick runs, collect.py exits.

Budget: a provider is skipped if its estimated total spend in geo.db plus this run would exceed its budget.
A provider without a key in .env/the environment is skipped too.
"""
import argparse

import config
from collection import redirects, runs
from storage import db, logs
from storage.lock import tick_lock


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--provider", choices=list(config.PROVIDERS), help="only this provider (default: all)")
    ap.add_argument("--prompts", help="comma-separated prompt numbers, e.g. 1,13,32")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="start a new run even if today already has one")
    ap.add_argument("--retry-failed", action="store_true",
                    help="resubmit the latest run's failed jobs (no new run)")
    args = ap.parse_args()
    with tick_lock() as got:
        if not got:
            print("A tick is running: try again when it has finished (it would submit the same jobs).")
            return
        collect(args)


def collect(args):
    con = db.connect()
    n_new = db.seed(con)
    if n_new:
        print(f"Added {n_new} new prompts from {config.PROMPTS_FILE.name}.")

    run_ids = runs.start(con, args)
    if args.dry_run:
        return
    for run_id, provider in runs.pending_runs(con, [args.provider] if args.provider else list(config.PROVIDERS)).items():
        if run_id not in run_ids:
            print(f"[{provider}] Polling the pending jobs of earlier run {run_id}.")
            run_ids[run_id] = provider
    if not run_ids:
        return
    runs.poll_pending(con, run_ids)
    for run_id, provider in run_ids.items():
        runs.finish_run(con, run_id, provider)
    redirects.resolve(con)


if __name__ == "__main__":
    with logs.capture("collect"):   # the whole output, kept in the database (storage/logs.py)
        main()
