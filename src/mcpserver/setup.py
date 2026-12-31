"""The tools for the set-up: each section of the configuration as it is and what needs attention in it, one analysis in
full, two analyses or versions side by side, and the change log. What only a deploy changes is shown, never a key."""
import json
from typing import Annotated, Literal

from pydantic import Field

from figures import analyses as analyses_, compare, inputs, metrics
from questions import scope
from questions.reply import MAX_PART, Invalid, Link, carries_web_text, head, part, rows
from operations import sections, setup
from storage import config_tables

QUOTING = ("jobs",)  # tables whose changes can quote an answer or a page: why a reply of the model was refused
NOTHING = "Nothing needs attention here."
NEXT = {"analyses": "get_analysis_setup: one in full; get_data_model: what its fields mean",
        "dashboards": "get_dashboard: one with its modules"}
KINDS = {"enum": "one of a list", "occurrence": "several from a list", "stances": "a stance per item",
         "strings": "names"}   # of the fields that compare.py compares
Section = Literal["brands", "prompts", "sites", "analyses", "actions", "schedule", "notes", "dashboards", "deployment"]
WebItem = Literal["answers", "pages"]


# ---- get_config ------------------------------------------------------------------------------------------------------

def get_config(con, section: Annotated[Section | None, Field(
                   description="none: the sections, with what needs attention in each")] = None,
               item: Annotated[str | None, Field(description="one brand, prompt (its number), site, analysis or dashboard")] = None,
               show: Annotated[Literal["values", "to_review"], Field(description=(
                   "values in use, or what needs attention: sites without a label, brands we may be missing, false matches "
                   "to confirm, test scores out of date, dashboards that name something gone"))] = "values",
               limit: scope.Limit = 30, from_row: scope.FromRow = 0):
    link = {"link": Link(inputs.address("/configuration" + (f"/{section}" if section else ""), item=item,
                                        show=None if show == "values" else show, from_row=from_row))}
    if section is None:
        if item:
            raise Invalid(f"in which section is {item!r}? One of {', '.join(sections.REVIEW)}")
        return {"sections": {s: review(con)[0] or [NOTHING] for s, review in sections.REVIEW.items()}, **link,
                "next": "with section: its values; with show to_review: the list behind a line"}
    if show == "values":
        out = sections.values(con, section, item)
        return {"section": section, **link, **out, **({"rows": rows(out["rows"], limit, from_row)} if "rows" in out else {}),
                **({"next": NEXT[section]} if section in NEXT else {})}
    if item:
        raise Invalid("to_review is about a whole section: leave item out")
    said, found = sections.REVIEW[section](con)
    names = [name for line in said for name in getattr(line, "names", [])]
    out = {"section": section, **link, "to_review": said or [NOTHING], **({"changed_since": names} if names else {}),
           **{k: rows(v, limit, from_row if k == "rows" else 0) for k, v in found.items() if len(v)}}
    return carries_web_text(out) if found else out


# ---- get_analysis_setup ----------------------------------------------------------------------------------------------

