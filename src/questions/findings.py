"""The tools for findings: what is tracked, what can be asked, and any figure. Each takes a read-only connection, then its
inputs (scope.py), and returns what reply.render() writes out. The figures are those of the figures package."""
from dataclasses import replace
from typing import Annotated, Literal

import pandas as pd
from pydantic import Field

import config
from figures import actions as actions_, answers as answers_, ask, basis, columns as columns_, definitions, fields as fields_, metrics
from figures import inputs, jsonify, sources as sources_, windows
from questions import guide, scope
from questions.reply import Invalid, Link, carries_web_text, head, rows
from operations import status as ops
from storage import config_tables, health

MAIN = ("visibility", "share_of_voice", "domain_citation_rate", "ai_answer_rate")   # what get_overview opens with
SHOWN_PROMPTS = 5     # that a note names
NOT_ANALYSED = "(not analysed)"
EVERY_PROMPT = ("ai_answer_rate",)       # metrics that read every prompt, whatever `branded` says
FIGURES = ("k", "n", "rate", "mean", "lo", "hi", "prev_n", "prev_rate", "prev_mean", "change", "small", "by_construction",
           "page_id")   # the columns of a row that say how much; the others, of what
SHOWN_CHANGES = 30
SHOWN_ANSWERS = 10     # behind an action
KINDS = {"one": "one of a list", "yes_no": "yes or no", "several": "several from a list", "stances": "a stance per item",
         "number": "number", "text": "free text"}


# ---- get_overview ----------------------------------------------------------------------------------------------------

def get_overview(con):
    own = inputs.no_window(con)
    project, status = ops.project(con, own), ops.status(con)
    out = {"tracked": {k: project[k] for k in ("prompts", "non_branded", "ours", "our_other_brands", "competitors")}
           | {"engines": config.ENGINES, "countries": config.LOCATIONS},
           "collected": {k: project[k] for k in ("first_collected", "last_collected", "collections", "answers", "pages")},
           "collects_every": status["collect_every"], "next_collection": status["next_collection"],
           "running": status["enabled"], "under_way": health.under_way_line(con),
           "analyses": project["analyses"], "main_analysis": config_tables.main_analysis(con),
           "core_version": config.core_version(), "link": Link("/about")}
    if not project["collections"]:
        return {**out, "us": basis.us(own), "be_careful": [
            "No collection has ended yet, so there are no figures. Collections start once the pipeline is started in the "
            "settings app; get_health says whether it runs and how far it is."]}
    f = inputs.filters(con)
    found = ask.figures(con, f, list(MAIN))
    careful = [health.describe(r) for r in health.flagged(con, f.provider, f.window.start, f.window.end)]
    careful += health.unusually_low(con)
    if missing := [e for e in config.ENGINES if e not in project["engines"]]:
        careful.append(f"No answer from {', '.join(missing)} yet.")
    careful += _notes(con, f, found, list(MAIN))
    return {**head(f, compared=True), **out, "figures": rows(_shown(con, found["rows"])), "be_careful": careful,
            "next": "get_data_model lists what can be asked",
            **guide.point("For a review of this project: get_guide monthly_review.")}


# ---- get_data_model --------------------------------------------------------------------------------------------------

def get_data_model(con, item: Annotated[str | None, Field(
        description="one metric, analysis, field (<analysis>.<field>), action rule or term, in full")] = None):
    model = ask.data_model(con)
    if item:
        return _in_full(con, model, item)
    brands = config_tables.brands(con)
    return {
        "metrics": {m["key"]: m["short"] + (f" One figure per {m['per']}." if m["per"] else "") for m in model["metrics"]},
        "analyses": [{"analysis": a["analysis"], "main": a["main"], "about": a["about"], "fields": _listed(a)}
                     for a in model["analyses"]],
        "name_a_field": "<analysis>.<field>, or <analysis>.<field>=<value> for one value; of a stance, one item: "
                        "<analysis>.<field>.<item>; a number also with >=, <=, > or <",
        "split_by": [*model["by"], "any field that has split: true"], "filter_by": [
            "engines", "groups", "prompts", "branded", "brand", "site", "page", "fields"],
        "brands": {"ours": [b["name"] for b in brands if b["kind"] in config_tables.OWN_KINDS],
                   "competitors": [b["name"] for b in brands if b["kind"] == "competitor"]},
        "rules": list(definitions.RULES), "terms": list(definitions.TERMS),
        "next": "with item: one of these in full, with what it and its values mean"}


