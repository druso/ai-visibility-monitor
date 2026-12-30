"""The tools for the set-up: each section of the configuration as it is and what needs attention in it, one analysis in
full, two analyses or versions side by side, and the change log. What only a deploy changes is shown, never a key."""
import json
from typing import Annotated, Literal

from pydantic import Field

import config
from figures import actions as actions_, analyses as analyses_, basis, compare, inputs, metrics
from figures.fields import CannotAnswer
from mcpserver import scope
from mcpserver.reply import MAX_PART, Invalid, carries_web_text, head, part, rows
from operations import quality, setup, status as ops
from storage import config_tables, redo_requests

QUOTING = ("jobs",)  # tables whose changes can quote an answer or a page: why a reply of the model was refused
SHORT = 160          # characters of a value in a list of changes
NOTHING = "Nothing needs attention here."
KINDS = {"enum": "one of a list", "occurrence": "several from a list", "stances": "a stance per item",
         "strings": "names"}   # of the fields that compare.py compares
Section = Literal["brands", "prompts", "sites", "analyses", "actions", "schedule", "notes", "deployment"]
WebItem = Literal["answers", "pages"]


# ---- get_config ------------------------------------------------------------------------------------------------------

def get_config(con, section: Annotated[Section | None, Field(
                   description="none: the sections, with what needs attention in each")] = None,
               item: Annotated[str | None, Field(description="one brand, prompt (its number), site, analysis or setting")] = None,
               show: Annotated[Literal["values", "to_review"], Field(description=(
                   "values in use, or what needs attention: sites without a label, brands we may be missing, false matches "
                   "to confirm, test scores out of date"))] = "values",
               limit: scope.Limit = 30, from_row: scope.FromRow = 0):
    if section is None:
        if item:
            raise Invalid(f"in which section is {item!r}? One of {', '.join(REVIEW)}")
        return {"sections": {s: review(con)[0] or [NOTHING] for s, review in REVIEW.items()},
                "next": "with section: its values; with show to_review: the list behind a line"}
    if show == "values":
        out = VALUES[section](con)
        found = out.pop("rows", None)
        if item and found is None:
            raise Invalid(f"section {section} has no items: ask for it whole")
        if item:
            name = next(iter(found[0]), None) if found else None
            named = [r for r in found if str(r[name]).lower() == item.strip().lower()]
            if not named:
                raise Invalid(f"no {name or 'item'} {item!r} in {section}: without item, the section lists them")
            return {"section": section, **out, "rows": rows(named)}
        return {"section": section, **out, **({} if found is None else {"rows": rows(found, limit, from_row)})}
    if item:
        raise Invalid("to_review is about a whole section: leave item out")
    said, found = REVIEW[section](con)
    out = {"section": section, "to_review": said or [NOTHING],
           **{k: rows(v, limit, from_row if k == "rows" else 0) for k, v in found.items() if len(v)}}
    return carries_web_text(out) if found else out


def _brands(con):
    changed, notes = setup.last_changes(con, "brands"), config_tables.brand_notes(con)
    return {"default_perspective": config_tables.default_perspective(con) or f"{basis.US}, all as one",
            "rows": [{"brand": r["name"], "kind": r["kind"], "patterns": r["patterns"].split("\n"), "note": notes.get(r["name"]),
                      "answers_naming_it": r["answers"], "pages_naming_it": r["pages"],
                      "named_in_analyses": r["analyses"] or None, "last_changed": changed.get(r["name"])}
                     for r in setup.brands(con).to_dict("records")]}


def _prompts(con):
    changed = setup.last_changes(con, "prompts")
    return {"rows": [{"number": r["number"], "prompt": r["text"], "group": r["group_code"], "group_name": r["group_name"],
                      "intent": r["intent"], "weight": r["weight"], "active": bool(r["active"]), "names_us": bool(r["branded"]),
                      "analyses": r["analyses"] or "none", "external_id": r["external_id"],
                      "last_changed": changed.get(str(r["id"]))} for r in setup.prompts(con).to_dict("records")]}


def _sites(con):
    changed = setup.last_changes(con, "domain_labels")
    return {"site_types": config_tables.declared_types(con), "page_words": config_tables.page_words(con),
            "rows": [{"site": r["domain"], "type": r["type"], "brand": r["brand"], "note": r["note"], "from": r["source"],
                      "answers_citing_it": r["answers"], "last_changed": changed.get(r["domain"])}
                     for r in setup.labels(con).to_dict("records")]}


