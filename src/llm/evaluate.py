"""Test cases for an analysis: load them, check their expectations against the scored variants' schemas, build each
case's request as production would, score a reply, and write the report. Pure: no database, no network
(tasks/evaluate.py sends the requests).

The cases of an analysis are in the database (storage/config_tables.eval_cases()); as files, a case is an entry of
analyses/<name>/eval/cases.yaml plus its text, cases/<id>.md (YAML front matter: item_type, context, brands_found; then
the text). Its expectations (`expect`) go by the kind of each field, read from the
variant's schema (flatten.fields()), never by its name:

    <enum>: <value>, or a list of accepted values
    <list of objects with an enum>: {present: [values], absent: [values]}
    <object of objects with an enum>: {<key>: <value> or not_<value>}
    <list of strings>: [names]      (exactly these; [] = none)
                       {present: [...], absent: [...]}   (folded; a listed name containing the name, or contained in
                                    it, counts as listed. Exact when the schema fixes the list's values)

An enum inside an object is named `<object>.<field>`. Two expectations are about the quotes, whatever the fields:

    quotes: first_attempt           (every quote passes the quote check on the first reply)
    not_quoted: [phrases]           (no quote contains one, case and apostrophes folded)

An expectation a variant can't express (a field, key or value its schema lacks, or a field of another kind there) is
`n/a`, not a failure: that is how an older prompt is scored on the cases written for a newer one. One that no scored
variant can express is a mistake in the case: check() refuses it.
"""
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlparse

import yaml

import config

from llm import checks, flatten, templates

LISTED = {"present", "absent"}
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)   # the C one, where it is built: an eval has many small files


# ---- Cases ------------------------------------------------------------------------------------------------------------

def _give(found, problems, head):
    """found, a list of messages, goes to the caller's list; without one it is raised."""
    if problems is not None:
        problems += found
    elif found:
        raise ValueError("\n  ".join([head, *found]))


def load_cases(eval_dir, only=None, problems=None):
    """The cases of an eval folder, each with `text`, `item_type`, `context`, `brands_found`. only: id prefixes. What is
    wrong with a case that can't be read goes to the list `problems`; without one it raises ValueError."""
    eval_dir, out, found, ids = Path(eval_dir), [], [], set()
    try:
        cases = yaml.load((eval_dir / "cases.yaml").read_text(encoding="utf-8"), LOADER) or []
    except (OSError, ValueError, yaml.YAMLError) as e:   # ValueError: not UTF-8, or an impossible date
        cases = []
        found.append(f"can't be read: {' '.join(str(e).split())}")
    if not isinstance(cases, list):
        cases = []
        found.append("must be a list of cases")
    for n, c in enumerate(cases, 1):
        if not isinstance(c, dict) or not all(isinstance(c.get(k), str) and c[k] for k in ("id", "problem")):
            found.append(f"entry {n}: a case is a mapping with an id and a problem, both texts")
            continue
        if only and not any(c["id"].startswith(p) for p in only):
            continue
        if c["id"] in ids:
            found.append(f"case {c['id']}: its id is used twice")
            continue
        ids.add(c["id"])
        try:
            out.append(_load_case(eval_dir / "cases" / f"{c['id']}.md", c))
        except (OSError, ValueError, yaml.YAMLError) as e:
            found.append(f"case {c['id']}: {' '.join(str(e).split())}")
    _give(found, problems, f"{eval_dir / 'cases.yaml'}:")
    return out


def _load_case(path, entry):
    parts = path.read_text(encoding="utf-8").split("---\n", 2)
    front = yaml.load(parts[1], LOADER) if len(parts) == 3 else None
    if not isinstance(front, dict):
        raise ValueError(f"cases/{path.name} must start with YAML front matter between two lines of ---")
    return case(entry["id"], entry, front, parts[2])


CASE_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")   # it is a file's name
FRONT = ("item_type", "context", "brands_found")


