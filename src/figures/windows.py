"""A metric over time: set against the previous window, per week, and what changed in between (our own set-up, notes)."""
from dataclasses import replace
from datetime import timedelta

import pandas as pd

from figures import basis, frame, stats
from figures.metrics import NO_INTERVAL, no_interval
from storage import config_tables


COUNTS, SUMS = ["k", "n"], ["n", "sum", "sumsq"]   # what a rate and an average are made of
SHOWN = {"k", "n", "rate", "lo", "hi", "sum", "sumsq", "mean", "week"}


def compare(fn, con, f, key_cols=(), **kw):
    """A metric over the window and the previous one, side by side: the window's columns, prev_k, prev_n, prev_rate,
    and `change` ('up' / 'down' / None: the z-test, both n >= 30; always None for NO_INTERVAL) and `small` (n < 30).
    Of an average, prev_n and prev_mean instead, and the test of two averages (stats.mean_change()). Per brand or site
    (key_cols with the metric's unit, none given): every one of either window, 0 where not named."""
    cur, prev = fn(con, f, **kw), fn(con, f.previous(), **kw)
    keys, (unit, wanted) = list(key_cols), getattr(fn, "unit", None) or (None, None)
    if unit in keys and kw.get(wanted) is None:
        now, then = dict.fromkeys(cur[unit]), dict.fromkeys(prev[unit])
        only_prev, only_cur = [b for b in then if b not in now], [b for b in now if b not in then]
        if only_prev:
            cur = pd.concat([cur, fn(con, f, **{**kw, wanted: only_prev})], ignore_index=True)
        if only_cur:
            prev = pd.concat([prev, fn(con, f.previous(), **{**kw, wanted: only_cur})], ignore_index=True)
    parts, figure = (SUMS, "mean") if "sum" in cur else (COUNTS, "rate")
    parts = [p for p in parts if p in prev]
    before = prev[[*keys, *parts, *([figure] if figure in prev else [])]].rename(
        columns={c: f"prev_{c}" for c in [*parts, figure]})
    counts = [f"prev_{p}" for p in ((*SUMS,) if figure == "mean" else COUNTS)]
    if keys:
        out = cur.merge(before.astype({k: object for k in keys}) if before.empty else before, on=keys, how="left")
        out = out.reindex(columns=[*cur.columns, *counts, f"prev_{figure}"]).fillna({c: 0 for c in counts})
        whole = [c for c in counts if "sum" not in c]
        out[whole] = out[whole].astype(int)
    else:
        out = cur.copy()
        p = before.iloc[0] if len(before) else {}
        for c in counts:
            out[c] = (float if "sum" in c else int)(p.get(c, 0))
        out[f"prev_{figure}"] = p.get(f"prev_{figure}")
    if figure == "mean":
        out["change"] = [stats.mean_change((r.n, r.sum, r.sumsq), (r.prev_n, r.prev_sum, r.prev_sumsq))
                         for r in out[["n", "sum", "sumsq", *counts]].itertuples(index=False)]
        out = out.drop(columns=["prev_sum", "prev_sumsq"])
    else:
        out["change"] = [None if getattr(fn, "key", None) in NO_INTERVAL else
                         stats.change(stats.rate(k, n), stats.rate(pk, pn) if pn else None)
                         for k, n, pk, pn in zip(out["k"], out["n"], out["prev_k"], out["prev_n"])]
    out["small"] = out["n"] < stats.MIN_N
    return out


def setup_changes(con, f, key=None, analysis=None):
    """What we changed ourselves between the two windows compare() reads for metric `key`, or for
    the fields of `analysis`:
    {'collections': how many count, 'prompts': [{number, collections}], 'engines': [{engine, collections}]}, the prompts
    and engines in some of those collections but not in all, or None: all were in every one, or a window has none to
    compare.

    A collection counts when it has ended and at least one reply was read in the metric's base set: every prompt for
    ai_answer_rate, else those the filters choose (by what names us today: a question may have no answer); for
    the fields of an analysis only prompts it was on for by the collection's date. In a collection, a prompt was asked
    whatever came back; an engine needs one reply that was read. The sentence: definitions.setup_text()."""
    sql, params = basis.questions_sql(f, start=f.previous().window.start)
    sql = ("SELECT b.collection_id, b.collected_on, b.prompt_id, b.number, b.engine, b.answer_id "
           f"FROM ({sql}) b WHERE b.ended_at IS NOT NULL")
    asked = frame(con, sql, params)
    if analysis:
        on = config_tables.switched_on_since(con, analysis)
        since = [p in on and (on[p] or "") <= d for p, d in zip(asked["prompt_id"], asked["collected_on"])]
        asked = asked[pd.Series(since, index=asked.index, dtype=bool)]   # a Series: an empty list would name columns
    if key != "ai_answer_rate" and f.branded is not None:
        asked = asked[asked["prompt_id"].isin(config_tables.prompts_naming(con, f.perspective)) == bool(f.branded)]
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


def trend(fn, con, f, since=None, by=(), **kw):
    """A metric per ISO week from `since` (default: the first week with data) to the window's end, rolled over the
    window's length (each week = the sum of what it and the weeks before it count, `f.weeks` in all), with its
    intervals; `by`: per group of another split. Weeks without data count as zero; a metric by brand (or another key) with
    no rows at all gives no rows."""
    start = since or con.execute("SELECT MIN(due_at) FROM collections WHERE provider = ? AND ended_at IS NOT NULL",
                                 (f.provider,)).fetchone()[0]
    if start is None:
        return pd.DataFrame(columns=["week", "k", "n", "rate", "lo", "hi"])
    wide = replace(f, weeks=max(1, (stats.week_start(f.window.end) - stats.week_start(start)).days // 7 + 1))
    weekly = fn(con, wide, by=(*by, "week"), **kw)
    parts, finish = (SUMS, stats.add_mean) if "sum" in weekly else (COUNTS, stats.add_wilson)
    keys = [c for c in weekly.columns if c not in SHOWN]
    weeks = [stats.week_start(wide.window.start).isoformat()]
    while weeks[-1] < stats.week_start(wide.window.end).isoformat():
        weeks.append((stats.week_start(weeks[-1]) + timedelta(days=7)).isoformat())
    if weekly.empty and keys:   # keyed by brand, domain…, and nothing in any week (no answers yet)
        return pd.DataFrame(columns=[*keys, "week", *parts, "rate" if parts is COUNTS else "mean", "lo", "hi"])
    groups = weekly[keys].drop_duplicates().sort_values(keys) if keys else pd.DataFrame(index=[0])
    out = groups.merge(pd.DataFrame({"week": weeks}), how="cross").merge(weekly, on=[*keys, "week"], how="left")
    counts = out[parts].fillna(0).to_numpy(float).reshape(len(groups), len(weeks), len(parts)).cumsum(axis=1)
    counts[:, f.weeks:] = counts[:, f.weeks:] - counts[:, :-f.weeks]
    out[parts] = counts.reshape(-1, len(parts))
    out = finish(out.astype({p: int for p in parts if "sum" not in p})[[*keys, "week", *parts]])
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
