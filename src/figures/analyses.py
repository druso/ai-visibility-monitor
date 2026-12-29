"""LLM analysis results, read field by field from the analysis's schema (Analysis explorer) or through its report
settings (Perception). An item counts while it needs the analysis (storage/marks.py), with the output that counts
(the view current_outputs) or that of a version asked for; items are restricted to the window:
- answers: the base set's answered answers (non-branded or branded, as the filters say; never pooled);
- pages: the texts those answers' citations were read with.
Every rate is k items of n analysed items, those read by a version of the analysis that could have given the value
(fields.answering()), with its Wilson interval. No Streamlit.

The fields and their kinds (enum, occurrence, stances, strings) are llm/flatten.py's.
"""
import json

import pandas as pd

from figures import basis, frame, metrics, stats
from figures import fields as fields_
from llm import flatten
from storage import config_tables, marks


def analyses(con):
    """Every analysis version: name, version, created_at, applies_to, in the order they were made current (each
    analysis's last is its current one)."""
    df = frame(con, "SELECT name, version, created_at, config FROM analyses ORDER BY name, current_since")
    df["applies_to"] = [json.loads(c)["applies_to"] for c in df["config"]]
    return df.drop(columns="config")


def schema(con, analysis, version=None):
    sql = ("SELECT schema FROM analyses WHERE name = ? AND version = ?" if version else
           "SELECT schema FROM current_analyses WHERE name = ?")
    row = con.execute(sql, (analysis, version) if version else (analysis,)).fetchone()
    return json.loads(row[0]) if row else None


def fields(con, analysis, version=None):
    """The fields of an analysis's schema (llm.flatten.fields()); version: default the current one."""
    return flatten.fields(schema(con, analysis, version))


def items_sql(f, analysis, item_type, version=None):
    """(sql, params): output_id, item_id, version of the window's items that need the analysis and have an output: the one that
    counts or, with a version, that version's, whichever counts."""
    base, params = basis.base_sql(f)
    items = f"SELECT answer_id FROM ({base}) b" if item_type == "answer" else basis.CITED_TEXTS.format(answers=base)
    column = marks.COLUMN[item_type]
    if version is None:
        return (f"SELECT o.output_id, o.{column} AS item_id, o.version FROM current_outputs o WHERE o.analysis = ? "
                f"AND o.{column} IN ({items})", [analysis, *params])
    return (f"SELECT o.id AS output_id, k.{column} AS item_id, o.version FROM outputs o JOIN marks k ON k.id = o.mark_id "
            f"WHERE k.needed = 1 AND k.analysis = ? AND o.version = ? AND k.{column} IN ({items})",
            [analysis, version, *params])


def _out_of(con, items, analysis, record, field, value=None):
    """How many of the items could have the value (fields.answering()): what its share is out of."""
    return int(items["version"].isin(fields_.answering(con, analysis, record, field, value)).sum())


def _rows(con, f, analysis, item_type, record, version):
    sql, params = items_sql(f, analysis, item_type, version)
    items = frame(con, sql, params)
    rows = frame(con, f"SELECT i.item_id, af.position, af.field, af.n, af.value FROM ({sql}) i "
                      "JOIN analysis_fields af ON af.output_id = i.output_id WHERE af.record = ?", [*params, record])
    return items, rows


def _texts(values):
    """A schema's values as the results store them."""
    return [flatten.text(v) for v in values]


def analysed(con, f, analysis, item_type="answer", version=None):
    """The number of items with an output in the window (items_sql())."""
    sql, params = items_sql(f, analysis, item_type, version)
    return con.execute(f"SELECT COUNT(*) FROM ({sql}) i", params).fetchone()[0]


def distribution(con, f, analysis, record, field, item_type="answer", version=None, values=None):
    """An enum's values: value, k (items with it), n (analysed items that could have it), rate, lo, hi; every value of
    `values` shown."""
    items, rows = _rows(con, f, analysis, item_type, record, version)
    counts = rows[rows["field"] == field].groupby("value")["item_id"].nunique()
    vals = _texts(values) if values else sorted(counts.index)
    return stats.add_wilson(pd.DataFrame({"value": vals, "k": [int(counts.get(v, 0)) for v in vals],
                                          "n": [_out_of(con, items, analysis, record, field, v) for v in vals]}))