def _listed(analysis, meanings=False):
    """The fields of an analysis for a list: an item of a stance only under its field; what each means only for the main
    analysis unless `meanings`, so that the list stays short with several."""
    items = {i for x in analysis["fields"] for i in x["items"]}
    fields = [_field(x) for x in analysis["fields"] if x["name"] not in items]
    return fields if meanings or analysis["main"] else [{k: v for k, v in x.items() if k != "means"} for x in fields]


def _field(x, full=False):
    """A field as a reply shows it; full: also what its values and items mean."""
    e = x["explanation"]
    out = {"field": x["name"], "kind": KINDS[x["kind"]], "means": e.get("text"), "values": x["values"],
           "items": x["items"], "split": x["split"], "test_score": x["evaluated"] or "not tested"}
    if full:
        out |= {"counted_as": x["counted_as"], "filter_with": x["filter"], "values_mean": e.get("values"),
                "items_mean": e.get("keys")}
    return {k: v for k, v in out.items() if v not in (None, [], {})}


def _in_full(con, model, item):
    for kind, known in (("metric", definitions.METRICS), ("rule", definitions.RULES), ("term", definitions.TERMS)):
        if item in known:
            return {kind: item, **{k: v for k, v in vars(known[item]).items() if v}}
    for a in model["analyses"]:
        if item == a["analysis"]:
            return {"analysis": item, "main": a["main"], "about": a["about"], "fields": _listed(a, True),
                    "next": "with item: one field, with what its values mean"}
    if "." in item:
        full = fields_.find(con, item.split("=")[0]).full
        return next(_field(x, True) for a in model["analyses"] for x in a["fields"] if x["name"] == full)
    raise Invalid(f"nothing is called {item!r}. Metrics: {', '.join(m['key'] for m in model['metrics'])}. Analyses: "
                  f"{', '.join(a['analysis'] for a in model['analyses']) or 'none'}. Rules: {', '.join(definitions.RULES)}. "
                  f"Terms: {', '.join(definitions.TERMS)}")


# ---- get_figures -----------------------------------------------------------------------------------------------------