def _analyses(con):
    main, scores = config_tables.main_analysis(con), setup.scores(con)
    return {"main": main, "rows": [
        {"analysis": name, "version": s["version"], "about": metrics.analysis_about(con, name),
         "active_prompts_it_runs_on": con.execute(
             "SELECT COUNT(*) FROM prompt_analyses a JOIN prompts p ON p.id = a.prompt_id WHERE a.analysis = ? "
             "AND p.active = 1", (name,)).fetchone()[0],
         "test_scores": "up to date" if s["up_to_date"] else "of an earlier version" if s["tested_version"] else "none",
         "fields_with_a_place_on_the_pages": config_tables.setting(con, f"report.{name}")} for name, s in scores.items()],
        "next": "get_analysis_setup: one in full; get_data_model: what its fields mean"}


def _actions(con):
    return {"values": config_tables.actions_settings(con), "last_changed": setup.last_changes(con, "settings").get("actions"),
            "levers": {k: actions_.STEPS[k][0] for k in actions_.RULES}}


def _schedule(con):
    s = ops.status(con)
    changed = setup.last_changes(con, "settings")
    return {"collects_every": s["collect_every"], "counted_from": s["start"], "running": s["enabled"],
            "next_collection": s["next_collection"], "last_collection": s["last_collection"],
            "last_changed": {k: changed[k] for k in ("schedule", "scheduler") if k in changed}}


def _notes(con):
    changed = setup.last_changes(con, "annotations")
    return {"rows": [{**r, "last_changed": changed.get(str(r["id"]))} for r in setup.annotations(con).to_dict("records")]}


def _deployment(con):
    return {"core_version": config.core_version(),
            "only_a_deploy_changes": "all of these; keys too, which no tool shows",
            "changed_from_the_core": [k.lower() for k in config.OVERRIDABLE if getattr(config, k) != config.CORE_SETTINGS[k]],
            "settings": {k.lower(): getattr(config, k) for k in config.OVERRIDABLE}}


VALUES = {"brands": _brands, "prompts": _prompts, "sites": _sites, "analyses": _analyses, "actions": _actions,
          "schedule": _schedule, "notes": _notes, "deployment": _deployment}


# What needs attention in a section: (lines, {name: the list behind them}). A list holds names and addresses that come from
# answers and pages.

def _review_brands(con):
    said, found = [], {}
    if why := setup.candidates_off(con):
        said.append(f"Brands we may be missing can't be listed. {why.replace('`', '')}")
    elif len(missing := setup.candidates(con, limit=None)):
        said.append(f"{len(missing)} names that an analysis found and no brand's patterns match.")
        found["rows"] = missing
    try:
        flags = quality.false_match_flags(con, inputs.filters(con))
        flags = flags[~flags["confirmed"].astype(bool)].drop(columns=["confirmed", "by"])
    except CannotAnswer:   # no collection has ended yet
        flags = []
    if len(flags):
        said.append(f"{len(flags)} mentions of the last 4 weeks that the main analysis takes for something else and nobody has "
                    "confirmed: they still count.")
        found["false_matches_to_confirm"] = flags
    return said + _past(con), found


def _review_sites(con):
    missing, note = setup.unlabelled(con, limit=None), config_tables.undeclared_note(con)
    said = [f"{len(missing)} cited sites have no label."] if len(missing) else []
    return said + ([note] if note else []) + _past(con), {"rows": missing.rename(columns={"domain": "site"})} if len(missing) else {}


def _past(con):
    due = setup.earlier_settings(con)
    if not due["answers"]:
        return []
    names = due["settings"]
    changed = f" ({', '.join(names[:10])}{f' and {len(names) - 10} more' if len(names) > 10 else ''})" if names else ""
    return [f"{due['answers']} past answers are still read with earlier brands, labels or rules{changed}."]


