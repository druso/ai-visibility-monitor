"""Any figure: metrics and the fields of the LLM analyses, split by up to two things, filtered, and set against the window
before (docs/llm_analysis.md, "Asking for a field"). figures() answers a question, data_model() says what can be asked. A
question that can't be answered raises fields.CannotAnswer, whose message says what to ask instead.

The answer holds what a reader must know beside the figures: what changed significantly and out of how many tests, how
many figures rest on enough answers, how many answers no analysis has read, whether the two windows were read by
different versions of an analysis, and when a field starts."""
from dataclasses import replace

import pandas as pd

from figures import basis, definitions, fields, metrics, splits, stats, windows
from figures import analyses as qa
from figures.fields import CannotAnswer
from storage import config_tables

BY = {"engine": "engine", "group": "group_code", "prompt": "prompt_id", "week": "week", "brand": "brand", "site": "site",
      "site_type": "site_type"}
WHOLE = ("engine", "group", "prompt", "week")          # splits that say nothing about what an answer holds
UP, DOWN, SAME = "up", "down", "not significant"
NO_TEST, TOO_FEW = "no test of change for this measure", "too few answers to test a change"
NOTHING_EARLIER = "no earlier figure"
TESTED = (UP, DOWN, SAME)
CANNOT_SPLIT = {"stances": "name one of its items", "number": "ask for a share past a threshold, or filter on it",
                "text": "its values are not fixed"}


def figures(con, f, measures, by=(), about="answers", compare=True):
    """The figures of these measures (metric keys, or `<analysis>.<field>`, alone, with a value or a threshold), split by
    up to two of BY or a field. about: `answers`, or `pages`, the cited page texts. compare: against the window before
    (never by week, nor for pages).

    {rows, significant (those that went up or down), tests (how many were made), cells: {total, large}, left_out: [{analysis,
    items, analysed}], versions: [{analysis, now, before, differ}], starts: {measure: first week}, overlapping: [splits],
    notes: [texts]}. rows, one figure each: measure, value and item (of a field), the brand, site or page, the splits, k,
    n, rate or mean, lo, hi, small, by_construction and, when compared, prev_n, prev_rate or prev_mean and change (UP, DOWN,
    SAME, NO_TEST, TOO_FEW, NOTHING_EARLIER)."""
    asked = _asked(con, measures)
    by = _splits(con, by, asked)
    used = _analyses(asked, by, f)
    _allowed(con, f, asked, by, about, used)
    compare = compare and "week" not in by and about == "answers"
    parts, starts = [], {}
    for name, a in asked.items():
        part = _measure(con, f, name, a, by, about, compare)
        if "week" in by and not isinstance(a, str) and len(part):
            starts[name] = part["week"].min()
        parts.append(part.assign(measure=name, by_construction=_by_construction(con, f, a, by, part)))
    rows = pd.concat([p for p in parts if len(p)] or parts[:1], ignore_index=True)
    rows = rows.rename(columns={BY[b]: b for b in by if b in BY})
    rows["small"] = rows["n"] < stats.MIN_N
    if compare:
        rows["change"] = _changes(rows)
    order = ["measure", "item", "value", "brand", "site", "page_id", *by, "k", "n", "rate", "mean", "lo", "hi", "prev_k",
             "prev_n", "prev_rate", "prev_mean", "change", "small", "by_construction"]
    rows = rows[[c for c in dict.fromkeys(order) if c in rows]]
    changed = rows[rows["change"].isin((UP, DOWN))] if compare else rows.iloc[0:0]
    out = {"rows": rows, "significant": changed.reset_index(drop=True),
           "tests": int(rows["change"].isin(TESTED).sum()) if compare else 0,
           "cells": {"total": len(rows), "large": int((~rows["small"]).sum())},
           "left_out": [_left_out(con, f, a, about) for a in used],
           "versions": [_versions(con, f, a) for a in used] if compare else [], "starts": starts,
           "overlapping": [b for b in by if b in splits.OVERLAPPING and not _is_unit(asked, b)
                           or "." in b and fields.find(con, b).kind == "several"]}
    return {**out, "notes": _notes(out, by, asked, about)}