def get_figures(con, measures: Annotated[list[str], Field(min_length=1, description=(
                    f"metrics ({', '.join(metrics.METRICS)}) or analysis fields: "
                    "<analysis>.<field> for every value, with =<value> for one"))],
                by: Annotated[list[str] | None, Field(max_length=2, description=(
                    f"split by up to two of: {', '.join(ask.BY)}, or an analysis field"))] = None,
                about: Annotated[Literal["answers", "pages"], Field(description=(
                    "analysis fields: read on the answers, or on the web pages they cite"))] = "answers",
                compare: Annotated[bool, Field(description="set against the window before (not with by week)")] = True,
                sort: Annotated[Literal["rate", "change"] | None, Field(description=(
                    "rate: highest first; change: significant changes first"))] = None,
                limit: scope.Limit = 40, from_row: scope.FromRow = 0, branded: scope.Branded = "non-branded",
                engines: scope.Engines = None, groups: scope.Groups = None, prompts: scope.Prompts = None,
                brand: scope.WhoseBrand = None, site: scope.Site = None, page: scope.Page = None,
                fields: scope.Fields = None, weeks: scope.Weeks = 4, end: scope.End = None,
                provider: scope.Provider = None, perspective: scope.Perspective = None):
    f = inputs.filters(con, weeks, end, provider, perspective, engines, groups, prompts, branded, brand, site, page, fields)
    by = by or []
    found = ask.figures(con, f, measures, by, about, compare)
    compared = "change" in found["rows"]
    out = {**head(f, compared, engines=engines, groups=groups, prompts=prompts, brand=brand, site=site, page=page,
                  fields=fields),
           **({"measure": measures[0]} if len(measures) == 1 else {}),
           **({"about": "the cited pages, not the answers"} if about == "pages" else {})}
    if measures == ["visibility"] and by and set(by) <= {"prompt", "engine"} and "prompt" in by and not (brand or site or page
                                                                                                         or fields):
        out["link"] = Link(inputs.address("/prompts", weeks=weeks, end=f.end, provider=provider, perspective=perspective,
                                          engines=engines, groups=groups, prompts=prompts,
                                          branded=None if branded == "non-branded" else branded))
    if compared:
        out["significant_changes"] = _changes_in_words(con, found["significant"], len(measures) > 1)
        out["changes_tested"] = found["tests"]
    df = _shown(con, found["rows"], len(measures) > 1)
    df = _sorted(df, sort) if sort else _ordered(df, by)
    out |= guide.point(out.get("significant_changes") and "Before saying why a figure moved: get_guide why_it_moved.",
                       ("brand" in by or brand) and "For us against competitors: get_guide competitors.")
    out |= {"notes": _notes(con, f, found, measures, by), "rows": rows(df, limit, from_row)}
    return carries_web_text(out) if _reads_text(con, measures) else out


def _shown(con, df, name_measure=True):
    """The rows as a reply shows them: prompts and pages named, and nothing said that says nothing."""
    df = df.drop(columns=[c for c in ("prev_k", *([] if name_measure else ["measure"])) if c in df])
    if "prompt" in df:
        df["prompt"] = df["prompt"].map(inputs.prompt_names(con))
    if "page_id" in df:
        df.insert(df.columns.get_loc("page_id") + 1, "url", df["page_id"].map(dict(
            con.execute("SELECT id, url FROM pages").fetchall())))
    for flag in ("small", "by_construction"):
        df[flag] = pd.Series([True if x else None for x in df[flag]], index=df.index, dtype=object)
    return df


KEPT = ("measure", "item", "prompt", "group", "engine")   # what a figure is of, that keeps its order


def _ordered(df, by):
    """The rows in the order they are read when none is asked for: prompts, groups, engines and measures as they come;
    brands, sites, pages and what an analysis found by their value, highest first, within what is before them (our brands
    as one ahead of each). By the first measure, so that several keep one order. A figure by week is left as it is."""
    if df.empty or "week" in by:
        return df
    keys = [k for k in ("measure", "item") if k in df]
    keys += [k for k in ("brand", "site", "page_id") if k in df and k not in by]
    keys += [*by, *(["value"] if "value" in df and "value" not in by else [])]
    n = df["n"].astype(float)
    k = df["k"].astype(float) if "k" in df else df["mean"].astype(float) * n
    if "mean" in df:
        k = k.fillna(df["mean"].astype(float) * n)
    counted = df.assign(_k=k, _n=n)
    first = counted[counted["measure"] == counted["measure"].iloc[0]] if "measure" in df else counted
    order = pd.DataFrame(index=df.index)
    for i, key in enumerate(keys):
        seen = pd.factorize(df[key])[0]
        if key not in KEPT:
            within = [x for x in keys[:i] if x != "measure"] + [key]
            sums = first.groupby(within, dropna=False, sort=False)[["_k", "_n"]].sum().reset_index()
            found = df[within].merge(sums, on=within, how="left").set_index(df.index)
            order[f"{i}total"] = ~(df[key] == basis.US) if key == "brand" else True
            order[f"{i}rate"] = -(found["_k"] / found["_n"])
            order[f"{i}n"] = -found["_n"]
        order[f"{i}seen"] = seen
    return df.loc[order.sort_values(list(order.columns), kind="stable").index] if keys else df


