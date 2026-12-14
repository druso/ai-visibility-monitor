"""Eval cases for an analysis: load them, build each case's request as production would, check a reply
against the case's expectations, and write the report. Pure: no database, no network (tasks/evaluate.py sends the
requests).

A case is an entry of analyses/<name>/eval/cases.yaml plus its text, cases/<id>.md (YAML front matter: item_type,
context, brands_found; then the text). Expectations (`expect`):

    prominence / sentiment: a value or a list of accepted values
    risks: {present: [...], absent: [...]}
    values: {<value>: positive | negative | none | not_none | not_negative | not_positive}
    false_matches: [names]          ([] = none)
    quotes: first_attempt           (every quote passes the quote check on the first reply)
    not_quoted: [phrases]           (no risk or value quote contains one, case and apostrophes folded)
    missed_brands: {present: [...], absent: [...]}   (folded; a listed name containing the name, or contained in
                                    it, counts as listed)

An expectation a variant can't express (a risk or value its schema lacks) is `n/a`, not a failure: that is how an
older prompt is scored on the cases written for a newer one.
"""
import json
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

import yaml

import config

from llm import checks, templates

STANCE_TESTS = {
    "positive": lambda s: s == "positive", "negative": lambda s: s == "negative", "none": lambda s: s == "none",
    "not_none": lambda s: s != "none", "not_negative": lambda s: s != "negative",
    "not_positive": lambda s: s != "positive",
}


# ---- Cases ------------------------------------------------------------------------------------------------------------

def load_cases(eval_dir, only=None):
    """The cases of an eval folder, each with `text`, `item_type`, `context`, `brands_found`. only: id prefixes."""
    eval_dir = Path(eval_dir)
    cases = yaml.safe_load((eval_dir / "cases.yaml").read_text(encoding="utf-8")) or []
    out = []
    for c in cases:
        if only and not any(c["id"].startswith(p) for p in only):
            continue
        raw = (eval_dir / "cases" / f"{c['id']}.md").read_text(encoding="utf-8")
        _, front, text = raw.split("---\n", 2)
        meta = yaml.safe_load(front)
        out.append({**c, "expect": c.get("expect") or {}, "text": text.strip(), "item_type": meta["item_type"],
                    "context": meta.get("context") or {}, "brands_found": meta.get("brands_found") or []})
    return out


def context(case):
    """The template variables of a case: its own, plus neutral defaults for the ones a case doesn't carry."""
    ctx = dict(case["context"])
    if case["item_type"] == "answer":
        ctx = {"question": "What would you recommend?", "engine": "answer", "provider": "eval",
               "run_date": "", **ctx}
    else:
        url = ctx.get("url", "https://example.com/")
        ctx = {"url": url, "title": "", "published": "no date", "domain": urlparse(url).netloc,
               "domain_type": "unclassified", **ctx}
    found = case["brands_found"]
    return {**ctx, "content": case["text"], "brands_found": ", ".join(found) or "none", "brands_found_list": found}


def build_request(d, case):
    """The request production would send for this text (tasks/analyse.build_request, from a case instead of an
    item)."""
    ctx = context(case)
    t = case["item_type"]
    return {"name": d["name"], "item_type": t, "context": ctx,
            "system": templates.fill_text(d["prompt"], ctx),
            "user": templates.fill_text(d["config"]["message"][t], ctx),
            "schema": templates.fill_schema(d["schema"], ctx),
            "quote_fields": d["config"].get("quote_fields") or []}


# ---- Expectations -------------------------------------------------------------------------------------------------

def vocabulary(schema):
    """The risks and values a variant's schema can express."""
    props = schema.get("properties", {})
    risks = props.get("risks", {}).get("items", {}).get("properties", {}).get("risk", {}).get("enum", [])
    values = list(props.get("values", {}).get("properties", {}))
    return {"risks": set(risks), "values": set(values)}


def _fold(s):
    return " ".join(str(s).lower().replace("’", "'").replace("‘", "'").split())


def quotes(data, quote_fields):
    return [q for path in quote_fields for _, q in checks.values_at(data, path) if isinstance(q, str) and q.strip()]


