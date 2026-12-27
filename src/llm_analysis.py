"""LLM analyses through Azure OpenAI, as job-queue tasks `analyse_answer` and `analyse_page` (tasks/analyse.py).
Each analysis is a folder of analyses/ (analysis.yaml, prompt.md, schema.json; templates/analysis/README.md), runs on
the answers and cited pages its trigger selects, for the prompts that have it switched on (from the day it was
switched on), and stores its replies in analysis_results / analysis_fields. docs/llm_analysis.md.

tick.py works these tasks every 15 minutes: batch analyses as Azure batches (up to 24 h, each tick carries on from the
last), sync-only analyses (`models` with only `sync`) through a pool of parallel calls. By hand:

    python src/llm_analysis.py                    # load definitions, queue new items, poll batches, submit queued
                                                  # jobs, run the sync analyses' jobs
    python src/llm_analysis.py --sync --limit 5   # run 5 jobs now through the sync models (tests, small backfills)
    python src/llm_analysis.py --sync --workers 1 # ... one request at a time (default: config.LLM_SYNC)
    python src/llm_analysis.py --dry-run          # count what would be queued, call nothing
    python src/llm_analysis.py --status           # job counts, tokens, open batches, failures
    python src/llm_analysis.py --list             # analyses, versions, prompts switched on, results
    python src/llm_analysis.py --reanalyse        # also queue items analysed by an older version

    python src/llm_analysis.py --analysis my_analysis --item 3087    # one sync request on answer 3087, printed,
    python src/llm_analysis.py --analysis my_analysis --item p1120   # ... or on page text 1120; not stored
    python src/llm_analysis.py --analysis my_analysis --switch on --prompts 1-25,48   # from today on
    python src/llm_analysis.py --analysis my_analysis --switch off --prompts all
    python src/llm_analysis.py --analysis my_analysis --backfill --from 2026-10-22 [--to ...] [--prompts ...]
                                                  # queue earlier items with no result of the current version: new,
                                                  # failed, older version (default: the prompts switched on), then work
    python src/llm_analysis.py --analysis my_analysis --backfill --request [--from ...] [--prompts ...]
                                                  # only store the request: the next tick queues and works it

    python src/llm_analysis.py --retry [--analysis my_analysis] [--dry-run]   # queue the failed jobs again
    python src/llm_analysis.py --retry my_analysis:3087:0f3a9c... [...]      # these job keys, failed or done

    python src/llm_analysis.py --eval my_analysis               # the eval cases (config/analyses/my_analysis/eval/), 3 runs
    python src/llm_analysis.py --eval my_analysis --variant config/analyses/my_analysis --variant <draft folder> \
                               [--runs 3] [--cases p2-,p7-] [--model gpt-4.1-mini-global-standard]
                                                  # variants side by side; no database; report in data/eval/
    python src/llm_analysis.py --eval my_analysis --publish data/eval/my_analysis/<time>
                                                  # that run's pass rates become the dashboard's (logged)
    python src/llm_analysis.py --eval my_analysis --publish data/eval/my_analysis/<time> --analysis my_analysis_v2
                                                  # the same for an analysis scored as a variant on my_analysis's cases

Without AZURE_OPENAI_ENDPOINT and AZURE_API_KEY it only queues jobs. Rules and default models: config.TASKS; request
parameters per model family: config.LLM_MODELS.
"""
import argparse
import json
import os
import sys

import config
import jobqueue
from storage import config_tables, db, false_matches, logs, retries, spend
import tasks  # noqa: F401  (registers the queue tasks)
from connectors import azure_openai
from llm import definitions
from tasks import analyse, evaluate, llm

TASKS = list(analyse.ITEM_TASKS.values())