def get_analysis_setup(con, analysis: Annotated[str | None, Field(description="default: the main one")] = None,
                       version: Annotated[str | None, Field(description="default: the one in use")] = None,
                       include: Annotated[list[Literal["prompt", "schema", "versions", "scores", "test_cases"]] | None, Field(
                           description="default: prompt, versions, scores. One long text a call: prompt or schema")] = None,
                       compare_to: Annotated[str | None, Field(
                           description="another version: what differs from it to this one, instead of the prompt")] = None,
                       case: Annotated[str | None, Field(description="one test case in full, by its id")] = None,
                       limit: scope.Limit = 30, from_row: scope.FromRow = 0, from_char: scope.FromChar = 0,
                       max_chars: scope.MaxChars = MAX_PART):
    name = analysis or config_tables.main_analysis(con)
    if not name:
        raise Invalid("this project has no LLM analysis yet")
    known = _versions(con, name)   # {version: the day it became current}, the one in use first
    parts = setup.analysis_parts(con, name, _version(name, version, known) if version else None)
    out = {"analysis": name, "version": parts["version"], "in_use": parts["version"] == next(iter(known))}
    if case:
        return carries_web_text({**out, **_case(con, name, case, from_char, max_chars)})
    if compare_to:
        diff = setup.version_differences(con, name, _version(name, compare_to, known), parts["version"])
        fields = [{x["name"]: (x["kind"], x.get("values"), x.get("keys")) for x in analyses_.fields(con, name, v)}
                  for v in (compare_to, parts["version"])]
        return {**out, "compared_to": compare_to, "fields_added": sorted(fields[1].keys() - fields[0].keys()),
                "fields_gone": sorted(fields[0].keys() - fields[1].keys()),
                "fields_changed": sorted(k for k in fields[0].keys() & fields[1].keys() if fields[0][k] != fields[1][k]),
                "text": part(diff or "The two versions say the same.", from_char, max_chars),
                "text_is": f"what changed from {compare_to} (-) to {parts['version']} (+)"}
    include = include or ["prompt", "versions", "scores"]
    if {"prompt", "schema"} <= set(include):
        raise Invalid("include prompt or schema, one a call: each can be long")
    text = next((k for k in ("prompt", "schema") if k in include), None)
    if not from_char:
        out |= {"settings": parts["config"], "about": metrics.analysis_about(con, name)}
        if "versions" in include:
            out["versions"] = [{"version": v, "current_from": day} for v, day in known.items()]
        if "scores" in include:
            out["scores"] = _scores(con, name)
    if "test_cases" in include:
        out["test_cases"] = rows([_case_row(c) for c in config_tables.eval_cases(con, name)], limit, from_row)
        out["next"] = "case: one of them in full"
    if text:
        out |= {"text_is": text, "text": part(parts[text], from_char, max_chars)}
    return carries_web_text(out) if "test_cases" in include else out


def _versions(con, name):
    known = dict(setup.versions(con, name))
    if not known:
        every = [r[0] for r in con.execute("SELECT name FROM current_analyses ORDER BY name")]
        raise Invalid(f"no analysis {name!r}: {', '.join(every) or 'there is none yet'}")
    return known


def _version(name, version, known):
    if version not in known:
        raise Invalid(f"{name} has no version {version!r}: {', '.join(known)}")
    return version


def _scores(con, name):
    """Its test scores as published, with the version they are of."""
    s, about = config_tables.setting(con, f"eval.{name}"), setup.scores(con)[name]
    if not s:
        return "none: how reliable it is isn't known"
    return {"of_version": s.get("version"), "up_to_date": about["up_to_date"], "model": s.get("model"), "date": s.get("date"),
            "cases": s.get("cases"), "runs": s.get("runs"), "cases_passed": s.get("case_pass"), "by_field": s.get("fields")}


def _case_row(c):
    return {"case": c["id"], "read_as": c["item_type"], "tests": c.get("problem"), "control": c.get("control"),
            "expected": json.dumps(c["expect"], ensure_ascii=False), "characters": len(c["text"])}


def _case(con, name, case, from_char, max_chars):
    found = config_tables.eval_cases(con, name)
    c = next((c for c in found if c["id"] == case), None)
    if c is None:
        raise Invalid(f"{name} has no test case {case!r}: include test_cases lists its {len(found)}")
    more = {k: v for k, v in c.items() if k not in ("id", "text", "front", "expect", "item_type")}
    return {**_case_row(c), **({} if from_char else {k: v for k, v in more.items() if v}),
            "text": part(c["text"], from_char, max_chars), "text_is": "what the analysis is given to read"}


# ---- compare_analyses ------------------------------------------------------------------------------------------------