def _review_analyses(con):
    said = []
    for name, s in setup.scores(con).items():
        if not s["up_to_date"]:
            said.append(f"{name}: " + (f"its test scores are of version {s['tested_version']}, not of {s['version']} in use."
                                       if s["tested_version"] else "it has no test scores, so how reliable it is isn't known."))
        for kind in ("report", "explain"):
            key = f"{kind}.{name}"
            if config_tables.setting(con, key) is not None and config_tables.checked_setting(con, key) is None:
                said.append(f"{name}: its setting {key} can't be used as it is.")
    said += [f"{r['about'].replace('`', '')}: {r['waits']} LLM analyses wait for a yes, {redo_requests.money(r['cost'], r['roughly'])}."
             for r in redo_requests.open_requests(con) if r["answerable"]]
    return said, {}


def _review_actions(con):
    off = actions_.rules_off(con, inputs.no_window(con))
    return [f"{r['rule']}: {r['plain']}." for r in off], {}


def _review_schedule(con):
    return [] if config_tables.scheduler_enabled(con) else ["The pipeline is paused: nothing is collected."], {}


def _review_deployment(con):
    said = []
    if unpriced := ops.unpriced_models(con):
        said.append(f"No price is set for {', '.join(unpriced)}: the monthly limit doesn't count it.")
    if config.LLM_MONTHLY_LIMIT_USD is None:
        said.append("LLM analyses have no monthly limit.")
    line, differ = ops.core_versions(config_tables.heartbeat(con))
    return said + ([line + "."] if differ else []), {}


REVIEW = {"brands": _review_brands, "prompts": lambda con: ([], {}), "sites": _review_sites, "analyses": _review_analyses,
          "actions": _review_actions, "schedule": _review_schedule, "notes": lambda con: ([], {}),
          "deployment": _review_deployment}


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

def get_history(con, section: Annotated[Literal["brands", "prompts", "sites", "analyses", "actions", "schedule", "notes", "work"]
                                        | None, Field(description="work: what was asked to run again")] = None,
                item: Annotated[str | None, Field(description="one brand, prompt (its number), site, analysis or setting")] = None,
                editor: Annotated[str | None, Field(description="who made it")] = None,
                since: Annotated[str | None, Field(description="ISO date: from this day on")] = None,
                change: Annotated[int | None, Field(description="one change in full, by its number")] = None,
                limit: scope.Limit = 20, from_row: scope.FromRow = 0, from_char: scope.FromChar = 0,
                max_chars: scope.MaxChars = 5000):
    inputs.is_since(since)
    found = setup.history(con, section, item, editor, since)
    if change is not None:
        row = next((r for r in setup.history(con) if r["id"] == change), None)
        if row is None:
            raise Invalid(f"no change {change}: without it, the changes are listed")
        before, after = setup.before_and_after(con, [change])[change]
        out = {**_said(row), "text": part(json.dumps({"before": before, "after": after}, ensure_ascii=False, indent=1),
                                          from_char, max_chars), "text_is": "the values before and after, as JSON"}
        return carries_web_text(out) if row["table"] in QUOTING else out
    if not found and (section or item or editor or since):
        return {"rows": rows([]), "note": "No change like this in the log. Editors in it: "
                + (", ".join(sorted({r["editor"] for r in setup.history(con)})) or "none")}
    if found and from_row >= len(found):
        raise Invalid(f"from_row {from_row} is past the end: there are {len(found)} rows, counted from 0")
    shown = found[from_row:from_row + limit]
    values = setup.before_and_after(con, [r["id"] for r in shown])
    out = {"rows": rows([{**_said(r), "changed": _changed(*values[r["id"]])} for r in shown], start=from_row, total=len(found)),
           "next": "with change: one in full"}
    return carries_web_text(out) if any(r["table"] in QUOTING for r in shown) else out


def _said(row):
    return {"change": row["id"], **{k: row[k] for k in ("at", "editor", "section", "table", "item")}}


def _changed(before, after):
    """What a change did, a line per value that differs."""
    if before is None or after is None:
        return [f"{'added' if before is None else 'deleted'}: {_short(after if before is None else before)}"]
    if isinstance(before, dict) and isinstance(after, dict):
        return [f"{k}: {_short(before.get(k))} → {_short(after.get(k))}" for k in dict.fromkeys([*before, *after])
                if before.get(k) != after.get(k)]
    return [f"{_short(before)} → {_short(after)}"]


def _short(value):
    text = "none" if value is None else value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= SHORT else text[:SHORT] + " […]"