def _asked(con, measures):
    """{name: metric key or fields.Asked}."""
    if not measures:
        raise CannotAnswer(f"name at least one measure: a metric ({', '.join(metrics.METRICS)}) or <analysis>.<field>")
    out = {}
    for m in measures:
        if m not in metrics.METRICS and "." not in m:
            raise CannotAnswer(f"unknown measure {m!r}: a metric ({', '.join(metrics.METRICS)}) "
                               "or <analysis>.<field>")
        out[m] = m if m in metrics.METRICS else fields.ask(con, m)
    return out


def _splits(con, by, asked):
    by = tuple(dict.fromkeys(by))
    if len(by) > 2:
        raise CannotAnswer(f"at most two splits, not {len(by)}")
    out = []
    for name in by:
        if name in BY:
            out.append(name)
            continue
        if "." not in name:
            raise CannotAnswer(f"unknown split {name!r}: {', '.join(BY)}, or <analysis>.<field>")
        if any(op in name for op in fields.OPERATORS):
            raise CannotAnswer(f"split by the field, without a value: {name!r}; to keep one value, filter on it")
        field = fields.find(con, name)
        if not field.splits:
            raise CannotAnswer(f"{field.full} can't split a figure: {CANNOT_SPLIT[field.kind]}")
        if any(not isinstance(a, str) and field.full in {x.full for x in (a.field, *a.field.items)} for a in asked.values()):
            raise CannotAnswer(f"{field.full} is measured and split by itself: split by something else")
        out.append(field.full)
    return tuple(out)


def _analyses(asked, by, f):
    """The analyses a question reads, for its measures, splits and filters."""
    names = [a.field.analysis for a in asked.values() if not isinstance(a, str)]
    names += [b.split(".")[0] for b in by if "." in b] + [c.asked[0].field.analysis for c in f.fields or ()]
    return list(dict.fromkeys(names))


def _allowed(con, f, asked, by, about, used):
    if about not in ("answers", "pages"):
        raise CannotAnswer("about: 'answers' or 'pages'")
    keys = [a for a in asked.values() if isinstance(a, str)]
    if f.branded is None and (rates := [k for k in asked if asked[k] != "ai_answer_rate"]):
        raise CannotAnswer(f"{', '.join(rates)}: the prompts that name us and those that don't are never pooled; ask for "
                           "one, then the other")
    for a in used:
        if not metrics.analysis_applies(con, f, a):
            about_ = ", ".join(metrics.analysis_about(con, a))
            raise CannotAnswer(f"{a} reads how content presents {about_}: its figures mean nothing from the perspective of "
                               f"{f.perspective}. Take {basis.US!r} or {about_} as perspective")
    if about == "pages":
        if keys:
            raise CannotAnswer(f"{', '.join(keys)}: a metric counts answers; about pages, ask for an analysis's field")
        if bad := [b for b in by if b in BY and b not in splits.OF_PAGES]:
            raise CannotAnswer(f"pages can't be split by {', '.join(bad)}: {', '.join(splits.OF_PAGES)} or a field")
        return
    says = [b for b in by if b not in WHOLE] + [w for w, v in (("brands", f.brands), ("sites", f.sites), ("pages", f.pages),
                                                               ("fields", f.fields)) if v]
    for key in keys:
        fn = metrics.METRICS[key]
        rest = [s for s in says if not (fn.unit and s in (fn.unit[0], fn.unit[1]))]
        if fn.every_reply and rest:
            raise CannotAnswer(f"{key} counts replies without an answer too, which say nothing of {', '.join(rest)}: "
                               f"split and filter it by {', '.join(WHOLE)}")
        if fn.unit and fn.unit != metrics.BRAND and fn.unit[0] not in by and not getattr(f, fn.unit[1]):
            raise CannotAnswer(f"{key} needs {fn.unit[1]} to look at" + (", or a split by site" if fn.unit[0] == "site" else ""))


def _is_unit(asked, name):
    """Whether a split is what every measure has a row of anyway (visibility by brand)."""
    return all(isinstance(a, str) and metrics.METRICS[a].unit and metrics.METRICS[a].unit[0] == name for a in asked.values())