def case(id_, entry, front, text):
    """A case, of its entry of cases.yaml, its text's front matter and its text. Raises ValueError."""
    if not CASE_ID.fullmatch(id_):
        raise ValueError("an id is letters, digits, - _ and ., since it names a file")
    if front.get("item_type") not in templates.VARIABLES:
        raise ValueError(f"cases/{id_}.md must have, in its front matter, item_type: "
                         f"{' or '.join(templates.VARIABLES)}")
    out = {**entry, "id": id_, "expect": entry.get("expect") or {}, "text": text.strip(), "front": front,
           "item_type": front["item_type"], "context": front.get("context") or {},
           "brands_found": front.get("brands_found") or []}
    if not isinstance(out["expect"], dict) or not isinstance(out["context"], dict):
        raise ValueError("expect and context must be mappings")
    if not isinstance(out["brands_found"], list) or not all(isinstance(b, str) for b in out["brands_found"]):
        raise ValueError("brands_found must be a list of names")
    return out


def parts(case_):
    """(entry without its id, front matter, text): what case() made this case of."""
    return ({k: v for k, v in case_.items() if k not in ("id", "text", "front", *FRONT)}, case_["front"], case_["text"])


def version(case_):
    """A hash of a case's content."""
    return hashlib.sha1(json.dumps(parts(case_), sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:10]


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


# ---- Fields and the form of their expectations ----------------------------------------------------------------------

def testable(schema):
    """What a case can test in a variant's schema: {field: {kind, ...}}, kinds as in flatten.fields(), plus `text`
    for a field without fixed values (free text, a number, a yes/no), which no expectation fits.
    enum: record, field, values. occurrence: enums {enum field: values}, values (of them all). stances: enum, keys
    {key: values}. strings: values (None when the schema doesn't fix them), closed (it does, or per item)."""
    props = schema.get("properties", {})
    out = {name: {"kind": "text"} for name in props}
    for f in flatten.fields(schema):
        name, kind = f["name"], f["kind"]
        if kind == "enum":
            out[name] = {"kind": kind, "record": f["record"], "field": f["field"], "values": f["values"]}
        elif kind == "occurrence":
            enums = {**out[name].get("enums", {}), f["enum"]: f["values"]}
            out[name] = {"kind": kind, "enums": enums, "values": [v for vs in enums.values() for v in vs]}
        elif kind == "stances":
            inner = props[name]["properties"]
            out[name] = {"kind": kind, "enum": f["enum"],
                         "keys": {k: inner[k].get("properties", {}).get(f["enum"], {}).get("enum", []) for k in f["keys"]}}
        elif f["record"]:
            items = props[name].get("items") or {}
            enum = items.get("enum")   # a list, or the placeholder of a list filled per item
            if enum is not None or "string" in (items.get("type") or ()):
                out[name] = {"kind": kind, "values": enum if isinstance(enum, list) else None,
                             "closed": enum is not None}
    return out


def _listed(want):
    """Whether the expectation has the form {present: [...], absent: [...]}."""
    return isinstance(want, dict) and bool(want) and set(want) <= LISTED \
        and all(isinstance(v, list) for v in want.values())


def misfit(f, want):
    """Why an expectation doesn't fit its field (a testable() entry), or None."""
    kind = f["kind"]
    if kind == "text":
        return "the field has no fixed values to test (free text, a number or a yes/no): make it an enum"
    if kind == "enum":
        given = want if isinstance(want, list) else [want]
        if not given or any(isinstance(v, (dict, list)) for v in given):
            return "expected a value or a list of accepted values"
        values = f["values"]
    elif kind == "stances":
        if not isinstance(want, dict) or not want or any(isinstance(v, (dict, list)) for v in want.values()):
            return "expected {<key>: <value> or not_<value>}"
        given, values = list(want.values()), [v for vs in f["keys"].values() for v in vs]
    elif _listed(want):
        given, values = [v for vs in want.values() for v in vs], f["values"] or []
    elif kind == "strings" and isinstance(want, list):
        given, values = want, f["values"] or []
    else:
        return "expected {present: [...], absent: [...]}" + (" or a list of names" if kind == "strings" else "")
    if any(isinstance(v, bool) for v in given) and not any(isinstance(v, bool) for v in values):
        return "YAML reads an unquoted yes, no, on, off, true or false as a boolean: quote it"
    if kind == "strings" and any(not isinstance(v, str) or not v.strip() for v in given):
        return "expected names as text"
    return None


def _quote_misfit(field, want):
    if field == "quotes":
        return None if want == "first_attempt" else "expected first_attempt"
    ok = isinstance(want, list) and want and all(isinstance(p, str) and p.strip() for p in want)
    return None if ok else "expected a list of phrases"


def check(cases, schemas, problems=None):
    """Refuse the expectations no scored variant can express, naming every case and field: a field none has, or a form
    that fits none. They go to the list `problems`; without one it raises ValueError. schemas: {variant: schema}.
    Returns the ones that are n/a in every variant because none has the key or value (`<case>: <field>`): maybe a value
    still to come, maybe a typo."""
    variants = [testable(s) for s in schemas.values()]
    found, never = [], []
    for case in cases:
        for field, want in case["expect"].items():
            if field in ("quotes", "not_quoted"):
                problem = _quote_misfit(field, want)
            elif not (have := [v[field] for v in variants if field in v]):
                problem = "no scored variant has this field"
            else:
                misfits = [misfit(f, want) for f in have]
                problem = misfits[0] if all(misfits) else None
            if problem:
                found.append(f"case {case['id']}: {field}: {problem}")
                continue
            per_variant = [score({**case, "expect": {field: want}}, {"data": None}, s, []) for s in schemas.values()]
            never += [f"{case['id']}: {rows[0]['field']}" for rows in zip(*per_variant)
                      if all(r["ok"] is None for r in rows)]
    _give(found, problems, "bad expectations:")
    return never


# ---- Scoring ----------------------------------------------------------------------------------------------------------

def _fold(s):
    return " ".join(str(s).lower().replace("’", "'").replace("‘", "'").split())


def quotes(data, quote_fields):
    return [q for path in quote_fields for _, q in checks.values_at(data, path) if isinstance(q, str) and q.strip()]


def _value(data, f):
    """An enum's value in a reply."""
    return ((data.get(f["record"]) or {}) if f["record"] else data).get(f["field"])


def _raised(data, name, enum_fields):
    """The enum values the entries of a list of objects carry."""
    return {entry.get(e) for entry in data.get(name) or [] for e in enum_fields}


def _stance(data, name, key, enum):
    return ((data.get(name) or {}).get(key) or {}).get(enum)


def _accepted(test, values):
    """The values a stance test accepts, None when the key can't have the one it names."""
    if test in values:
        return [test]
    if isinstance(test, str) and test.startswith("not_") and test[4:] in values:
        return [v for v in values if v != test[4:]]
    return None


def _text(values, sep):
    return sep.join(str(v) for v in values)


def _not_applicable(field, want):
    """The rows of an expectation on a field the variant lacks, one per value or key as when it has it."""
    if _listed(want):
        parts = [(f"{field}.{v}", kind) for kind, vs in want.items() for v in vs]
    elif isinstance(want, dict):
        parts = [(f"{field}.{k}", test) for k, test in want.items()]
    else:
        parts = [(field, _text(want, "|") or "none" if isinstance(want, list) else str(want))]
    return [(name, expect, None, "n/a") for name, expect in parts]


def _score_field(field, want, f, data):
    """An expectation's rows, as (field, expect, ok, got)."""
    kind = f["kind"]
    if kind == "enum":
        accepted = want if isinstance(want, list) else [want]
        if not any(v in f["values"] for v in accepted):
            return [(field, _text(accepted, "|"), None, "n/a")]
        got = _value(data, f) if data else None
        return [(field, _text(accepted, "|"), bool(data) and got in accepted, got)]
    if kind == "stances":
        rows = []
        for key, test in want.items():
            accepted = _accepted(test, f["keys"].get(key, []))
            if accepted is None:
                rows.append((f"{field}.{key}", test, None, "n/a"))
            else:
                got = _stance(data or {}, field, key, f["enum"])
                rows.append((f"{field}.{key}", test, bool(data) and got in accepted, got or "no reply"))
        return rows
    if kind == "strings" and isinstance(want, list):
        if f["values"] is not None and any(v not in f["values"] for v in want):
            return [(field, _text(sorted(want), ", "), None, "n/a")]
        got = sorted((data or {}).get(field) or [])
        return [(field, _text(sorted(want), ", ") or "none", bool(data) and got == sorted(want),
                 _text(got, ", ") or "none")]
    # {present, absent}, on a list of objects or of strings
    if kind == "occurrence":
        raised, words = _raised(data or {}, field, f["enums"]), ("raised", "not raised")
        hit = lambda v: v in raised
    else:
        listed, words = (data or {}).get(field) or [], ("listed", "not listed")
        folded = [n for n in map(_fold, listed) if n]
        hit = (lambda v: v in listed) if f["values"] is not None else \
            (lambda v: any(_fold(v) in n or n in _fold(v) for n in folded))
    rows = []
    for test, values in want.items():
        for v in values:
            if f["values"] is not None and v not in f["values"]:
                rows.append((f"{field}.{v}", test, None, "n/a"))
            elif not data:
                rows.append((f"{field}.{v}", test, False, "no reply"))
            else:
                rows.append((f"{field}.{v}", test, hit(v) == (test == "present"), words[0] if hit(v) else words[1]))
    return rows


def score(case, outcome, schema, quote_fields):
    """One row per expectation: {field, expect, ok (True / False / None = n/a), got}. outcome: {data (the accepted
    reply or None), first_ok (the first reply passed every check)}; schema: the variant's."""
    data, fields, rows = outcome.get("data"), testable(schema), []
    for field, want in case["expect"].items():
        if field == "quotes":
            ok = bool(outcome.get("first_ok"))
            rows.append((field, want, ok, "first reply passed" if ok else (outcome.get("first_error") or "")[:160]))
        elif field == "not_quoted":
            found = [p for p in want for q in quotes(data or {}, quote_fields) if _fold(p) in _fold(q)]
            rows.append(("attribution", "not quoted: " + "; ".join(want), bool(data) and not found,
                         ("quoted: " + "; ".join(dict.fromkeys(found))) if found else ("ok" if data else "no reply")))
        elif field not in fields or misfit(fields[field], want):
            rows += _not_applicable(field, want)
        else:
            rows += _score_field(field, want, fields[field], data)
    return [dict(zip(("field", "expect", "ok", "got"), r)) for r in rows]


def signature(data, fields):
    """What a reply decided, field by field (testable()), for the consistency of repeated runs. Free text, open lists
    of names and quotes are left out: they vary without the reading changing."""
    if not data:
        return {}
    sig = {}
    for name, f in fields.items():
        if f["kind"] == "enum":
            sig[name] = _value(data, f)
        elif f["kind"] == "occurrence":
            sig[name] = frozenset(_raised(data, name, f["enums"]))
        elif f["kind"] == "stances":
            sig.update({f"{name}.{k}": _stance(data, name, k, f["enum"]) for k in f["keys"]})
        elif f["kind"] == "strings" and f["closed"]:
            sig[name] = tuple(sorted(data.get(name) or []))
    return sig


def _whole(row_field, fields):
    """The field whose rate a row on one of its values or keys also counts in, or None: lists of objects, objects and
    lists of fixed strings. What the figures say of a field's test looks up this rate."""
    if row_field in fields:
        return None
    return next((n for n, f in fields.items() if row_field.startswith(f"{n}.")
                 and (f["kind"] in ("occurrence", "stances") or f.get("values"))), None)


# ---- Report -----------------------------------------------------------------------------------------------------------

def summarise(cases, results, schemas):
    """Per variant: totals, per problem and per case pass rates, failures, consistency, quotes, tokens.
    results: [{variant, case, run, outcome, rows}]; schemas: {variant: schema}."""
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
        testables, fields = testable(schemas[variant]), defaultdict(list)
        for x in expectations:
            fields[x["field"]].append(x["ok"])
            if whole := _whole(x["field"], testables):
                fields[whole].append(x["ok"])
        sigs = defaultdict(list)
        for r in rs:
            sigs[r["case"]].append(signature(r["outcome"].get("data"), testables))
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
        cost = sum(config.llm_cost(r["outcome"].get("model"), r["outcome"].get("input_tokens", 0),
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


def report(cases, results, title, schemas):
    """The report, as Markdown."""
    s = summarise(cases, results, schemas)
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