def _sorted(df, sort):
    if df.empty:
        return df
    value = df["rate"] if "rate" in df else pd.Series(float("nan"), index=df.index)
    before = df["prev_rate"] if "prev_rate" in df else value
    if "mean" in df:
        value = value.astype(float).fillna(df["mean"].astype(float))
        before = before.astype(float).fillna(df["prev_mean"].astype(float)) if "prev_mean" in df else value
    if sort == "rate":
        order = pd.DataFrame({"a": -value.astype(float)})
        if "brand" in df:
            order["b"] = df["brand"] != basis.US   # before a brand of ours that says the same
    elif "change" not in df:
        raise Invalid("sort by change needs compare, and no split by week")
    else:
        order = pd.DataFrame({"a": ~df["change"].isin((ask.UP, ask.DOWN)),
                              "b": -(value.astype(float) - before.astype(float)).abs()})
    return df.loc[order.sort_values(list(order.columns), kind="stable").index]


def named(row, but=()):
    """What a row of figures is about: its measure, value, brand and splits, in the reply's order; `but` some."""
    return " · ".join(str(v) for k, v in row.items() if k not in FIGURES and k not in but)


def _changes_in_words(con, df, name_measure):
    """Every significant change as a sentence, however many rows were asked for (SHOWN_CHANGES of them)."""
    if df.empty:
        return []
    df = _shown(con, df.copy(), name_measure)

    def line(r):
        average = "mean" in r and pd.notna(r["mean"])
        then, now = (f"{r['prev_mean']:.2f}", f"{r['mean']:.2f}") if average else (f"{r['prev_rate']:.1%}", f"{r['rate']:.1%}")
        what = named({k: v for k, v in r.items() if pd.notna(v)})
        return f"{what + ': ' if what else ''}{r['change']}, {then} to {now}"
    lines = [line(r) for r in df.head(SHOWN_CHANGES).to_dict("records")]
    return lines + ([f"and {len(df) - SHOWN_CHANGES} more: sort by change"] if len(df) > SHOWN_CHANGES else [])


def _notes(con, f, found, measures, by=()):
    """What to know before reading these figures, as sentences: those of ask.figures(), and what a reader of the pages
    sees around them."""
    notes = list(found["notes"])
    if any(m in EVERY_PROMPT for m in measures) and f.branded is not None:
        notes.append(f"{', '.join(m for m in measures if m in EVERY_PROMPT)} counts every prompt, those naming us included.")
    if "week" in by:
        notes.append(f"Each week's figure is over the {f.weeks} weeks ending with it.")
        notes += [f"{m} starts in the week of {week}: no earlier answer was read for it." for m, week in found["starts"].items()]
    if f.branded == 1 and any(metrics.METRICS[m].unit == metrics.BRAND for m in measures if m in metrics.METRICS):
        notes.append(f"These prompts name {basis.us(f)}, so their answers name it by construction.")
    if f.branded == 0 and ("brand" in by or f.brands):
        if both := answers_.comparing(con, f, [b for b in f.brands or () if b != basis.us(f)]):
            names = inputs.prompt_names(con)
            notes.append("Not in these figures: the prompts that ask to compare us with a competitor. For who is preferred, read "
                         f"their answers too (find_answers, prompts): {'; '.join(names[i] for i in both[:SHOWN_PROMPTS])}"
                         + (f"; and {len(both) - SHOWN_PROMPTS} more" if len(both) > SHOWN_PROMPTS else ""))
    if "change" in found["rows"]:
        if len(found["rows"]) and (found["rows"]["change"] == ask.NOTHING_EARLIER).all():
            notes.append("The window before has no answers to compare with.")
        said = dict.fromkeys(definitions.setup_text(changes, analysis) for key, analysis in _read_as(measures)
                             if (changes := windows.setup_changes(con, f, key, analysis)))
        notes += [s.replace("**", "") for s in said]
    return notes


