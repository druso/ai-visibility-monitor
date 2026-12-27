"""LLM analyses through Azure OpenAI, as job-queue tasks `analyse_answer` and `analyse_page` (tasks/analyse.py).
Each analysis is a folder of analyses/ (analysis.yaml, prompt.md, schema.json; templates/analysis/README.md), runs on
the answers and cited pages its trigger selects, for the prompts that have it switched on, and stores its replies in
outputs / analysis_fields. docs/llm_analysis.md.

tick.py works these tasks every 15 minutes: batch analyses as Azure batches (up to 24 h, each tick carries on from the
last), sync-only analyses (`models` with only `sync`) through a pool of parallel calls. By hand:

    python src/llm_analysis.py                    # load definitions, queue new items, poll batches, submit queued
                                                  # jobs, run the sync analyses' jobs
    python src/llm_analysis.py --sync --limit 5   # run 5 jobs now through the sync models (tests)
    python src/llm_analysis.py --sync --workers 1 # ... one request at a time (default: config.LLM_SYNC)
    python src/llm_analysis.py --dry-run          # count what would be queued, call nothing
    python src/llm_analysis.py --status           # job counts, tokens, open batches, failures
    python src/llm_analysis.py --list             # analyses, versions, prompts switched on, how far their marks are

    python src/llm_analysis.py --analysis my_analysis --item 3087    # one sync request on answer 3087, printed,
    python src/llm_analysis.py --analysis my_analysis --item p1120   # ... or on page text 1120; not stored
    python src/llm_analysis.py --analysis my_analysis --switch on --prompts 1-25,48   # what is collected from now on
    python src/llm_analysis.py --analysis my_analysis --switch off --prompts all
    python src/llm_analysis.py --analysis my_analysis --pin 3087 --version 1a2b3c4d5e   # this version's output counts
    python src/llm_analysis.py --analysis my_analysis --unpin p1120   # ... again that of the version made current last

    python src/llm_analysis.py --retry [--analysis my_analysis] [--dry-run]   # queue the failed jobs again
    python src/llm_analysis.py --retry 5127 [...]                             # the jobs of these marks, failed or done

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
from storage import config_tables, db, logs, marks, retries, spend
import tasks  # noqa: F401  (registers the queue tasks)
from connectors import azure_openai
from llm import definitions
from tasks import analyse, evaluate, llm

TASKS = list(analyse.ITEM_TASKS.values())


def print_status(con):
    names = ",".join("?" * len(TASKS))
    for r in con.execute("SELECT task, status, COUNT(*) n, SUM(input_tokens) i, SUM(output_tokens) o FROM jobs "
                         f"WHERE task IN ({names}) GROUP BY 1, 2 ORDER BY 1, 2", TASKS):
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
    for r in con.execute(f"SELECT task, last_error, COUNT(*) n FROM jobs WHERE status = 'failed' AND task IN ({names}) "
                         "GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 5", TASKS):
        print(f"[{r['task']}] failed x{r['n']}: {r['last_error'][:200]}")


def print_list(con):
    current = {(r["name"], r["version"]) for r in con.execute("SELECT name, version FROM current_analyses")}
    for r in con.execute("SELECT name, version, created_at, config FROM analyses ORDER BY name, current_since").fetchall():
        now = (r["name"], r["version"]) in current
        cfg = json.loads(r["config"])
        n = con.execute("SELECT COUNT(*) FROM prompt_analyses WHERE analysis = ?", (r["name"],)).fetchone()[0]
        res = ", ".join(f"{s} {c}" for s, c in con.execute(
            "SELECT state, COUNT(*) FROM mark_states WHERE analysis = ? AND wanted_version = ? GROUP BY 1 ORDER BY 1",
            (r["name"], r["version"]))) or "no record wants it"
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
    """Queue failed jobs again (of analysis `d`, or all); with `keys`, those of these marks, failed or done. Only
    queues."""
    jobs = retries.llm_jobs(con, ("failed", "done") if keys else ("failed",))
    jobs = [j for j in jobs if (not keys or j["key"] in keys) and (not d or j["analysis"] == d["name"])]
    for j in jobs:
        print(f"[{j['task']}] {j['key']} ({j['status']}): {(j['reason'] or '')[:200]}")
    for key in sorted(set(keys) - {j["key"] for j in jobs}):
        print(f"Not queued: {key} (no mark still needed whose job, in the version it wants, failed or is done).")
    if dry_run:
        return print(f"{len(jobs)} jobs would be queued again.")
    n = retries.retry_jobs(con, editor, [j["id"] for j in jobs])
    print(f"{n} jobs queued again: the next tick works them (or `python src/llm_analysis.py`).")


def parse_item(item):
    """(item type, id) of an answer (`3087`, `a3087`) or a page text (`p1120`)."""
    return ("page", int(item[1:])) if item.startswith("p") else ("answer", int(item.lstrip("a")))


def pin(con, d, item, version, editor):
    """Set by hand which version's output counts for an item; version None: no longer."""
    try:
        changed = marks.pin(con, editor, d["name"], *parse_item(item), version)
    except config_tables.ConfigError as e:
        raise SystemExit(f"Nothing changed: {e}.") from None
    print(f"{d['name']} on {item}: " + ("nothing to change." if not changed else f"version {version} counts." if version
                                        else "the version made current last counts."))


def one_item(con, d, item):
    """One sync request on an item (parse_item()); the reply printed, not stored."""
    item_type, item_id = parse_item(item)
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
    ap.add_argument("--analysis", help="the analysis for --item, --switch, --pin and --unpin; with --publish, the "
                                         "analysis to publish for when it is not --eval's")
    ap.add_argument("--item", help="answer id (3087) or page text id (p1120): one sync request, printed")
    ap.add_argument("--switch", choices=["on", "off"], help="switch the analysis on or off for --prompts, for "
                                                               "what is collected from now on")
    ap.add_argument("--pin", metavar="ITEM", help="make the output of --version the one that counts for this item (as "
                                                  "--item), whatever version is current")
    ap.add_argument("--unpin", metavar="ITEM", help="let the version made current last count again for this item")
    ap.add_argument("--version", help="the version for --pin (--list shows them)")
    ap.add_argument("--retry", nargs="*", metavar="JOB_KEY",
                    help="queue failed jobs again (--analysis: its own); with job keys (mark ids), those, failed or "
                         "done")
    ap.add_argument("--prompts", help="`all` or prompt numbers and ranges, e.g. 1-25,48")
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
                    help="publish, switch, pin, retry: name for the change log")
    args = ap.parse_args()
    if args.eval:
        return run_eval(args)
    if bool(args.pin) != bool(args.version):
        sys.exit("--pin and --version go together.")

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
    elif args.item or args.switch or args.pin or args.unpin:
        sys.exit("--item, --switch, --pin and --unpin need --analysis.")
    if args.retry is not None:
        return retry(con, d, args.retry, args.editor, args.dry_run)
    if args.item:
        return one_item(con, d, args.item)
    if args.pin or args.unpin:
        return pin(con, d, args.pin or args.unpin, args.version, args.editor)
    if args.switch:
        if not args.prompts:
            sys.exit("--switch needs --prompts (`all` or numbers, e.g. 1-25,48).")
        n = config_tables.switch_analysis(con, args.editor, d["name"], prompt_ids(con, args.prompts),
                                          args.switch == "on")
        return print(f"{d['name']} switched {args.switch} for {n} prompts, for what is collected from now on.")

    if not args.dry_run:
        spend.fill(con)   # the monthly limit reads every LLM job's cost
    for name in TASKS:
        n = jobqueue.sweep(con, name, dry_run=args.dry_run)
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