def _measure(con, f, name, asked, by, about, compare):
    """The rows of one measure. A metric with a row per brand, site or page takes the filter of that name as whose figure
    it is, and gives us when no brand is named."""
    columns, kw, keys = [BY.get(b, b) for b in by], {}, []
    if isinstance(asked, str):
        fn = metrics.METRICS[asked]
        if fn.unit:
            unit, wanted = fn.unit
            columns, keys = [c for c in columns if c != unit], [unit]
            if fn.unit == metrics.BRAND:
                brands = tuple(dict.fromkeys(basis.us(f) if b == basis.US else b for b in f.brands or ()))
                kw[wanted] = brands or (None if "brand" in by else (basis.us(f),))
                f = replace(f, brands=None)
            else:
                kw[wanted] = getattr(f, wanted)
                f = replace(f, **{wanted: None})
    else:
        fn, item_type = metrics.field_values, "answer" if about == "answers" else "page"
        kw, keys = {"asked": asked, "item_type": item_type}, [] if _is_average(asked) else ["value"]
        keys += ["item"] if asked.field.kind == "stances" else []
        if asked.field.kind == "text" and not asked.op:   # the same values in both windows and every week
            kw["values"] = metrics.top_values(con, f, asked.field, item_type)
    if "week" in columns:
        df = windows.trend(fn, con, f, by=tuple(c for c in columns if c != "week"), **kw)
        if not isinstance(asked, str) and len(df):   # before the first answer that could have it there is no figure
            own = [k for k in keys if k in df]
            first = df[df["n"] > 0].groupby(own)["week"].min() if own else df.loc[df["n"] > 0, "week"].min()
            df = df[df["week"] >= (df.set_index(own).index.map(first) if own else first)]
        return df
    if compare:
        return windows.compare(fn, con, f, key_cols=[*keys, *columns], by=tuple(columns), **kw)
    return fn(con, f, by=tuple(columns), **kw)


def _is_average(asked):
    return asked.field.kind == "number" and asked.op is None


def _by_construction(con, f, asked, by, rows):
    """Which of the rows can only be as they are: our visibility among answers an analysis of us read, the citation of
    our sites among answers citing one, a field among answers filtered on it."""
    no = pd.Series(False, index=rows.index)
    if rows.empty:
        return no
    if asked == "visibility":
        own = [n for n, b in ((b["name"], b) for b in config_tables.brands(con)) if b["kind"] in config_tables.OWN_KINDS]
        for analysis in _analyses({}, by, f):
            about = metrics.analysis_about(con, analysis)
            if about:
                no |= rows["brand"].map(lambda b: about == [b] or b == basis.US and set(about) <= set(own)).astype(bool)
    elif asked == "domain_citation_rate":
        if "site" in by:
            no |= rows["site"].isin(basis.our_sites(con, f, rows["site"].unique()))
        if f.sites and basis.our_sites(con, f, f.sites) == set(f.sites):
            no |= True
    elif not isinstance(asked, str):
        for c in f.fields or ():
            field = c.asked[0].field
            if field.kind != "several" and field.full in {x.full for x in (asked.field, *asked.field.items)}:
                no |= rows["item"].map(lambda i: field.name.endswith(f".{i}")).astype(bool) if "item" in rows else True
            elif field.full == asked.field.full and len(c.asked) == 1:
                no |= rows["value"] == c.asked[0].value
    return no


def _changes(rows):
    """What each row's change says, in words."""
    none = rows["measure"].isin(metrics.NO_INTERVAL) | rows["by_construction"]
    few = rows["small"] | (rows["prev_n"] < stats.MIN_N)
    return [NOTHING_EARLIER if not prev else NO_TEST if never else TOO_FEW if short else
            change if change in (UP, DOWN) else SAME
            for prev, never, short, change in zip(rows["prev_n"], none, few, rows["change"])]


def _read(con, f, analysis, item_type="answer"):
    """{version: how many items of the base set have its output counting}."""
    sql, params = qa.items_sql(f, analysis, item_type)
    return {v: int(n) for v, n in con.execute(f"SELECT version, COUNT(*) FROM ({sql}) i GROUP BY version", params)}


def _unfiltered(f):
    """The filters without those on fields: what an analysis could have read."""
    return replace(f, fields=None)


def _left_out(con, f, analysis, about):
    base = _unfiltered(f)
    total = len(basis.answers(con, base)) if about == "answers" else len(splits.pages(con, base))
    read = _read(con, base, analysis, "answer" if about == "answers" else "page")
    return {"analysis": analysis, "items": total, "analysed": sum(read.values())}