def print_status(con):
    marks = ",".join("?" * len(TASKS))
    for r in con.execute("SELECT task, status, COUNT(*) n, SUM(input_tokens) i, SUM(output_tokens) o FROM jobs "
                         f"WHERE task IN ({marks}) GROUP BY 1, 2 ORDER BY 1, 2", TASKS):
        print(f"[{r['task']}] {r['status']}: {r['n']} jobs, {r['i']:,} input / {r['o']:,} output tokens")
    for name in TASKS:
        n = con.execute("SELECT COUNT(DISTINCT external_id) FROM jobs WHERE task = ? AND status = 'waiting'",
                        (name,)).fetchone()[0]
        print(f"[{name}] {n} open batches")
    limit = config.LLM_MONTHLY_LIMIT_USD
    print(f"Azure this month: ${spend.jobs_this_month(con, llm=True):.2f}, "
          + (f"limit ${limit:.2f}" if limit is not None else "no limit set") + " (llm_monthly_limit_usd)")
    for (model,) in con.execute("SELECT DISTINCT model FROM llm_batches ORDER BY 1").fetchall():
        print(f"[{model}] ~{llm.enqueued(con, model):,} of {azure_openai.enqueued_limit(model):,} enqueued tokens "
              f"in open batches (config.LLM_BATCH)")
    for r in con.execute(f"SELECT task, last_error, COUNT(*) n FROM jobs WHERE status = 'failed' AND task IN ({marks}) "
                         "GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 5", TASKS):
        print(f"[{r['task']}] failed x{r['n']}: {r['last_error'][:200]}")


def print_list(con):
    current = {(r["name"], r["version"]) for r in con.execute("SELECT name, version FROM current_analyses")}
    for r in con.execute("SELECT name, version, created_at, config FROM analyses ORDER BY name, current_since").fetchall():
        now = (r["name"], r["version"]) in current
        cfg = json.loads(r["config"])
        n = con.execute("SELECT COUNT(*) FROM prompt_analyses WHERE analysis = ?", (r["name"],)).fetchone()[0]
        res = ", ".join(f"{s} {c}" for s, c in con.execute(
            "SELECT status, COUNT(*) FROM analysis_results WHERE analysis = ? AND version = ? GROUP BY 1 ORDER BY 1",
            (r["name"], r["version"]))) or "no results"
        print(f"{r['name']} {r['version']}{' (current)' if now else ''}, {r['created_at']}: "
              f"{', '.join(cfg['applies_to'])}; trigger {cfg['trigger']}"
              + (f", stopper {cfg['stopper']}" if cfg.get("stopper") else "")
              + (f"; switched on for {n} prompts" if now else "") + f"; {res}")
    known = {r[0] for r in con.execute("SELECT name FROM analyses")}
    for name, n in con.execute("SELECT analysis, COUNT(*) FROM prompt_analyses GROUP BY 1"):
        if name not in known:
            print(f"Warning: {n} prompts have `{name}` switched on, but there is no such analysis.")


def prompt_ids(con, spec):
    """Prompt ids from `all` or numbers and ranges (`1-25,48`), by prompts.number; active prompts only."""
    rows = con.execute("SELECT id, number FROM prompts WHERE active = 1").fetchall()
    if spec == "all":
        return [r["id"] for r in rows]
    wanted = set()
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        wanted |= set(range(int(a), int(b or a) + 1))
    by_number = {r["number"]: r["id"] for r in rows}
    if missing := sorted(wanted - set(by_number)):
        raise SystemExit(f"No active prompts numbered {missing}.")
    return [by_number[n] for n in sorted(wanted)]


def retry(con, d, keys, editor, dry_run):
    """Queue failed jobs of the current versions again (of analysis `d`, or all); with `keys`, those jobs, failed or
    done. Only queues."""
    jobs = retries.llm_jobs(con, ("failed", "done") if keys else ("failed",))
    jobs = [j for j in jobs if (not keys or j["key"] in keys) and (not d or j["analysis"] == d["name"])]
    for j in jobs:
        print(f"[{j['task']}] {j['key']} ({j['status']}): {(j['reason'] or '')[:200]}")
    for key in sorted(set(keys) - {j["key"] for j in jobs}):
        print(f"Not queued: {key} (no failed or done job of the current version for this item as it is now).")
    if dry_run:
        return print(f"{len(jobs)} jobs would be queued again.")
    n = retries.retry_jobs(con, editor, [j["id"] for j in jobs])
    print(f"{n} jobs queued again: the next tick works them (or `python src/llm_analysis.py`).")


