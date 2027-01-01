"""The sections of the configuration, as the web app's Configuration pages and the MCP tool get_config show them: what each
holds (VALUES) and what needs attention in it (REVIEW). What only a deploy changes is shown, never a key. No Streamlit."""
import config
from figures import actions as actions_, basis, inputs, metrics, saved
from figures.fields import CannotAnswer
from operations import quality, setup, status as ops
from storage import config_tables, dashboards, redo_requests


# ---- What a section holds: a dict, its items under "rows" ------------------------------------------------------------

def _brands(con):
    changed, notes = setup.last_changes(con, "brands"), config_tables.brand_notes(con)
    return {"default_perspective": config_tables.default_perspective(con) or f"{basis.US}, all as one",
            "rows": [{"brand": r["name"], "kind": r["kind"], "note": notes.get(r["name"]),
                      "answers_naming_it": r["answers"], "pages_naming_it": r["pages"],
                      "named_in_analyses": r["analyses"] or None, "last_changed": changed.get(r["name"]),
                      "patterns": r["patterns"].split("\n")}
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
         "fields_with_a_place_on_the_pages": config_tables.setting(con, f"report.{name}")} for name, s in scores.items()]}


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


def _dashboards(con):
    changed = setup.last_changes(con, "dashboards")
    return {"rows": [{"dashboard": d["key"], **{k: v for k, v in d.items() if k != "key"}, "last_changed": changed.get(d["key"])}
                     for d in dashboards.listed(con)]}


def _deployment(con):
    return {"core_version": config.core_version(),
            "only_a_deploy_changes": "all of these; keys too, which are never shown",
            "changed_from_the_core": [k.lower() for k in config.OVERRIDABLE if getattr(config, k) != config.CORE_SETTINGS[k]],
            "settings": {k.lower(): getattr(config, k) for k in config.OVERRIDABLE}}


VALUES = {"brands": _brands, "prompts": _prompts, "sites": _sites, "analyses": _analyses, "actions": _actions,
          "schedule": _schedule, "notes": _notes, "dashboards": _dashboards, "deployment": _deployment}


def values(con, section, item=None):
    """What a section holds, or of its items only one: {.., "rows"?}. item: a brand, prompt (its number), site, analysis or
    note, as the first value of its row says it."""
    out = VALUES[section](con)
    if not item:
        return out
    if "rows" not in out:
        raise CannotAnswer(f"section {section} has no items: ask for it whole")
    name = next(iter(out["rows"][0]), None) if out["rows"] else None
    out["rows"] = [r for r in out["rows"] if str(r[name]).lower() == item.strip().lower()]
    if not out["rows"]:
        raise CannotAnswer(f"no {name or 'item'} {item!r} in {section}: without item, the section lists them")
    return out


# What needs attention in a section: (lines, {name: the list behind them}). A list holds names and addresses that come from
# answers and pages.


class Said(str):
    """A line about a section, with the names it is about, which a page folds under it and get_config lists beside it."""
    def __new__(cls, line, names=()):
        out = super().__new__(cls, line)
        out.names = list(names)
        return out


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
    return [Said(f"{due['answers']} past answers are still read with earlier brands, labels or rules: “Apply to the past” "
                 "in the settings app reads them again, and spends nothing.", due["settings"])]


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


def _review_dashboards(con):
    found = saved.affected(con)
    return ([f"{len(found)} {'module names' if len(found) == 1 else 'modules name'} what the configuration doesn't have any more."]
            if found else []), {"rows": found} if found else {}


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
          "dashboards": _review_dashboards, "deployment": _review_deployment}