def compare_analyses(con, first: Annotated[str, Field(description="an analysis, or one of its versions: <analysis>@<version>")],
                     second: Annotated[str, Field(description="the other one, or another version of the same")],
                     field: Annotated[str | None, Field(description=(
                         "one field in full: its values side by side, and each item they read differently, with quotes"))] = None,
                     about: Annotated[WebItem, Field(description="read on the answers, or on the pages they cite")] = "answers",
                     limit: scope.Limit = 20, from_row: scope.FromRow = 0, branded: scope.BrandedList = "both",
                     engines: scope.Engines = None, groups: scope.Groups = None, prompts: scope.Prompts = None,
                     brand: scope.Brand = None, site: scope.Site = None, page: scope.Page = None,
                     fields: scope.Fields = None, weeks: scope.Weeks = 4, end: scope.End = None,
                     provider: scope.Provider = None, perspective: scope.Perspective = None):
    sides = [_side(con, name) for name in (first, second)]
    if sides[0] == sides[1]:
        raise Invalid(f"first and second are the same: name another analysis, or a version of {sides[0][0]}: "
                      f"{', '.join(_versions(con, sides[0][0]))}")
    f = inputs.filters(con, weeks, end, provider, perspective, engines, groups, prompts, branded, brand, site, page, fields)
    item_type = about.removesuffix("s")
    items, found, others, table = compare.summary(con, f, first, second, item_type)
    if field and field not in found:
        raise Invalid(f"no field {field!r} in both: {', '.join(found) or 'they share none'}")
    out = {**head(f, engines=engines, groups=groups, prompts=prompts, brand=brand, site=site, page=page, fields=fields),
           **{k: f"{a} {v}" for k, (a, v) in zip(("first", "second"), sides)}, "about": about, "read_by_both": len(items)}
    if items.empty:
        out["note"] = f"No {about} of this window were read by both. An earlier version keeps only what it read while in use."
    if not field:
        cost = compare.cost(con, (first, second), item_type).rename(columns={"analysis": "of"})
        table = table.drop(columns="items").assign(kind=table["kind"].map(KINDS))
        return {**out, "rows": rows(table, limit, from_row), "not_compared": others,
                "cost_at_todays_prices": cost, "next": "with field: where they differ, with quotes"}
    r = found[field]
    said = {"A": "first", "B": "second", "only A": "only_first", "only B": "only_second"}
    differ = r["disagreements"].rename(columns={"key": "item_of_field", "a": "first", "b": "second", "quote_a": "first_quote",
                                                "quote_b": "second_quote", "item": about.removesuffix("s"),
                                                "item_id": "answer_id" if about == "answers" else "text_id"})
    return carries_web_text({**out, "field": field, "agreement": r["agreement"], "values": rows(r["counts"].rename(columns=said), 30),
                             "rows": rows(differ.drop(columns=["engine"]), limit, from_row)})


def _side(con, name):
    analysis, _, version = name.partition("@")
    known = _versions(con, analysis)
    if version:
        _version(analysis, version, known)
    return compare.side(con, name)


# ---- get_history -----------------------------------------------------------------------------------------------------

def get_history(con, section: Annotated[Literal["brands", "prompts", "sites", "analyses", "actions", "schedule", "notes", "dashboards", "work"]
                                        | None, Field(description="work: what was asked to run again")] = None,
                item: Annotated[str | None, Field(description="one brand, prompt (its number), site, analysis, setting or dashboard")] = None,
                editor: Annotated[str | None, Field(description="who made it")] = None,
                since: Annotated[str | None, Field(description="ISO date: from this day on")] = None,
                change: Annotated[int | None, Field(description="one change in full, by its number")] = None,
                limit: scope.Limit = 20, from_row: scope.FromRow = 0, from_char: scope.FromChar = 0,
                max_chars: scope.MaxChars = 5000):
    inputs.is_since(since)
    link = {"link": Link(inputs.address("/configuration/history", section=section, item=item, editor=editor, since=since,
                                        change=change, from_row=from_row))}
    found = setup.history(con, section, item, editor, since)
    if change is not None:
        row = next((r for r in setup.history(con) if r["id"] == change), None)
        if row is None:
            raise Invalid(f"no change {change}: without it, the changes are listed")
        before, after = setup.before_and_after(con, [change])[change]
        out = {**_said(row), **link, "text": part(json.dumps({"before": before, "after": after}, ensure_ascii=False, indent=1),
                                          from_char, max_chars), "text_is": "the values before and after, as JSON"}
        return carries_web_text(out) if row["table"] in QUOTING else out
    if not found and (section or item or editor or since):
        return {"rows": rows([]), **link, "note": "No change like this in the log. Editors in it: "
                + (", ".join(sorted({r["editor"] for r in setup.history(con)})) or "none")}
    if found and from_row >= len(found):
        raise Invalid(f"from_row {from_row} is past the end: there are {len(found)} rows, counted from 0")
    shown = found[from_row:from_row + limit]
    values = setup.before_and_after(con, [r["id"] for r in shown])
    out = {"rows": rows([{**_said(r), "changed": setup.what_changed(*values[r["id"]])} for r in shown], start=from_row, total=len(found)),
           **link, "next": "with change: one in full"}
    return carries_web_text(out) if any(r["table"] in QUOTING for r in shown) else out


def _said(row):
    return {"change": row["id"], **{k: row[k] for k in ("at", "editor", "section", "table", "item")}}