def by_prompt(con, f, analysis, record, field, version=None, values=None):
    """An enum's values per prompt, over answers: prompt_id, number, prompt, n (its analysed answers), counts ({value:
    answers with it}; every value of `values`), in prompt order. A prompt with no analysed answer has no row. Counts,
    not rates: a prompt has few answers in a window."""
    items, rows = _rows(con, f, analysis, "answer", record, version)
    answers = basis.answers(con, f)[["answer_id", "prompt_id"]]
    items = items.merge(answers, left_on="item_id", right_on="answer_id")
    hits = rows[rows["field"] == field].merge(answers, left_on="item_id", right_on="answer_id")
    counts = hits.groupby(["prompt_id", "value"])["item_id"].nunique()
    vals = _texts(values) if values else sorted(hits["value"].dropna().unique())
    df = items.groupby("prompt_id").size().rename("n").reset_index()
    df["counts"] = [{v: int(counts.get((p, v), 0)) for v in vals} for p in df["prompt_id"]]
    prompts = frame(con, "SELECT id AS prompt_id, number, text AS prompt FROM prompts")
    return df.merge(prompts, on="prompt_id")[["prompt_id", "number", "prompt", "n", "counts"]] \
        .sort_values("number", ignore_index=True)


def occurrence(con, f, analysis, record, enum, quote=None, item_type="answer", version=None, values=None):
    """A list of objects: per enum value, the items with at least one entry of it (k of n analysed that
    could have it), and the quotes
    (value, quote, item_id). Returns (rates, quotes)."""
    items, rows = _rows(con, f, analysis, item_type, record, version)
    entries = rows[rows["field"] == enum][["item_id", "position", "value"]]
    counts = entries.groupby("value")["item_id"].nunique()
    vals = _texts(values) if values else sorted(counts.index)
    rates = stats.add_wilson(pd.DataFrame({"value": vals, "k": [int(counts.get(v, 0)) for v in vals],
                                           "n": [_out_of(con, items, analysis, record, enum, v) for v in vals]}))
    q = pd.DataFrame(columns=["value", "quote", "item_id"])
    if quote:
        qs = rows[rows["field"] == quote][["item_id", "position", "value"]].rename(columns={"value": "quote"})
        q = entries.merge(qs, on=["item_id", "position"])[["value", "quote", "item_id"]]
    return rates.sort_values("k", ascending=False, ignore_index=True), q


def stances(con, f, analysis, record, enum, quote=None, keys=None, item_type="answer", version=None,
            values=None):
    """An object of {enum, quote} objects: per key and enum value, k items of n analysed that could have it, and the quotes (key,
    value, quote, item_id). Returns (rates, quotes)."""
    items, rows = _rows(con, f, analysis, item_type, record, version)
    parts = rows["field"].str.rsplit(".", n=1, expand=True) if len(rows) else pd.DataFrame(columns=[0, 1])
    rows = rows.assign(key=parts[0], sub=parts[1]) if len(rows) else rows.assign(key=None, sub=None)
    st_ = rows[rows["sub"] == enum][["item_id", "key", "value"]]
    keys = list(keys) if keys else sorted(st_["key"].unique())
    vals = _texts(values) if values else sorted(st_["value"].unique())
    counts = st_.groupby(["key", "value"])["item_id"].nunique()
    rates = stats.add_wilson(pd.DataFrame([{"key": k, "value": v, "k": int(counts.get((k, v), 0)),
                                            "n": _out_of(con, items, analysis, record, f"{k}.{enum}", v)}
                                           for k in keys for v in vals]))
    qs = rows[rows["sub"] == quote][["item_id", "key", "value"]].rename(columns={"value": "quote"})
    q = st_.merge(qs, on=["item_id", "key"])
    return rates, q[q["quote"].fillna("") != ""][["key", "value", "quote", "item_id"]]


def top_values(con, f, analysis, record, field="", item_type="answer", version=None, limit=30):
    """The most frequent values of a list of strings (or a free scalar): value, k (items), n, rate, lo, hi.
    attrs["total"]: how many values there are before the cut to `limit`."""
    items, rows = _rows(con, f, analysis, item_type, record, version)
    counts = rows[rows["field"] == field].groupby("value")["item_id"].nunique().sort_values(ascending=False)
    df = pd.DataFrame({"value": counts.index[:limit], "k": counts.values[:limit].astype(int),
                       "n": _out_of(con, items, analysis, record, field)})
    out = stats.add_wilson(df)
    out.attrs["total"] = len(counts)
    return out


def evaluated(con, analysis, field):
    """The pass rate for a field on the eval cases (setting `eval.<analysis>`, written by `llm_analysis.py
    --eval ... --publish`), or None: not evaluated, or evaluated on another version than the current one."""
    s = config_tables.setting(con, f"eval.{analysis}") or {}
    row = con.execute("SELECT version FROM current_analyses WHERE name = ?", (analysis,)).fetchone()
    if not s.get("fields") or not row or s.get("version") != row[0]:
        return None
    return s["fields"].get(field)


def page_coverage(con, f, analysis):
    """How far the analysis is on the page texts the window's citations were read with (metrics.mark_counts())."""
    base, params = basis.base_sql(f)
    return metrics.mark_counts(con, analysis, "page", basis.CITED_TEXTS.format(answers=base), params)
