"""A metric over time: set against the previous window, per week, and what changed in between (our own set-up, notes)."""
import inspect
from dataclasses import replace
from datetime import timedelta

import pandas as pd

from figures import basis, frame, stats
from figures.metrics import NO_INTERVAL, no_interval
from storage import config_tables


def compare(fn, con, f, key_cols=(), **kw):
    """A metric over the window and the previous one, side by side: the window's columns, prev_k, prev_n, prev_rate,
    and `change` ('up' / 'down' / None: the z-test, both n >= 30; always None for NO_INTERVAL) and `small` (n < 30).
    Per brand (key_cols with brand, no brands given): every brand named in either window, 0 where not named."""
    cur, prev = fn(con, f, **kw), fn(con, f.previous(), **kw)
    keys = list(key_cols)
    if "brand" in keys and kw.get("brands") is None and "brands" in inspect.signature(fn).parameters:
        only_prev = [b for b in prev["brand"].unique() if b not in set(cur["brand"])]
        only_cur = [b for b in cur["brand"].unique() if b not in set(prev["brand"])]
        if only_prev:
            cur = pd.concat([cur, fn(con, f, **{**kw, "brands": only_prev})], ignore_index=True)
        if only_cur:
            prev = pd.concat([prev, fn(con, f.previous(), **{**kw, "brands": only_cur})], ignore_index=True)
    if keys:
        prev = prev[[*keys, "k", "n", "rate"]].rename(columns={"k": "prev_k", "n": "prev_n", "rate": "prev_rate"})
        out = cur.merge(prev, on=keys, how="left").fillna({"prev_k": 0, "prev_n": 0})
        out[["prev_k", "prev_n"]] = out[["prev_k", "prev_n"]].astype(int)
    else:
        out = cur.copy()
        p = prev.iloc[0] if len(prev) else None
        out["prev_k"], out["prev_n"] = (int(p["k"]), int(p["n"])) if p is not None else (0, 0)
        out["prev_rate"] = p["rate"] if p is not None else None
    out["change"] = [None if getattr(fn, "key", None) in NO_INTERVAL else
                     stats.change(stats.rate(k, n), stats.rate(pk, pn) if pn else None)
                     for k, n, pk, pn in zip(out["k"], out["n"], out["prev_k"], out["prev_n"])]
    out["small"] = out["n"] < stats.MIN_N
    return out


def setup_changes(con, f, key, analysis=None):
    """What we changed ourselves between the two windows compare() reads for metric `key` (`analysis`: headline_rate's):
    {'collections': how many count, 'prompts': [{number, collections}], 'engines': [{engine, collections}]}, the prompts
    and engines in some of those collections but not in all, or None: all were in every one, or a window has none to
    compare.

    A collection counts when it has ended and at least one reply was read in the metric's base set: every prompt for
    ai_answer_rate, else the non-branded ones (those that don't name us today: a question may have no answer); for
    headline_rate only prompts the analysis was on for by the collection's date. In a collection, a prompt was asked
    whatever came back; an engine needs one reply that was read. The sentence: definitions.setup_text()."""
    sql, params = basis.questions_sql(f, start=f.previous().window.start)
    sql = ("SELECT b.collection_id, b.collected_on, b.prompt_id, b.number, b.engine, b.answer_id "
           f"FROM ({sql}) b WHERE b.ended_at IS NOT NULL")
    asked = frame(con, sql, params)
    if key == "headline_rate":
        on = config_tables.switched_on_since(con, analysis)
        asked = asked[[p in on and (on[p] or "") <= d for p, d in zip(asked["prompt_id"], asked["collected_on"])]]
    if key != "ai_answer_rate":
        asked = asked[~asked["prompt_id"].isin(config_tables.prompts_naming(con, f.perspective))]
    back = asked[asked["answer_id"].notna()]
    dates = back.groupby("collection_id")["collected_on"].first()
    current = {d >= f.window.start for d in dates}
    if current != {True, False}:   # a window without a counted collection: nothing is compared
        return None
    n = len(dates)

    def partly(df, col):
        times = df.groupby(col)["collection_id"].nunique()
        return {k: int(c) for k, c in times.items() if c < n}
    prompts, engines = partly(asked[asked["collection_id"].isin(dates.index)], "number"), partly(back, "engine")
    if not prompts and not engines:
        return None
    return {"collections": n, "prompts": [{"number": int(k), "collections": c} for k, c in prompts.items()],
            "engines": [{"engine": e, "collections": c} for e, c in engines.items()]}


def trend(fn, con, f, since=None, **kw):
    """A metric per ISO week from `since` (default: the first week with data) to the window's end, rolled over the
    window's length (each week = the sum of k and n of it and the weeks before it, `f.weeks` in all), with Wilson
    intervals. Weeks without data count as zero; a metric by brand (or another key) with no rows at all gives no
    rows."""
    start = since or con.execute("SELECT MIN(due_at) FROM collections WHERE provider = ? AND ended_at IS NOT NULL",
                                 (f.provider,)).fetchone()[0]
    if start is None:
        return pd.DataFrame(columns=["week", "k", "n", "rate", "lo", "hi"])
    wide = replace(f, weeks=max(1, (stats.week_start(f.window.end) - stats.week_start(start)).days // 7 + 1))
    weekly = fn(con, wide, by=("week",), **kw)
    keys = [c for c in weekly.columns if c not in ("week", "k", "n", "rate", "lo", "hi")]
    weeks = [stats.week_start(wide.window.start).isoformat()]
    while weeks[-1] < stats.week_start(wide.window.end).isoformat():
        weeks.append((stats.week_start(weeks[-1]) + timedelta(days=7)).isoformat())
    out = []
    for key, g in (weekly.groupby(keys) if keys else [((), weekly)]):
        g = g.set_index("week")[["k", "n"]].reindex(weeks, fill_value=0)   # not the text columns: they hold no 0
        rolled = g.astype(int).rolling(f.weeks, min_periods=1).sum().astype(int)
        rolled = rolled.reset_index().rename(columns={"index": "week"})
        for c, v in zip(keys, key if isinstance(key, tuple) else (key,)):
            rolled[c] = v
        out.append(rolled)
    if not out:   # keyed by brand, domain…, and nothing in any week (no answers yet)
        return pd.DataFrame(columns=[*keys, "week", "k", "n", "rate", "lo", "hi"])
    out = stats.add_wilson(pd.concat(out, ignore_index=True)[[*keys, "week", "k", "n"]])
    return no_interval(out) if getattr(fn, "key", None) in NO_INTERVAL else out


def annotations(con, start=None, end=None):
    """Notes for trend charts: the annotations table (kind `note`) and each analysis version's creation (kind
    `analysis`): date, engine (None = all), text, kind."""
    notes = frame(con, "SELECT date, engine, text, 'note' AS kind FROM annotations")
    versions = frame(con, "SELECT created_at, name, version FROM analyses")
    versions = pd.DataFrame({"date": versions["created_at"].str[:10], "engine": None,
                             "text": "analysis " + versions["name"] + " version " + versions["version"],
                             "kind": "analysis"})
    out = pd.concat([notes, versions], ignore_index=True)
    if start:
        out = out[out["date"] >= start]
    if end:
        out = out[out["date"] <= end]
    return out.sort_values("date", ignore_index=True)


def latest_week(con, provider):
    """The date of a provider's last ended collection (the default window end), or None."""
    last = con.execute("SELECT MAX(due_at) FROM collections WHERE provider = ? AND ended_at IS NOT NULL",
                       (provider,)).fetchone()[0]
    return last and last[:10]