def backfill(con, d, args):
    """Queue an analysis's earlier items, or with --request only store the request for the tick. Returns False when
    there is nothing for this run to work."""
    ids = prompt_ids(con, args.prompts) if args.prompts else None
    preview = args.dry_run or args.request
    counts = analyse.backfill(con, d, args.date_from, args.date_to, ids, preview)
    for task, n in counts.items():
        print(f"[{task}] Backfill of {d['name']}: {analyse.kinds(n)} items"
              f"{' would be' if preview else ''} queued.")
    if args.dry_run:
        con.rollback()
        return False
    if args.request:
        rid = config_tables.request_backfill(con, args.editor, d["name"], ids, args.date_from)
        print(f"Backfill #{rid} requested: the next tick queues and works it.")
        return False
    total = {kind: sum(n[kind] for n in counts.values()) for kind in analyse.BACKFILL_KINDS}
    config_tables.log(con, args.editor, "analysis_backfills", "cli", None,
                      {"analysis": d["name"], "prompt_ids": ids, "date_from": args.date_from,
                       "date_to": args.date_to, "queued": total})
    con.commit()
    return True


def one_item(con, d, item):
    """One sync request on an answer (`3087`, `a3087`) or page text (`p1120`); the reply printed, not stored."""
    item_type, item_id = ("page", int(item[1:])) if item.startswith("p") else ("answer", int(item.lstrip("a")))
    if item_type not in d["config"]["applies_to"]:
        raise SystemExit(f"{d['name']} does not apply to {item_type}s.")
    req = analyse.build_request(con, d, item_type, item_id)
    cl = azure_openai.client()
    if cl is None:
        raise SystemExit("Not configured.")
    model = req["models"]["sync"][0]
    print(f"{d['name']} {d['version']} on {item_type} {item_id} ({model}); brands found: "
          f"{req['context']['brands_found']}\n--- message ---\n{req['user'][:1500]}\n---")
    con.commit()   # no transaction during the call
    completion = llm.call(cl, req, model)
    usage = completion.get("usage") or {}
    try:
        data = llm.parse_reply(completion, req, lambda x: analyse.check(con, None, x, req))
        print(json.dumps(data, ensure_ascii=False, indent=1))
        print(f"Status if stored: {false_matches.status(con, item_type, item_id, d['config'])}")
    except llm.Rejected as e:
        print(f"Rejected: {e}\n{e.reply}")
    except llm.Filtered as e:
        print(f"Filtered: {e}")
    print(f"Tokens: {usage.get('prompt_tokens')} input, {usage.get('completion_tokens')} output.")