def _read_as(measures):
    """The (metric, analysis) windows.setup_changes() knows each measure by: a field, by the prompts its analysis was on
    for."""
    return dict.fromkeys((m, None) if m in metrics.METRICS else (None, m.split(".")[0]) for m in measures)


def _reads_text(con, measures):
    return any(m not in metrics.METRICS and fields_.ask(con, m).field.kind == "text" for m in measures)


# ---- get_sources -----------------------------------------------------------------------------------------------------

def get_sources(con, view: Annotated[Literal["sites", "pages", "mix", "gaps"], Field(description=(
                    "sites; pages; mix: share of ours, competitors' and others' per engine; gaps: the most used outside pages "
                    "and which brands each names"))] = "sites",
                columns: Annotated[list[str] | None, Field(description=(
                    "views pages and gaps: analysis fields to show, as read on the page itself"))] = None,
                sort: Annotated[Literal["answers", "name"], Field(description="most used first, or by name")] = "answers",
                limit: scope.Limit = 25, from_row: scope.FromRow = 0, branded: scope.Branded = "non-branded",
                engines: scope.Engines = None, groups: scope.Groups = None, prompts: scope.Prompts = None,
                brand: scope.Brand = None, site: scope.Site = None, page: scope.Page = None, fields: scope.Fields = None,
                weeks: scope.Weeks = 4, end: scope.End = None, provider: scope.Provider = None,
                perspective: scope.Perspective = None):
    if branded == "both":
        raise Invalid("sources are read for the prompts that name us or for those that don't: ask for one, then the other; "
                      "find_pages lists the pages of both, counted apart")
    if columns and view not in ("pages", "gaps"):
        raise Invalid("columns are read on a page: take view pages or gaps")
    f = inputs.filters(con, weeks, end, provider, perspective, engines, groups, prompts, branded, brand, site, page, fields)
    last = from_row + limit if sort == "answers" else None
    if view == "sites":
        df = sources_.top_domains(con, f, limit=last)
        df, total, name = df.rename(columns={"domain": "site", "group": "site_type"}), df.attrs.get("total", 0), "site"
    elif view == "pages":
        df = sources_.top_pages(con, f, limit=last)
        total, name = df.attrs.get("total", 0), "url"
        df = df.rename(columns={"group": "site_type", "tracked_brands": "brands_named"}).drop(
            columns=["domain", "prompts"], errors="ignore")
    elif view == "gaps":
        df, name = sources_.gaps(con, f), "url"
        total = len(df)
    else:
        df = sources_.mix(con, f).rename(columns={"group": "site_type"})
        total, name = len(df), None
    if sort == "name" and name:
        df = df.sort_values(name, ignore_index=True)
    if total and from_row >= total:
        raise Invalid(f"from_row {from_row} is past the end: there are {total} rows, counted from 0")
    df = df.iloc[from_row:from_row + limit]
    if view in ("pages", "gaps"):
        df = with_columns(con, df, columns, "text_id", "page").drop(columns="text_id", errors="ignore")
    out = {**head(f, engines=engines, groups=groups, prompts=prompts, brand=brand, site=site, page=page, fields=fields),
           "view": view, "answers_citing_a_source": len(basis.answers_citing(con, f)),
           **guide.point(view == "gaps" and f"Before advising on these: get_guide {guide.RULE_TOPICS['get_onto_page']}."),
           **notes_of(columns_.unread_notes(con, inputs.field_names(fields), basis.answers(con, replace(f, fields=None))["answer_id"],
                                   "answer")),
           "rows": rows(df, start=from_row, total=total)}
    return carries_web_text(out) if columns else out


