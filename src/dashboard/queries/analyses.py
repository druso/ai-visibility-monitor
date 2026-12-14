"""LLM analysis results, read field by field from the analysis's schema (Analysis explorer) or through its report
settings (Perception). Only results with status `ok` count; items are restricted to the window:
- answers: the base set's answered answers (non-branded by default; branded=1 for the brand description block);
- pages: the current version of the pages cited or linked inline by those answers.
Every rate is k items of n analysed items, with its Wilson interval. No Streamlit.

Field kinds (fields(), from the shape rule of llm/flatten.py):
- enum:        a scalar with an enum (top level, or inside a top-level object) -> distribution of its values;
- occurrence:  a list of objects with an enum -> share of items with each value, and the quotes;
- stances:     an object of objects that each have an enum -> per key, the distribution of that enum, and quotes;
- strings:     a list of strings, or a scalar without enum -> the most frequent values.
"""
import json

import pandas as pd

import config
from dashboard import stats
from dashboard.queries import frame
from dashboard.queries import metrics as m
from storage import config_tables


def analyses(con):
    """Every analysis version: name, version, is_current, created_at, applies_to."""
    df = frame(con, "SELECT name, version, is_current, created_at, config FROM analyses ORDER BY name, created_at")
    df["applies_to"] = [json.loads(c)["applies_to"] for c in df["config"]]
    return df.drop(columns="config")


def schema(con, analysis, version=None):
    sql = "SELECT schema FROM analyses WHERE name = ? AND " + ("version = ?" if version else "is_current = 1")
    row = con.execute(sql, (analysis, version) if version else (analysis,)).fetchone()
    return json.loads(row[0]) if row else None


def _enum(node):
    return isinstance(node, dict) and isinstance(node.get("enum"), list)


def _quote_field(props):
    return next((k for k, v in props.items() if v.get("type") == "string" and not _enum(v) and "quote" in k),
                next((k for k, v in props.items() if v.get("type") == "string" and not _enum(v)), None))


def fields(schema_):
    """The schema's fields as [{name, kind, record, field, enum, values, quote, keys}] (see the module docstring)."""
    out = []
    for name, node in (schema_ or {}).get("properties", {}).items():
        t = node.get("type")
        if t == "array" and node.get("items", {}).get("type") == "object":
            props = node["items"].get("properties", {})
            for k, v in props.items():
                if _enum(v):
                    out.append({"name": name, "kind": "occurrence", "record": name, "enum": k, "values": v["enum"],
                                "quote": _quote_field(props)})
        elif t == "array":
            out.append({"name": name, "kind": "strings", "record": name, "field": ""})
        elif t == "object":
            props = node.get("properties", {})
            inner = {k: v for k, v in props.items() if v.get("type") == "object"}
            if inner:
                first = next(iter(inner.values()))
                enum = next((k for k, v in first.get("properties", {}).items() if _enum(v)), None)
                if enum:
                    out.append({"name": name, "kind": "stances", "record": name, "enum": enum,
                                "values": first["properties"][enum]["enum"], "keys": list(inner),
                                "quote": _quote_field(first.get("properties", {}))})
            for k, v in props.items():
                if _enum(v):
                    out.append({"name": f"{name}.{k}", "kind": "enum", "record": name, "field": k,
                                "values": v["enum"]})
        elif _enum(node):
            out.append({"name": name, "kind": "enum", "record": "", "field": name, "values": node["enum"]})
        else:
            out.append({"name": name, "kind": "strings", "record": "", "field": name})
    return out


def items_sql(f, analysis, item_type, versions, branded):
    """(sql, params): result_id, item_id of the window's ok results."""
    base, params = m.base_sql(f, branded)
    if item_type == "answer":
        scope = f"ar.response_id IN (SELECT response_id FROM ({base}) b)"
        item = "ar.response_id"
    else:
        scope = ("ar.version_id IN (SELECT t.current_version_id FROM sources s JOIN pages p ON p.id = s.page_id "
                 "JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) WHERE s.source_type IN ('cited', 'inline') "
                 f"AND s.response_id IN (SELECT response_id FROM ({base}) b))")
        item = "ar.version_id"
    sql = (f"SELECT ar.id AS result_id, {item} AS item_id FROM analysis_results ar WHERE ar.analysis = ? "
           f"AND ar.item_type = ? AND ar.status = 'ok' AND {scope}")
    args = [analysis, item_type, *params]
    if versions:
        sql += f" AND ar.version IN ({','.join('?' * len(versions))})"
        args += list(versions)
    return sql, args


def _rows(con, f, analysis, item_type, record, versions, branded):
    sql, params = items_sql(f, analysis, item_type, versions, branded)
    items = frame(con, sql, params)
    rows = frame(con, f"SELECT i.item_id, af.position, af.field, af.n, af.value FROM ({sql}) i "
                      "JOIN analysis_fields af ON af.result_id = i.result_id WHERE af.record = ?", [*params, record])
    return items, rows


def analysed(con, f, analysis, item_type="answer", versions=None, branded=0):
    """The number of items with an ok result in the window."""
    sql, params = items_sql(f, analysis, item_type, versions, branded)
    return con.execute(f"SELECT COUNT(*) FROM ({sql}) i", params).fetchone()[0]