def unread(con, f, names, about="answers"):
    """{analysis: how many answers or pages there are} of those among `names` that have read none of them."""
    return {x["analysis"]: x["items"] for x in (_left_out(con, f, name, about) for name in names)
            if x["items"] and not x["analysed"]}


def _versions(con, f, analysis):
    """Which versions read the two windows; differ: not one and the same."""
    now, before = _read(con, f, analysis), _read(con, f.previous(), analysis)
    return {"analysis": analysis, "now": now, "before": before, "differ": bool(before) and len(now | before) > 1}


def _notes(out, by, asked, about):
    """What to know before reading the figures, as sentences."""
    notes, cells = [], out["cells"]
    if cells["total"] and cells["large"] < cells["total"]:
        what = "None" if not cells["large"] else f"Only {cells['large']}"
        notes.append(f"{what} of the {cells['total']} figures rest{'s' if cells['large'] == 1 else ''} on {stats.MIN_N} "
                     f"{about} or more"
                     + ("." if cells["large"] else ": " + ("take one split, or " if len(by) == 2 else "take ")
                        + "a longer window."))
    for v in out["versions"]:
        if v["differ"]:
            def said(read):
                return ", ".join(f"{n} by {version}" for version, n in read.items())
            notes.append(f"{v['analysis']} changed between the two windows: now {said(v['now']) or 'none read'}; before "
                         f"{said(v['before'])}. Part of a change can come from that.")
    for x in out["left_out"]:
        if x["analysed"] < x["items"]:
            notes.append(f"{x['analysis']} has read {x['analysed']} of the {x['items']} {about}: its figures are out of "
                         "those.")
    if out["overlapping"]:
        notes.append(f"One of the {about} can be in several groups of {' and '.join(out['overlapping'])}: the counts add up "
                     "to more than the total.")
    if out["tests"] > 1 and len(out["significant"]):
        notes.append(f"{len(out['significant'])} of {out['tests']} changes tested are significant; about 1 in "
                     f"{round(1 / stats.ALPHA)} would be by chance.")
    if about == "pages":
        notes.append("No change is tested for pages: the same page is often cited in both windows.")
    if out["rows"]["by_construction"].any():
        notes.append("Some figures can only be what they are (by_construction): what the answers were chosen for.")
    return notes


# ---- What can be asked -----------------------------------------------------------------------------------------------

COUNTED_AS = {"one": "share of each value", "yes_no": "share of yes", "several": "share of items with each value",
              "stances": "share of each value, per item", "number": "average; with a threshold, share past it",
              "text": "most frequent values"}
FILTERS = ("engines", "groups", "prompts", "branded", "brands", "sites", "pages", "fields")


def data_model(con):
    """What figures() takes: {metrics: [{key, name, short, per, splits}], analyses: [{analysis, about, main, fields:
    [{name, kind, values, items, counted_as, split, filter, explanation, evaluated}]}], by, filters}. evaluated: the pass
    rate on the test cases, None when it wasn't tested in its current version."""
    out = []
    main = config_tables.main_analysis(con)
    for (name,) in con.execute("SELECT name FROM current_analyses ORDER BY name").fetchall():
        explained = config_tables.checked_setting(con, f"explain.{name}") or {}
        current = next(iter(fields.versions(con, name).values()))
        out.append({"analysis": name, "main": name == main, "about": metrics.analysis_about(con, name),
                    "fields": [_described(con, name, x, explained) for x in current.values()]})
    return {"metrics": [{"key": k, "name": definitions.METRICS[k].name, "short": definitions.METRICS[k].short,
                         "per": fn.unit and fn.unit[0], "splits": list(WHOLE if fn.every_reply else BY)}
                        for k, fn in metrics.METRICS.items()],
            "analyses": out, "by": list(BY), "filters": list(FILTERS)}


def _described(con, analysis, field, explained):
    top = field.name.split(".")[0]
    e = explained.get(field.name) or explained.get(top) or {}
    return {"name": f"{analysis}.{field.name}", "kind": field.kind, "values": field.values and list(field.values),
            "items": [f"{analysis}.{x.name}" for x in field.items], "counted_as": COUNTED_AS[field.kind],
            "split": field.splits, "filter": [] if field.kind == "stances" else
            list(fields.OPERATORS) if field.kind == "number" else ["="],
            "explanation": e, "evaluated": qa.evaluated(con, analysis, field.name) or qa.evaluated(con, analysis, top)}
