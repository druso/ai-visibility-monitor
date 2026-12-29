"""Compare analyses: two analyses of the same items, or two versions of one, field by field and on cost (the Compare
analyses page, the MCP tool compare_analyses; docs/llm_analysis.md, "Analyses side by side").

Each is named "<analysis>" for its current version or "<analysis>@<version>" (side()). Items are those with an output of
both: the answers of the filters' window or the page texts their citations were read with. Fields are those both schemas
share, matched on name and kind (analyses.fields()), with the values of both: enum, occurrence (a list of objects with an enum), stances (an object of
{enum, quote}), strings (a list of names, folded as the eval folds them). The outputs are read from outputs.output
(each item's whole reply, with its quotes)."""
import json
import unicodedata
from collections import Counter
from dataclasses import replace

import pandas as pd

import config
from figures import basis, frame
from figures import analyses as qa
from storage import marks

KINDS = ("enum", "occurrence", "stances", "strings")


def side(con, name):
    """(analysis, version) of "<analysis>" or "<analysis>@<version>"; the version None when there is none."""
    analysis, _, version = name.partition("@")
    row = con.execute("SELECT version FROM analyses WHERE name = ? AND version = ?", (analysis, version)).fetchone() \
        if version else con.execute("SELECT version FROM current_analyses WHERE name = ?", (analysis,)).fetchone()
    return analysis, row[0] if row else None


def common_items(con, f, a, b, item_type="answer", engine=None):
    """The items both (side()) read among those of the filters: item_id, engine, item (engine #prompt
    and its text, or the page URL), page_id (pages), out_a, out_b (the parsed replies). engine narrows the answers
    (pages: those its answers cite)."""
    if engine:
        f = replace(f, engines=(engine,))
    outs = []
    for name in (a, b):
        analysis, version = side(con, name)
        sql, params = qa.items_sql(f, analysis, item_type, version)
        outs.append(frame(con, f"SELECT i.item_id, o.output FROM ({sql}) i JOIN outputs o "
                               "ON o.id = i.output_id", params).set_index("item_id")["output"])
    both = pd.DataFrame({"out_a": outs[0], "out_b": outs[1]}).dropna()
    cols = ["item_id", "engine", "item", "page_id", "out_a", "out_b"]
    if both.empty:
        return pd.DataFrame(columns=cols)
    ids = [int(i) for i in both.index]
    marks = ",".join("?" * len(ids))
    if item_type == "answer":
        info = frame(con, "SELECT r.answer_id AS item_id, r.engine, r.engine || ' #' || p.number || ' ' || p.text AS item, "
                          "NULL AS page_id FROM current_answers r JOIN prompts p ON p.id = r.prompt_id "
                          f"WHERE r.answer_id IN ({marks})", ids)
    else:
        info = frame(con, "SELECT v.id AS item_id, NULL AS engine, p.url AS item, p.id AS page_id FROM page_texts v "
                          f"JOIN pages p ON p.id = v.page_id WHERE v.id IN ({marks})", ids)
    both = both.map(json.loads).rename_axis("item_id").reset_index()
    both["item_id"] = both["item_id"].astype(int)
    return info.merge(both, on="item_id").sort_values("item_id", ascending=False, ignore_index=True)[cols]


def shared_fields(con, a, b):
    """The fields both schemas have, with the same kind: analyses.fields() entries of A, with the values of both and the
    keys that both have. And the names of the others (not compared): (fields, others)."""
    fa, fb = ({(x["name"], x["kind"]): x for x in qa.fields(con, *side(con, name))} for name in (a, b))

    def both(x, y):
        values = {"values": list(dict.fromkeys([*x["values"], *y["values"]]))} if x.get("values") and y.get("values") else {}
        return {**x, **values, **({"keys": [k for k in x["keys"] if k in y["keys"]]} if x["kind"] == "stances" else {})}
    shared = [both(x, fb[k]) for k, x in fa.items() if k in fb and x["kind"] in KINDS]
    others = sorted({k[0] for k in set(fa) ^ set(fb)} | {k[0] for k, x in fa.items() if x["kind"] not in KINDS})
    return shared, others