def run_eval(args):
    if args.publish:
        con = db.connect()
        try:
            value = evaluate.publish(con, args.eval, args.publish, args.editor, args.analysis)
        except (ValueError, OSError) as e:
            sys.exit(f"Publish: {e}")
        finally:
            con.close()
        return print(f"Published eval.{args.analysis or args.eval} for version {value['version']} ({db.location()}): "
                     + ", ".join(f"{k} {v:.0%}" for k, v in value["fields"].items() if "." not in k))
    cl = azure_openai.client()
    if cl is None:
        sys.exit(1)
    only = [c.strip() for c in args.cases.split(",")] if args.cases else None
    try:
        md, out = evaluate.run(cl, args.eval, args.variant, runs=args.runs, only=only, model=args.model)
    except (ValueError, definitions.DefinitionError) as e:
        sys.exit(f"Eval: {e}")
    print(md)
    print(f"Results and report: {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sync", action="store_true", help="run queued jobs now through the sync models")
    ap.add_argument("--limit", type=int, help="at most this many jobs per task in this run")
    ap.add_argument("--workers", type=int, help="sync requests in parallel (default: config.LLM_SYNC for the model)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--status", action="store_true", help="print job counts and exit")
    ap.add_argument("--list", action="store_true", help="print the analyses and exit")
    ap.add_argument("--reanalyse", action="store_true", help="also queue items analysed by an older version")
    ap.add_argument("--analysis", help="the analysis for --item, --switch and --backfill; with --publish, the "
                                         "analysis to publish for when it is not --eval's")
    ap.add_argument("--item", help="answer id (3087) or page text id (p1120): one sync request, printed")
    ap.add_argument("--switch", choices=["on", "off"], help="switch the analysis on (from today) or off for --prompts")
    ap.add_argument("--backfill", action="store_true",
                    help="queue earlier items of the analysis with no result of its current version")
    ap.add_argument("--request", action="store_true", help="backfill: only store the request, for the tick")
    ap.add_argument("--retry", nargs="*", metavar="JOB_KEY",
                    help="queue failed jobs again (--analysis: its own); with job keys, those, failed or done")
    ap.add_argument("--prompts", help="`all` or prompt numbers and ranges, e.g. 1-25,48")
    ap.add_argument("--from", dest="date_from", help="backfill: collected on or after this date (YYYY-MM-DD)")
    ap.add_argument("--to", dest="date_to", help="backfill: collected on or before this date")
    ap.add_argument("--eval", metavar="ANALYSIS", help="run the analysis's eval cases (no database)")
    ap.add_argument("--variant", action="append", help="eval: a prompt folder to score (repeat to compare; "
                                                       "default: the analysis's own folder)")
    ap.add_argument("--runs", type=int, default=3, help="eval: runs per case (default 3)")
    ap.add_argument("--cases", help="eval: only the cases whose id starts with one of these, e.g. p2-,p7-")
    ap.add_argument("--model", help="eval: send every attempt to this deployment instead of the analysis's models")
    ap.add_argument("--publish", metavar="RUN_DIR", help="eval: publish this run (data/eval/<analysis>/<time>/) as "
                                                        "the analysis's evaluation in the database (the dashboard's "
                                                        "pass rates); runs nothing")
    ap.add_argument("--editor", default=os.environ.get("USER") or "cli",
                    help="publish, switch, backfill, retry: name for the change log")
    args = ap.parse_args()
    if args.eval:
        return run_eval(args)
    if args.request and not args.backfill:
        sys.exit("--request goes with --backfill.")
    if args.request and args.date_to:
        sys.exit("--request can't take --to: a stored request has no end date.")

    con = db.connect()
    try:
        loaded = analyse.sync_definitions(con)
    except definitions.DefinitionError as e:
        sys.exit(f"Bad analysis: {e}")
    if new := [n for n, s in loaded.items() if s == "new"]:
        print(f"New analysis versions loaded: {', '.join(new)}.")
    if args.status:
        return print_status(con)
    if args.list:
        return print_list(con)
    d = None
    if args.analysis:
        d = analyse.definition(con, args.analysis)
        if d is None:
            sys.exit(f"No analysis {args.analysis}: --list shows them.")
    elif args.item or args.switch or args.backfill:
        sys.exit("--item, --switch and --backfill need --analysis.")
    if args.retry is not None:
        return retry(con, d, args.retry, args.editor, args.dry_run)
    if args.item:
        return one_item(con, d, args.item)
    if args.switch:
        if not args.prompts:
            sys.exit("--switch needs --prompts (`all` or numbers, e.g. 1-25,48).")
        n = config_tables.switch_analysis(con, args.editor, d["name"], prompt_ids(con, args.prompts),
                                          args.switch == "on")
        return print(f"{d['name']} switched {args.switch} for {n} prompts" + (" from today." if args.switch == "on" else "."))

    if not args.dry_run:
        spend.fill(con)   # the monthly limit reads every LLM job's cost
    if args.backfill and not backfill(con, d, args):
        return
    for item_type, name in analyse.ITEM_TASKS.items():
        if args.backfill:
            if item_type not in d["config"]["applies_to"]:
                continue
        else:
            n = jobqueue.sweep(con, name, reanalyse=args.reanalyse or None, dry_run=args.dry_run)
            print(f"[{name}] {n} new items{' would be' if args.dry_run else ''} queued.")
        if not args.dry_run:
            counts = jobqueue.work(con, name, mode="sync" if args.sync else None, limit=args.limit,
                                   workers=args.workers)
            print(f"[{name}] " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing to do"))
            waiting, until = jobqueue.waiting_retries(con, name)
            if waiting:
                print(f"[{name}] {waiting} jobs wait for their next try, the last until {until[:16]} UTC: a later run "
                      f"or tick takes them.")


if __name__ == "__main__":
    with logs.capture("llm_analysis"):   # the whole output, kept in the database (storage/logs.py)
        main()