def score(case, outcome, vocab, quote_fields):
    """One row per expectation: {field, expect, ok (True / False / None = n/a), got}. outcome: {data (the accepted
    reply or None), first_ok (the first reply passed every check)}."""
    data, rows = outcome.get("data"), []

    def row(field, expect, ok, got):
        rows.append({"field": field, "expect": expect, "ok": ok, "got": got})

    for field, want in case["expect"].items():
        if field in ("prominence", "sentiment"):
            accepted = want if isinstance(want, list) else [want]
            got = data.get(field) if data else None
            row(field, "|".join(accepted), got in accepted if data else False, got)
        elif field == "risks":
            raised = {r.get("risk") for r in (data or {}).get("risks", [])}
            for kind, names in want.items():
                for name in names:
                    if name not in vocab["risks"]:
                        row(f"risks.{name}", kind, None, "n/a")
                    elif data is None:
                        row(f"risks.{name}", kind, False, "no reply")
                    else:
                        row(f"risks.{name}", kind, (name in raised) == (kind == "present"),
                            "raised" if name in raised else "not raised")
        elif field == "values":
            for name, test in want.items():
                if name not in vocab["values"]:
                    row(f"values.{name}", test, None, "n/a")
                    continue
                stance = ((data or {}).get("values", {}).get(name) or {}).get("stance")
                row(f"values.{name}", test, STANCE_TESTS[test](stance) if data else False, stance or "no reply")
        elif field == "false_matches":
            got = sorted((data or {}).get("false_matches", []))
            row(field, ", ".join(sorted(want)) or "none", got == sorted(want) if data else False,
                ", ".join(got) or "none")
        elif field == "quotes":
            row("quotes", want, bool(outcome.get("first_ok")),
                "first reply passed" if outcome.get("first_ok") else (outcome.get("first_error") or "")[:160])
        elif field == "missed_brands":
            listed = [_fold(b) for b in (data or {}).get("missed_brands", [])]
            for kind, names in want.items():
                for name in names:
                    n = _fold(name)
                    hit = any(n in b or b in n for b in listed if b)
                    row(f"missed_brands.{name}", kind, (hit == (kind == "present")) if data else False,
                        ("listed" if hit else "not listed") if data else "no reply")
        elif field == "not_quoted":
            found = [p for p in want for q in quotes(data or {}, quote_fields) if _fold(p) in _fold(q)]
            row("attribution", "not quoted: " + "; ".join(want), not found if data else False,
                ("quoted: " + "; ".join(dict.fromkeys(found))) if found else ("ok" if data else "no reply"))
        else:
            raise ValueError(f"case {case['id']}: unknown expectation {field!r}")
    return rows


def signature(data):
    """What a reply decided, field by field, for the consistency of repeated runs."""
    if not data:
        return {}
    sig = {k: data.get(k) for k in ("prominence", "sentiment")}
    sig["risks"] = tuple(sorted({r.get("risk") for r in data.get("risks", [])}))
    sig["false_matches"] = tuple(sorted(data.get("false_matches", [])))
    for name, v in (data.get("values") or {}).items():
        sig[f"values.{name}"] = (v or {}).get("stance")
    return sig


# ---- Report -----------------------------------------------------------------------------------------------------------

def price(model, i, o):
    """Dollars at list price for a deployment, from config.LLM_PRICES (None when it isn't there)."""
    p = config.LLM_PRICES.get(model)
    return (i * p["input"] + o * p["output"]) / 1e6 if p else None


def summarise(cases, results):
    """Per variant: totals, per problem and per case pass rates, failures, consistency, quotes, tokens.
    results: [{variant, case, run, outcome, rows}]."""
    by_case = {c["id"]: c for c in cases}
    out = {}
    for variant in dict.fromkeys(r["variant"] for r in results):
        rs = [r for r in results if r["variant"] == variant]
        runs = max(r["run"] for r in rs)
        case_runs = defaultdict(list)
        for r in rs:
            case_runs[r["case"]].append(r)
        per_case, per_problem, failures = {}, defaultdict(list), []
        for cid, crs in case_runs.items():
            passed = sum(1 for r in crs if all(x["ok"] is not False for x in r["rows"]))
            applicable = any(x["ok"] is not None for r in crs for x in r["rows"])
            per_case[cid] = {"passed": passed, "runs": len(crs), "applicable": applicable,
                             "control": bool(by_case[cid].get("control"))}
            if applicable:
                per_problem[by_case[cid]["problem"]].append(passed / len(crs))
            for r in crs:
                for x in r["rows"]:
                    if x["ok"] is False:
                        failures.append({"case": cid, "run": r["run"], **x})
        expectations = [x for r in rs for x in r["rows"] if x["ok"] is not None]
        fields = defaultdict(list)
        for x in expectations:
            fields[x["field"].split(".")[0] if x["field"].startswith(("risks", "values")) else x["field"]].append(x["ok"])
            if x["field"].startswith(("risks.", "values.")):
                fields[x["field"]].append(x["ok"])
        sigs = defaultdict(list)
        for r in rs:
            sigs[r["case"]].append(signature(r["outcome"].get("data")))
        same = total = 0
        for cid, ss in sigs.items():
            if len(ss) < 2:
                continue
            for k in set().union(*ss):
                total += 1
                same += len({s.get(k) for s in ss}) == 1
        tin = sum(r["outcome"].get("input_tokens", 0) for r in rs)
        tout = sum(r["outcome"].get("output_tokens", 0) for r in rs)
        models = Counter(r["outcome"].get("model") for r in rs)
        cost = sum(price(r["outcome"].get("model") or "", r["outcome"].get("input_tokens", 0),
                         r["outcome"].get("output_tokens", 0)) or 0 for r in rs)
        out[variant] = {
            "runs": runs, "cases": len(case_runs),
            "expectations": (sum(1 for x in expectations if x["ok"]), len(expectations)),
            "case_pass": sum(v["passed"] for v in per_case.values() if v["applicable"])
                         / max(1, sum(v["runs"] for v in per_case.values() if v["applicable"])),
            "per_problem": {p: sum(v) / len(v) for p, v in per_problem.items()},
            "per_case": per_case, "failures": failures,
            "fields": {f: sum(v) / len(v) for f, v in sorted(fields.items())},
            "consistency": same / total if total else None,
            "first_ok": sum(1 for r in rs if r["outcome"].get("first_ok")) / len(rs),
            "failed": sum(1 for r in rs if r["outcome"].get("data") is None),
            "attempts": Counter(r["outcome"].get("attempts") for r in rs),
            "nul": sum(1 for r in rs if r["outcome"].get("nul")),
            "rate_waits": sum(r["outcome"].get("rate_waits", 0) for r in rs),
            "tokens": (tin, tout), "cost": cost, "models": dict(models),
        }
    return out