def distribution(con, f, analysis, record, field, item_type="answer", versions=None, branded=0, values=None):
    """An enum's values: value, k (items with it), n (analysed items), rate, lo, hi; every value of `values` shown."""
    items, rows = _rows(con, f, analysis, item_type, record, versions, branded)
    counts = rows[rows["field"] == field].groupby("value")["item_id"].nunique()
    vals = list(values) if values else sorted(counts.index)
    return stats.add_wilson(pd.DataFrame({"value": vals, "k": [int(counts.get(v, 0)) for v in vals],
                                          "n": len(items)}))


def occurrence(con, f, analysis, record, enum, quote=None, item_type="answer", versions=None, branded=0,
               values=None):
    """A list of objects: per enum value, the items with at least one entry of it (k of n analysed), and the quotes
    (value, quote, item_id). Returns (rates, quotes)."""
    items, rows = _rows(con, f, analysis, item_type, record, versions, branded)
    entries = rows[rows["field"] == enum][["item_id", "position", "value"]]
    counts = entries.groupby("value")["item_id"].nunique()
    vals = list(values) if values else sorted(counts.index)
    rates = stats.add_wilson(pd.DataFrame({"value": vals, "k": [int(counts.get(v, 0)) for v in vals],
                                           "n": len(items)}))
    q = pd.DataFrame(columns=["value", "quote", "item_id"])
    if quote:
        qs = rows[rows["field"] == quote][["item_id", "position", "value"]].rename(columns={"value": "quote"})
        q = entries.merge(qs, on=["item_id", "position"])[["value", "quote", "item_id"]]
    return rates.sort_values("k", ascending=False, ignore_index=True), q


def stances(con, f, analysis, record, enum="stance", quote="quote", keys=None, item_type="answer", versions=None,
            branded=0, values=None):
    """An object of {enum, quote} objects: per key and enum value, k items of n analysed, and the quotes (key,
    value, quote, item_id). Returns (rates, quotes)."""
    items, rows = _rows(con, f, analysis, item_type, record, versions, branded)
    parts = rows["field"].str.rsplit(".", n=1, expand=True) if len(rows) else pd.DataFrame(columns=[0, 1])
    rows = rows.assign(key=parts[0], sub=parts[1]) if len(rows) else rows.assign(key=None, sub=None)
    st_ = rows[rows["sub"] == enum][["item_id", "key", "value"]]
    keys = list(keys) if keys else sorted(st_["key"].unique())
    vals = list(values) if values else sorted(st_["value"].unique())
    counts = st_.groupby(["key", "value"])["item_id"].nunique()
    rates = stats.add_wilson(pd.DataFrame([{"key": k, "value": v, "k": int(counts.get((k, v), 0)), "n": len(items)}
                                           for k in keys for v in vals]))
    qs = rows[rows["sub"] == quote][["item_id", "key", "value"]].rename(columns={"value": "quote"})
    q = st_.merge(qs, on=["item_id", "key"])
    return rates, q[q["quote"].fillna("") != ""][["key", "value", "quote", "item_id"]]


def top_values(con, f, analysis, record, field="", item_type="answer", versions=None, branded=0, limit=30):
    """The most frequent values of a list of strings (or a free scalar): value, k (items), n, rate, lo, hi."""
    items, rows = _rows(con, f, analysis, item_type, record, versions, branded)
    counts = rows[rows["field"] == field].groupby("value")["item_id"].nunique().sort_values(ascending=False)
    df = pd.DataFrame({"value": counts.index[:limit], "k": counts.values[:limit].astype(int), "n": len(items)})
    return stats.add_wilson(df)


def evaluated(con, analysis, field):
    """The pass rate for a field on the eval cases (setting `eval.<analysis>`, written by `llm_analysis.py
    --eval ... --publish`), or None: not evaluated, or evaluated on another version than the current one."""
    s = config_tables.setting(con, f"eval.{analysis}") or {}
    row = con.execute("SELECT version FROM analyses WHERE name = ? AND is_current = 1", (analysis,)).fetchone()
    if not s.get("fields") or not row or s.get("version") != row[0]:
        return None
    return s["fields"].get(field)


def page_coverage(con, f, analysis):
    """{'analysed': window pages with a result (any status), 'eligible': window pages fetched with enough words and
    naming a trigger brand}."""
    row = con.execute("SELECT config FROM analyses WHERE name = ? AND is_current = 1", (analysis,)).fetchone()
    trigger = json.loads(row[0])["trigger"] if row else "always"
    base, params = m.base_sql(f, 0)
    used = ("SELECT DISTINCT t.current_version_id AS vid FROM sources s JOIN pages p ON p.id = s.page_id "
            "JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) WHERE s.source_type IN ('cited', 'inline') "
            f"AND t.current_version_id IS NOT NULL AND s.response_id IN (SELECT response_id FROM ({base}) b)")
    cond, extra = "", []
    if isinstance(trigger, dict) and trigger.get("brands"):
        cond = (" AND EXISTS (SELECT 1 FROM page_mentions pm JOIN brands br ON br.id = pm.brand_id WHERE "
                f"pm.version_id = u.vid AND br.name IN ({','.join('?' * len(trigger['brands']))}))")
        extra = list(trigger["brands"])
    eligible = con.execute(f"SELECT COUNT(*) FROM ({used}) u JOIN page_versions v ON v.id = u.vid "
                           f"WHERE v.word_count >= ?{cond}", [*params, config.SCRAPER["min_words"], *extra]).fetchone()[0]
    done = con.execute(f"SELECT COUNT(*) FROM ({used}) u JOIN analysis_results ar ON ar.version_id = u.vid "
                       "AND ar.analysis = ? AND ar.item_type = 'page'", [*params, analysis]).fetchone()[0]
    return {"analysed": done, "eligible": eligible}