def fold(name):
    """A name as the eval compares it: case, accents and apostrophes folded, spaces squeezed."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    return " ".join(s.replace("'", "").replace("’", "").split())


# ---- What one reply says for a field -------------------------------------------------------------------------------

def _get(out, x):
    node = out.get(x["record"]) if x["record"] else out
    return node if isinstance(node, (dict, list)) else {}


def value(out, x):
    """The field's reading of one reply: enum → the value; occurrence → {enum value: first quote}; stances →
    {key: (value, quote)}; strings → {folded name: name as written}."""
    if x["kind"] == "enum":
        return _get(out, x).get(x["field"]) if isinstance(_get(out, x), dict) else None
    if x["kind"] == "occurrence":
        found = {}
        for e in out.get(x["record"]) or []:
            found.setdefault(e.get(x["enum"]), e.get(x["quote"]) if x.get("quote") else None)
        return found
    if x["kind"] == "stances":
        obj = out.get(x["record"]) or {}
        return {k: ((obj.get(k) or {}).get(x["enum"]), (obj.get(k) or {}).get(x.get("quote") or "quote"))
                for k in x["keys"]}
    names = out.get(x["record"] or x["field"])
    names = names if isinstance(names, list) else [] if names is None else [names]
    return {fold(n): str(n) for n in names if str(n).strip()}


# ---- Agreement -------------------------------------------------------------------------------------------------------

def compare_field(items, x):
    """One field on the common items: {'agreement': share of items where both read it the same (stances: of item ×
    key), 'n', 'counts' (DataFrame side by side), 'confusion' (enum and stances: A's value × B's, else None),
    'disagreements' (item_id, engine, item, page_id, key, a, quote_a, b, quote_b)}."""
    va = [value(o, x) for o in items["out_a"]]
    vb = [value(o, x) for o in items["out_b"]]
    rows, same, total = [], 0, 0
    ctx = items[["item_id", "engine", "item", "page_id"]].to_dict("records")

    def differ(i, key, a, qa_, b, qb):
        rows.append({**ctx[i], "key": key, "a": a, "quote_a": qa_, "b": b, "quote_b": qb})

    kind, confusion = x["kind"], None
    if kind == "enum":
        for i, (a, b) in enumerate(zip(va, vb)):
            same += a == b
            total += 1
            if a != b:
                differ(i, None, a, None, b, None)
        vals = list(x.get("values") or sorted({*va, *vb} - {None}))
        counts = pd.DataFrame({"value": vals, "A": [va.count(v) for v in vals], "B": [vb.count(v) for v in vals]})
        confusion = pd.crosstab(pd.Series(va, name="A"), pd.Series(vb, name="B")) if va else None
    elif kind == "occurrence":
        vals = list(x.get("values") or sorted({k for v in va + vb for k in v} - {None}))
        both = {v: 0 for v in vals}
        only_a, only_b = dict(both), dict(both)
        for i, (a, b) in enumerate(zip(va, vb)):
            same += set(a) == set(b)
            total += 1
            for v in vals:
                both[v] += v in a and v in b
                only_a[v] += v in a and v not in b
                only_b[v] += v in b and v not in a
                if (v in a) != (v in b):
                    differ(i, v, v if v in a else None, a.get(v), v if v in b else None, b.get(v))
        counts = pd.DataFrame({"value": vals, "A": [both[v] + only_a[v] for v in vals],
                               "B": [both[v] + only_b[v] for v in vals], "both": [both[v] for v in vals],
                               "only A": [only_a[v] for v in vals], "only B": [only_b[v] for v in vals]})
    elif kind == "stances":
        pairs = []
        for i, (a, b) in enumerate(zip(va, vb)):
            for k in x["keys"]:
                (sa, qa_), (sb, qb) = a[k], b[k]
                pairs.append((k, sa, sb))
                same += sa == sb
                total += 1
                if sa != sb:
                    differ(i, k, sa, qa_, sb, qb)
        p = pd.DataFrame(pairs, columns=["key", "A", "B"])
        counts = (p.assign(same=p["A"] == p["B"]).groupby("key", sort=False)["same"].agg(["mean", "size"])
                  .rename(columns={"mean": "agreement", "size": "items"}).reset_index()) if len(p) else \
            pd.DataFrame(columns=["key", "agreement", "items"])
        confusion = pd.crosstab(p["A"], p["B"]) if len(p) else None
    else:   # strings
        ca, cb = Counter(), Counter()
        for i, (a, b) in enumerate(zip(va, vb)):
            same += set(a) == set(b)
            total += 1
            ca.update(a.values())
            cb.update(b.values())
            if set(a) != set(b):
                differ(i, None, ", ".join(a[k] for k in sorted(set(a) - set(b))) or None, None,
                       ", ".join(b[k] for k in sorted(set(b) - set(a))) or None, None)
        names = sorted(set(ca) | set(cb), key=lambda n: (-(ca[n] + cb[n]), n))
        counts = pd.DataFrame({"value": names, "A": [ca[n] for n in names], "B": [cb[n] for n in names]})
    if "A" in counts.columns and "B" in counts.columns and kind != "stances":
        counts["difference"] = counts["B"] - counts["A"]
    return {"agreement": same / total if total else None, "n": len(items), "counts": counts, "confusion": confusion,
            "disagreements": pd.DataFrame(rows, columns=["item_id", "engine", "item", "page_id", "key", "a",
                                                         "quote_a", "b", "quote_b"])}


def summary(con, f, a, b, item_type="answer", engine=None):
    """(items, {field name: compare_field()}, fields not compared, summary table: field, kind, items, agreement)."""
    items = common_items(con, f, a, b, item_type, engine)
    fields, others = shared_fields(con, a, b)
    out = {x["name"]: compare_field(items, x) for x in fields}
    table = pd.DataFrame([{"field": x["name"], "kind": x["kind"], "items": out[x["name"]]["n"],
                           "agreement": out[x["name"]]["agreement"]} for x in fields],
                         columns=["field", "kind", "items", "agreement"])
    return items, out, others, table


# ---- Cost per item ---------------------------------------------------------------------------------------------------

def cost(con, analyses, item_type="answer"):
    """Per analysis (side()), its version's done jobs of this item type (all of them, not only the window's): analysis,
    model (the most used), items, input and output tokens per item (median and mean), retried (share of jobs needing
    more than one attempt), usd_per_item and usd_per_100 (None when a model's price is unknown)."""
    rows = []
    for name in analyses:
        analysis, version = side(con, name)
        jobs = frame(con, "SELECT j.model, j.attempts, j.input_tokens, j.output_tokens FROM jobs j "
                          "JOIN marks m ON j.item_key = CAST(m.id AS TEXT) WHERE m.analysis = ? AND j.task = ? "
                          "AND j.version = ? AND j.status = 'done'",
                     (analysis, marks.TASKS[item_type], version))
        if jobs.empty:
            rows.append({"analysis": name, "model": None, "items": 0})
            continue
        # At today's prices, not jobs.cost: analyses run months apart compare on the same prices.
        costs = [config.llm_cost(*j) for j in zip(jobs["model"], jobs["input_tokens"], jobs["output_tokens"])]
        usd = None if None in costs else sum(costs) / len(costs)
        rows.append({"analysis": name, "model": jobs["model"].mode().iloc[0], "items": len(jobs),
                     "input_median": float(jobs["input_tokens"].median()),
                     "input_mean": float(jobs["input_tokens"].mean()),
                     "output_median": float(jobs["output_tokens"].median()),
                     "output_mean": float(jobs["output_tokens"].mean()),
                     "retried": float((jobs["attempts"] > 1).mean()),
                     "usd_per_item": usd, "usd_per_100": None if usd is None else usd * 100})
    return pd.DataFrame(rows, columns=["analysis", "model", "items", "input_median", "input_mean", "output_median",
                                       "output_mean", "retried", "usd_per_item", "usd_per_100"])