def _pct(x):
    return "–" if x is None else f"{x:.0%}"


def report(cases, results, title):
    """The report, as Markdown."""
    s = summarise(cases, results)
    variants = list(s)
    problems = sorted({c["problem"] for c in cases}, key=lambda p: int(p[1:]) if p[1:].isdigit() else 99)
    lines = [f"# {title}", ""]
    head = "| | " + " | ".join(variants) + " |"
    sep = "|---|" + "---|" * len(variants)
    lines += ["## Summary", "", head, sep]
    rows = [
        ("Cases passed (case × run)", lambda v: _pct(v["case_pass"])),
        ("Expectations met", lambda v: f"{v['expectations'][0]}/{v['expectations'][1]}"),
        ("Consistency across runs", lambda v: _pct(v["consistency"])),
        ("First reply passed the checks", lambda v: _pct(v["first_ok"])),
        ("No valid reply after 3 attempts", lambda v: str(v["failed"])),
        ("NUL characters repaired", lambda v: str(v["nul"])),
        ("Rate-limit waits (no attempt used)", lambda v: str(v["rate_waits"])),
        ("Input / output tokens", lambda v: f"{v['tokens'][0]:,} / {v['tokens'][1]:,}"),
        ("Cost (list price)", lambda v: f"${v['cost']:.2f}"),
        ("Runs × cases", lambda v: f"{v['runs']} × {v['cases']}"),
    ]
    lines += [f"| {name} | " + " | ".join(f(s[v]) for v in variants) + " |" for name, f in rows]
    lines += ["", "## Per problem (share of case × run passed)", "", head, sep]
    for p in problems:
        lines.append(f"| {p} | " + " | ".join(_pct(s[v]["per_problem"].get(p)) for v in variants) + " |")
    lines += ["", "## Per field (share of expectations met)", "", head, sep]
    for f in sorted({f for v in variants for f in s[v]["fields"]}):
        lines.append(f"| {f} | " + " | ".join(_pct(s[v]["fields"].get(f)) for v in variants) + " |")
    lines += ["", "## Per case (runs passed)", "", "| Case | " + " | ".join(variants) + " |",
              "|---|" + "---|" * len(variants)]
    for c in cases:
        cells = []
        for v in variants:
            pc = s[v]["per_case"].get(c["id"])
            cells.append("–" if not pc else ("n/a" if not pc["applicable"] else f"{pc['passed']}/{pc['runs']}"))
        mark = " (control)" if c.get("control") else ""
        lines.append(f"| {c['id']}{mark} | " + " | ".join(cells) + " |")
    for v in variants:
        if not s[v]["failures"]:
            continue
        lines += ["", f"## Failures: {v}", ""]
        grouped = defaultdict(list)
        for f in s[v]["failures"]:
            grouped[(f["case"], f["field"], f["expect"])].append(f)
        for (cid, field, expect), fs in grouped.items():
            gots = Counter(str(f["got"]) for f in fs)
            lines.append(f"- **{cid}** `{field}` expected {expect}, got: "
                         + "; ".join(f"{g} ({n}×)" if n > 1 else g for g, n in gots.items()))
    return "\n".join(lines) + "\n"


def to_json(obj):
    return json.dumps(obj, ensure_ascii=False, default=str)
