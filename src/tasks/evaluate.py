"""Run an analysis's test cases: each case's request sent as production sends it (tasks/llm.py: request
body, sync call, reply checks), with the same retry (the reason fed back, the next model, up to MAX_ATTEMPTS), and
scored by llm/evaluate.py. The cases and the current version are the database's; results and the report go to a folder.
"""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import openai

import config
from connectors import azure_openai
from llm import checks, definitions, evaluate
from storage import config_tables
from tasks import analyse, llm

MAX_ATTEMPTS = 3   # as the analyse tasks (config.TASKS max_attempts)
WORKERS = 4        # the sync deployment's tokens-per-minute limit: 8 at a time hits HTTP 429
RATE_WAITS = (20, 40, 60, 90, 120)   # seconds to wait after a rate-limit refusal; it uses no attempt


def call(cl, req, model, last_error, out):
    """llm.call, waiting out rate-limit refusals (counted in out['rate_waits']); other errors raise."""
    for wait in (*RATE_WAITS, None):
        try:
            return llm.call(cl, req, model, last_error)
        except (azure_openai.RequestFailed, openai.APIError) as e:
            if wait is None or not llm.rate_limited(e):
                raise
            out["rate_waits"] += 1
            time.sleep(wait)


def run_case(cl, req, models):
    """One case through up to MAX_ATTEMPTS sync calls. Returns the outcome: data (the accepted reply or None),
    first_ok, first_error, attempts, model, tokens, seconds, nul (a NUL was repaired), errors."""
    out = {"data": None, "first_ok": False, "first_error": None, "attempts": 0, "input_tokens": 0,
           "output_tokens": 0, "nul": False, "errors": [], "model": models[0], "rate_waits": 0}
    last_error, t0 = None, time.monotonic()
    check = lambda data: checks.check_quotes(data, req["quote_fields"], req["context"]["content"])
    for attempt in range(1, MAX_ATTEMPTS + 1):
        model = llm.model_for(models, attempt)
        out["attempts"], out["model"] = attempt, model
        try:
            completion = call(cl, req, model, last_error, out)
        except (azure_openai.RequestFailed, openai.APIError) as e:
            last_error = str(e)
            if isinstance(e, llm.Filtered):
                out["errors"].append(last_error)
                out["first_error"] = out["first_error"] or last_error
                break
            out["errors"].append(last_error)
            if attempt == 1:
                out["first_error"] = last_error
            continue
        usage = completion.get("usage") or {}
        out["input_tokens"] += usage.get("prompt_tokens") or 0
        out["output_tokens"] += usage.get("completion_tokens") or 0
        raw = completion["choices"][0]["message"].get("content") or ""
        out["nul"] |= "\\u0000" in raw
        try:
            out["data"] = llm.parse_reply(completion, req, check)
            out["first_ok"] = attempt == 1
            break
        except llm.Filtered as e:   # as production: not sent again
            out["errors"].append(str(e))
            if attempt == 1:
                out["first_error"] = str(e)
            break
        except llm.Rejected as e:
            last_error = str(e)
            out["errors"].append(last_error)
            out["reply"] = e.reply
            if attempt == 1:
                out["first_error"] = last_error
    out["seconds"] = round(time.monotonic() - t0, 1)
    return out