def with_columns(con, df, columns, item, item_type):
    """The frame with a column per analysis field (figures/columns.py) of the answers or page texts its column `item`
    names; NOT_ANALYSED where the analysis hasn't read one, which is something else than finding nothing."""
    df = df.copy()
    for name in dict.fromkeys(columns or []):
        asked = fields_.ask(con, name)
        said = columns_.column(con, asked, df[item].dropna(), item_type)
        read = columns_.read_by(con, asked.field.analysis, df[item].dropna(), item_type)
        df[name] = pd.Series([None if pd.isna(i) else said.get(int(i), None if int(i) in read else NOT_ANALYSED)
                              for i in df[item]], index=df.index, dtype=object)
    return df


def notes_of(notes):
    return {"notes": notes} if notes else {}


# ---- get_actions -----------------------------------------------------------------------------------------------------

def get_actions(con, type: Annotated[str | None, Field(description=f"one of {', '.join(actions_.TYPES)}")] = None,
                rule: Annotated[str | None, Field(description="one rule's key")] = None,
                limit: scope.Limit = 10, from_row: scope.FromRow = 0, engines: scope.Engines = None,
                groups: scope.Groups = None, prompts: scope.Prompts = None, brand: scope.Brand = None,
                site: scope.Site = None, page: scope.Page = None, fields: scope.Fields = None, weeks: scope.Weeks = 4,
                end: scope.End = None, provider: scope.Provider = None, perspective: scope.Perspective = None):
    if type and type not in actions_.TYPES:
        raise Invalid(f"unknown type {type!r}: {', '.join(actions_.TYPES)}")
    if rule and rule not in actions_.RULES:
        raise Invalid(f"unknown rule {rule!r}: {', '.join(actions_.RULES)}")
    f = inputs.filters(con, weeks, end, provider, perspective, engines, groups, prompts, "non-branded", brand, site, page, fields)
    df = actions_.actions(con, f)
    off, by_rule = df.attrs["rules_off"], df["rule"].value_counts().to_dict()
    df = df[(df["rule"] == rule if rule else True) & (df["type"] == type if type else True)] if rule or type else df
    listed = [{"rule": a["rule"], "type": a["type"], "title": a["title"], "why": a["detail"], "facts": a["facts"],
               "step": actions_.STEPS[a["rule"]][0], "check": actions_.STEPS[a["rule"]][1], "score": a["score"],
               "prompts": a["prompts"], "engines": a["engines"],
               "answers": a["answers"], "answer_ids": list(a["answer_ids"])[:SHOWN_ANSWERS], "page_id": a["page_id"],
               "url": a["url"]} for a in jsonify.records(df)[0]]
    given = dict(weeks=weeks, end=f.end, provider=provider, perspective=perspective, engines=engines, groups=groups,
                 prompts=prompts, brand=brand, site=site, page=page, fields=fields)
    for a, found in list(zip(listed, df.to_dict("records")))[from_row:from_row + limit]:
        a["link"] = _all_answers(con, found, given)
    shown = rows(listed, limit, from_row)
    out = {**head(f, engines=engines, groups=groups, prompts=prompts, brand=brand, site=site, page=page, fields=fields),
           **guide.before_advice([a["rule"] for a in shown.rows]),
           "not_in_this_list": [f"{x['rule']} ({definitions.RULES[x['rule']].short}): {x['plain']}" for x in off],
           "actions_per_rule": by_rule, "rows": shown}
    return carries_web_text(out) if any(a["rule"] == "counter_risk" for a in out["rows"].rows) else out   # quotes the risk


def _all_answers(con, action, given):
    """The web page listing exactly an action's answers, None when no filter of the list says which they are: `given`, the
    filters of the actions, narrowed to what the action is about."""
    if action["subject"] == "page":
        about = {"page": [int(action["page_id"])]}
    elif action["subject"] == "domain":
        about = {"site": [action["domain"]]}
    else:
        about = {"prompts": [int(action["number"])], "engines": [action["engine"]]}
    asked = {**given, **about, "branded": "non-branded"}
    if answers_.ids(con, inputs.filters(con, **asked)) != set(action["answer_ids"]):
        return None
    return Link(inputs.address("/answers", **asked))


TOOLS = [get_overview, get_data_model, get_figures, get_sources, get_actions]