def run(cl, con, analysis, variants, runs=3, only=None, model=None, out_dir=None, workers=WORKERS, log=print):
    """Run the test cases of an analysis against each variant folder (default: its current version), `runs` times. An
    expectation no variant can express raises ValueError before anything is sent (llm.evaluate.check()). Returns (report
    markdown, output folder)."""
    cases, current = config_tables.eval_cases(con, analysis, only), analyse.definition(con, analysis)
    con.commit()   # no transaction during the calls
    if not cases:
        raise ValueError(f"the database has no test cases of {analysis}" + (f" matching {only}" if only else ""))
    if not (variants or current):
        raise ValueError(f"the database has no analysis {analysis}")
    folders = [Path(v) for v in variants or []]
    names = _names(folders) or [analysis]
    loaded = {name: definitions.load(folder) for name, folder in zip(names, folders)} or {analysis: current}
    schemas = {name: d["schema"] for name, d in loaded.items()}
    if never := evaluate.check(cases, schemas):   # before any request, and before a folder is made
        log(f"n/a in every variant (no such key or value in their schemas): {'; '.join(never)}")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(out_dir or config.DATA_DIR / "eval" / analysis / stamp)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    with open(out_dir / "results.jsonl", "w", encoding="utf-8") as fh:
        for name, d in loaded.items():
            jobs = []
            for case in cases:
                req = evaluate.build_request(d, case)
                models = [model] if model else definitions.models(d, case["item_type"], sync=True)
                jobs += [(case, req, models, r) for r in range(1, runs + 1)]
            log(f"[{name}] {len(cases)} cases × {runs} runs = {len(jobs)} requests ({d['version']})")
            with ThreadPoolExecutor(workers) as pool:
                outcomes = list(pool.map(lambda j: run_case(cl, j[1], j[2]), jobs))
            for (case, req, models, r), outcome in zip(jobs, outcomes):
                rows = evaluate.score(case, outcome, d["schema"], req["quote_fields"])
                res = {"variant": name, "version": d["version"], "case": case["id"], "problem": case["problem"],
                       "run": r, "outcome": outcome, "rows": rows}
                results.append(res)
                fh.write(evaluate.to_json(res) + "\n")
            failed = sum(1 for (_, _, _, _), o in zip(jobs, outcomes) if o["data"] is None)
            log(f"[{name}] done" + (f"; {failed} without a valid reply" if failed else ""))
    md = evaluate.report(cases, results, f"Eval of {analysis}: {', '.join(names)} ({stamp})", schemas)
    (out_dir / "report.md").write_text(md, encoding="utf-8")
    (out_dir / "variants.json").write_text(json.dumps({n: d["version"] for n, d in loaded.items()} | dict(zip(names, map(str, folders))),
                                                       indent=1))
    return md, out_dir


def publish(con, analysis, run_dir, editor, target=None):
    """Make an eval run the published evaluation of `target` (default: `analysis`, whose cases the run used): setting
    `eval.<target>`, logged; the pass rate per field of the run's variant that is target's current version. An
    analysis without cases of its own (e.g. the same prompt on another model) is scored as a variant on another's cases and published
    from that run. Returns the setting's value."""
    cases_of, analysis = analysis, target or analysis
    run_dir = Path(run_dir)
    results = [json.loads(line) for line in (run_dir / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    row = con.execute("SELECT version, schema FROM current_analyses WHERE name = ?", (analysis,)).fetchone()
    if not row:
        raise ValueError(f"no current version of {analysis} in the database")
    mine = [r for r in results if r["version"] == row[0]]
    if not mine:
        raise ValueError(f"the run has no variant at {analysis}'s current version {row[0]} "
                         f"(it has {sorted({r['version'] for r in results})})")
    cases = config_tables.eval_cases(con, cases_of)
    schemas = {r["variant"]: json.loads(row[1]) for r in mine}
    s = next(iter(evaluate.summarise(cases, mine, schemas).values()))
    value = {"version": row[0], "date": run_dir.name, "model": ", ".join(sorted(s["models"])),
             "cases": s["cases"], "runs": s["runs"], "case_pass": round(s["case_pass"], 3),
             "fields": {f: round(v, 3) for f, v in s["fields"].items()}}
    config_tables.set_setting(con, editor, f"eval.{analysis}", value)
    return value


def _names(folders):
    """A short, unique name per variant folder (its folder name; the parent's added when two clash)."""
    names = [f.name for f in folders]
    if len(set(names)) < len(names):
        names = [f"{f.parent.name}/{f.name}" for f in folders]
    return names
