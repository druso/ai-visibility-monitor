"""The configuration between the database, which holds it (storage/config_tables.py), and files (storage/config_files.py
reads them). docs/configuration.md, "Files and database"; the command is src/configuration.py.

- files(): the database's configuration as the files an import reads.
- compare(): what the files have that the database lacks or has otherwise. Writes nothing.
- bring_in(): an import: one transaction, each change checked and logged as an edit in the app is."""
import csv
import io
import json
from collections import namedtuple

import yaml

import config
from common import light_rules, site_types
from llm import evaluate
from storage import config_files, dashboards, db, redo_requests, schedule
from storage import config_tables as ct
from storage.config_tables import ConfigError


# ---- Export -----------------------------------------------------------------------------------------------------------

KINDS = ("brands", "prompts", "labels", "analyses", "tracking", "dashboards")


def files(con, kinds=KINDS):
    """{path in the folder: text} of the database's configuration, as an import reads it: brought in again, it changes
    nothing. Comments of the original files are not kept."""
    write = {"brands": _brands_json, "prompts": _prompts_csv, "labels": _labels_csv, "analyses": _analysis_files,
             "tracking": _tracking_yaml, "dashboards": _dashboard_files}
    return {path: text for k in KINDS if k in kinds for path, text in write[k](con).items()}


def _yaml(value, **kw):
    return yaml.safe_dump(value, sort_keys=False, allow_unicode=True, width=120, **kw)


def _csv(header, rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return out.getvalue()


def _brands_json(con):
    return {config.BRANDS_FILE.name: json.dumps(
        {name: {k: v for k, v in b.items() if k != "note" or v} for name, b in _stored_brands(con).items()},
        ensure_ascii=False, indent=2) + "\n"}


def _prompts_csv(con):
    return {config.PROMPTS_FILE.name: _csv(
        ["number", "group_code", "group_name", "text", "external_id", "analyses", "intent", "weight", "active"],
        [(p["number"], p["group_code"], p["group_name"], text, p["external_id"] or "", ";".join(p["analyses"]),
          p["intent"] or "", repr(p["weight"]).removesuffix(".0"), p["active"])
         for text, p in _stored_prompts(con).items()])}


def _labels_csv(con):
    return {config.DOMAIN_TYPES_FILE.name: _csv(
        ["domain", "type", "brand", "source", "note"],
        [(d, *(r[k] or "" for k in ("type", "brand", "source", "note"))) for d, r in _stored_labels(con).items()])}


def _analysis_files(con):
    out, root = {}, config.ANALYSES_DIR.name
    for r in con.execute("SELECT name, config, prompt, schema FROM current_analyses ORDER BY name").fetchall():
        name = r["name"]
        out |= {f"{root}/{name}/analysis.yaml": _yaml(json.loads(r["config"])), f"{root}/{name}/prompt.md": r["prompt"],
                f"{root}/{name}/schema.json": json.dumps(json.loads(r["schema"]), ensure_ascii=False, indent=2) + "\n"}
        for kind, file in ct.FOLDER_SETTINGS.items():
            if (value := ct.setting(con, f"{kind}.{name}")) is not None:
                out[f"{root}/{name}/{file}"] = _yaml(value)
        if cases := ct.eval_cases(con, name):
            out[f"{root}/{name}/{config_files.CASES}"] = _yaml([{"id": c["id"], **evaluate.parts(c)[0]} for c in cases])
            out |= {f"{root}/{name}/eval/cases/{c['id']}.md": f"---\n{_yaml(c['front'])}---\n{c['text']}\n"
                    for c in cases}
    return out


def _tracking_yaml(con):
    here, out = _stored_tracking(con), {}
    for section, key in (("schedule", ("schedule", "")), ("perspective", ("default perspective", "")),
                         ("main_analysis", ("main analysis", ""))):
        if key in here:
            out[section] = here[key]
    if types := ct.declared_types(con):   # a role that goes without saying isn't written
        out["domain_types"] = {t: {k: v for k, v in d.items() if v is not None and not (k == "role" and t in config.ROLES)}
                               for t, d in types.items()}
    if words := {name: here["page words", name] for name in config.PAGE_WORDS if ("page words", name) in here}:
        out["page_words"] = words
    if ("action settings", "") in here:
        out["actions"] = here["action settings", ""]
    if notes := [note for what, note in here if what == "note on charts"]:
        out["annotations"] = [{"date": day, **({"engine": engine} if engine else {}), "text": text}
                              for day, engine, text in notes]
    return {config.TRACKING_FILE.name: _yaml(out, default_flow_style=None)}


def _dashboard_files(con):
    return {f"{config.DASHBOARDS_DIR.name}/{key}.yaml": _yaml(
        {k: v for k, v in board.items() if k not in dashboards.DEFAULTS or v != dashboards.DEFAULTS[k]}, default_flow_style=None)
        for key, board in dashboards.every(con).items()}


# ---- Compare ----------------------------------------------------------------------------------------------------------
# Each kind as rows, {(what it is, its key): its value}, read from the database (_stored_…) and from the files alike.
# Names are sorted here, not by the database: Postgres' order depends on its locale, and a file shouldn't.

def _stored_brands(con):
    notes = ct.brand_notes(con) if db.has_table(con, "brand_notes") else {}   # a database of an earlier schema
    return {b["name"]: {"kind": b["kind"], "patterns": b["patterns"], "note": notes.get(b["name"])}
            for b in sorted(ct.brands(con), key=lambda b: b["name"])}


def _stored_prompts(con):
    on = {}
    for pid, analysis in con.execute("SELECT prompt_id, analysis FROM prompt_analyses").fetchall():
        on.setdefault(pid, []).append(analysis)
    return {r["text"]: {**{k: r[k] for k in ("number", *ct.PROMPT_FIELDS)}, "analyses": sorted(on.get(r["id"], []))}
            for r in con.execute(f"SELECT id, number, text, {', '.join(ct.PROMPT_FIELDS)} FROM prompts "
                                 "ORDER BY number").fetchall()}


def _stored_labels(con):
    return {r["domain"]: {k: r[k] for k in ("type", "brand", "source", "note")}
            for r in sorted(con.execute(ct.LABELS), key=lambda r: r["domain"])}


def _stored_analyses(con):
    out = {}
    for r in con.execute("SELECT name, version FROM current_analyses ORDER BY name").fetchall():
        name = r["name"]
        out["analysis", name] = {"version": r["version"]}
        out |= {(k, name): value for k in ct.FOLDER_SETTINGS if (value := ct.setting(con, f"{k}.{name}")) is not None}
        if db.has_table(con, "eval_cases"):
            out |= {("test case", f"{name}/{c['id']}"): c for c in ct.eval_cases(con, name)}
    return out


def _stored_tracking(con):
    stored = {r["key"]: json.loads(r["value"]) for r in con.execute("SELECT key, value FROM settings")}
    out = {}
    if stored.get("schedule"):
        out["schedule", ""] = {**config.SCHEDULE, **stored["schedule"]}
    for what, key in (("default perspective", "perspective"), ("main analysis", "main_analysis")):
        if key in stored:
            out[what, ""] = stored[key]
    types = ct.declared_types(con)
    out |= {("site type", t): d for t, d in types.items()}
    if ct.TYPE_ORDER in stored:
        out["order of site types", ""] = list(types)
    if "page_words" in stored:
        out |= {("page words", k): words for k, words in ct.page_words(con).items()}
    if "actions" in stored:   # what no rule reads any more isn't kept
        s = {k: v for k, v in stored["actions"].items() if k in ct.ACTION_DEFAULTS}
        if "levers" in s:
            s["levers"] = {k: v for k, v in s["levers"].items() if k in ct.ACTION_DEFAULTS["levers"]}
        if s := config_files.actions(s)[0]:
            out["action settings", ""] = s
    out |= {("note on charts", tuple(r)): "" for r in con.execute("SELECT date, engine, text FROM annotations "
                                                                  "ORDER BY date, id")}
    return out


def _in_tracking(values):
    """The rows of tracking.yaml's sections."""
    names = {"schedule": "schedule", "perspective": "default perspective", "main_analysis": "main analysis",
             "actions": "action settings"}
    out = {(names[k], ""): v for k, v in values.items() if k in names}
    if "domain_types" in values:
        out |= {("site type", t): d for t, d in values["domain_types"].items()}
        out["order of site types", ""] = list(values["domain_types"])
    out |= {("page words", k): words for k, words in values.get("page_words", {}).items()}
    return out | {("note on charts", note): "" for note in values.get("annotations", [])}


NEW, CHANGED, ONLY_HERE = "new", "differs", "only in the database"
Row = namedtuple("Row", "what key state before after")   # before: the database's value, after: the file's; or None
Comparison = namedtuple("Comparison", "rows missing")    # missing: the files that aren't there, so not compared


def compare(con, folder=None, kinds=KINDS, check=dashboards.problems):
    """What the files of these kinds have that the database lacks (NEW) or has otherwise (CHANGED), and what only the
    database has. Every file is checked in full first: a bad one raises ConfigError with every problem. Writes nothing,
    and reads a database of the earlier schema too. check: of a dashboard, as config_files.read_dashboards() takes it."""
    at, problems = config_files.paths(folder), []
    there = {k: config.present(getattr(at, k)) for k in KINDS if k in kinds}
    having = {k for k, present in there.items() if present}
    here = {"brands": {("brand", n): b for n, b in _stored_brands(con).items()},
            "prompts": {("prompt", t): p for t, p in _stored_prompts(con).items()},
            "labels": {("domain label", d): r for d, r in _stored_labels(con).items()},
            "analyses": _stored_analyses(con), "tracking": _stored_tracking(con),
            "dashboards": {("dashboard", key): d for key, d in dashboards.every(con).items()}}
    brands = config_files.read_brand_rows(at.brands, problems) if "brands" in having else {}
    brand_kinds = None if brands is None else {**{n: b["kind"] for (_, n), b in here["brands"].items()},
                                               **{n: b["kind"] for n, b in brands.items()}}
    folders = config_files.analysis_folders(at.analyses, problems) if "analyses" in having else []
    analyses = {}
    for name in folders:
        parts, found, _ = config_files.read_analysis(at.analyses / name, brand_kinds)
        problems += [p for wrong in found.values() for p in wrong]
        if "definition" in parts:
            analyses["analysis", name] = parts["definition"]
        analyses |= {(k, name): parts[k] for k in ct.FOLDER_SETTINGS if k in parts}
        analyses |= {("test case", f"{name}/{c['id']}"): c for c in parts.get("eval", [])}
    names = {*folders, *(n for what, n in here["analyses"] if what == "analysis")}
    tracking, tracking_wrong = {}, []
    if "tracking" in having:
        tracking = config_files.read_tracking_file(at.tracking, brand_kinds, names, tracking_wrong)
    types = site_types.Types({**ct.declared_types(con), **tracking.get("domain_types", {})})
    theirs = {
        "brands": {("brand", n): b for n, b in (brands or {}).items()},
        "prompts": {("prompt", p["text"]): {**p, "analyses": sorted(set(p["analyses"]))} for p in
                    (config_files.read_prompts_file(at.prompts, names, problems) if "prompts" in having else [])},
        "labels": {("domain label", d): r for d, r in (config_files.read_label_rows(
            at.labels, brand_kinds, problems, types) if "labels" in having else {}).items()},
        "analyses": analyses, "tracking": _in_tracking(tracking),
        "dashboards": {("dashboard", key): d for key, d in (config_files.read_dashboards(
            at.dashboards, problems, check) if "dashboards" in having else {}).items()}}
    if problems := [*problems, *tracking_wrong]:
        raise ConfigError("\n".join(problems))
    rows = []
    for k in KINDS:
        if k in having:
            rows += [Row(*key, NEW, None, value) for key, value in theirs[k].items() if key not in here[k]]
            rows += [Row(*key, CHANGED, here[k][key], value) for key, value in theirs[k].items()
                     if key in here[k] and _differ(key[0], here[k][key], value)]
            rows += [Row(*key, ONLY_HERE, value, None) for key, value in here[k].items() if key not in theirs[k]]
    return Comparison(rows, [getattr(at, k).name for k in KINDS if k in kinds and k not in having])


NOT_COMPARED = {"prompt": ("number", "text"), "domain label": ("source",)}   # given to a new row, never changed


def _compared(what, value):
    """What of a value counts."""
    if what == "analysis":
        return {"version": value["version"]}
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k not in NOT_COMPARED.get(what, ()) and k in _known(what, value)}
    return value


def _known(what, value):
    """The columns of a prompts.csv row that the database has: a file may hold others."""
    return (*ct.PROMPT_FIELDS, "analyses") if what == "prompt" else value


def _differ(what, here, there):
    if what == "order of site types":   # of the types both have: a new type takes the place it has in the file
        return [t for t in here if t in there] != [t for t in there if t in here]
    return _compared(what, here) != _compared(what, there)


def describe(row):
    """A row of a comparison in a line: what it is, and what differs or what is new."""
    key = " · ".join(str(k) for k in row.key if k) if isinstance(row.key, tuple) else row.key
    head = f"{row.what} {key}".strip()
    if row.state == ONLY_HERE or row.what == "note on charts":
        return head
    after = _compared(row.what, row.after)
    if row.state == NEW and row.what == "dashboard":
        n = len(after["modules"])
        return f"{head}: {after['title']}, {n} module{'' if n == 1 else 's'}"
    if row.state == NEW:
        said = _short(after, 100) if row.what not in ("report", "explain", "test case") else ""
        return f"{head}: {said}" if said else head
    before = _compared(row.what, row.before)
    if not (isinstance(before, dict) and isinstance(after, dict)):
        return f"{head}: {_short(before)} → {_short(after)}"
    return f"{head}: {'; '.join(_differences(before, after))}"


def _differences(before, after, within=""):
    """What differs between two mappings, down to the innermost key: ["headline.weak: none → empty"]."""
    out = []
    for k in dict.fromkeys([*before, *after]):
        a, b = before.get(k), after.get(k)
        if isinstance(a, dict) and isinstance(b, dict):
            out += _differences(a, b, f"{within}{k}.")
        elif a != b:
            long = max(len(_short(v, None)) for v in (a, b)) > 80
            out.append(f"{within}{k} changed" if long else f"{within}{k}: {_short(a)} → {_short(b)}")
    return out


def _short(value, limit=80):
    if isinstance(value, dict):
        text = ", ".join(f"{k} {_short(v, None)}" for k, v in value.items() if v not in (None, "", [], {}))
    elif isinstance(value, (list, tuple)):
        text = "empty" if not value else ", ".join(_short(v, None) for v in value)
    else:
        text = "none" if value in (None, "") else str(value)
    return text if limit is None or len(text) <= limit else text[:limit - 1] + "…"


# ---- Import -----------------------------------------------------------------------------------------------------------

# What a row may name comes before it.
ORDER = ("brand", "site type", "order of site types", "page words", "domain label", "analysis", "report", "explain",
         "test case", "prompt", "main analysis", "default perspective", "schedule", "action settings", "note on charts",
         "dashboard")


def bring_in(con, editor, folder=None, kinds=KINDS, changed=False, check=dashboards.problems):
    """Add the new rows of the files of these kinds to the database and, with `changed`, give those it has otherwise the
    file's version. What only the database has stays. One transaction: a refused row undoes it all. Returns (the
    Comparison, the rows written, what it leads to: leads_to())."""
    db.lock_table(con, "config_changes")   # every edit logs there: none comes between the comparison and the writes
    try:
        found = compare(con, folder, kinds, check)
        rows = sorted((r for r in found.rows if r.state == NEW or changed and r.state == CHANGED),
                      key=lambda r: ORDER.index(r.what))   # stable: in the files' order
        order = list(ct.declared_types(con))
        for r in rows:
            if r.what != "order of site types":
                _put(con, editor, r)
        _put_order(con, editor, order, next((r for r in found.rows if r.what == "order of site types"), None), rows,
                   folder)
        effects = leads_to(con, rows)
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return found, rows, effects


def _put(con, editor, r):
    """Write a row as an edit in the app would."""
    v, new = r.after, r.state == NEW
    if r.what == "brand":
        ct.put_brand(con, editor, r.key, v["kind"], v["patterns"], None if new else r.key, v["note"])
    elif r.what == "site type":
        ct.put_type(con, editor, r.key, v["group"], v["role"])
    elif r.what == "page words":
        ct.put_setting(con, editor, "page_words", {**ct.page_words(con), r.key: v})
    elif r.what == "domain label":
        ct.put_label(con, editor, r.key, v["type"], v["brand"], v["note"], v["source"])
    elif r.what == "analysis":
        ct.put_analysis(con, editor, r.key, v["version"], v["config"], v["prompt"], v["schema"])
    elif r.what in ct.FOLDER_SETTINGS:
        ct.put_setting(con, editor, f"{r.what}.{r.key}", v)
    elif r.what == "test case":
        ct.put_case(con, editor, r.key.partition("/")[0], v)
    elif r.what == "prompt":
        _put_prompt(con, editor, r)
    elif r.what == "main analysis":
        ct.put_main_analysis(con, editor, v)
    elif r.what == "default perspective":
        ct.put_perspective(con, editor, v)
    elif r.what in ("schedule", "action settings"):
        ct.put_setting(con, editor, "schedule" if r.what == "schedule" else "actions", v)
    elif r.what == "dashboard":
        dashboards.put(con, r.key, v)
        ct.log(con, editor, "dashboards", r.key, r.before, v)
    else:
        day, engine, text = r.key
        ct.put_annotation(con, editor, day, text, engine)


def _put_prompt(con, editor, r):
    fields = {k: r.after[k] for k in ct.PROMPT_FIELDS}
    if r.state == NEW:
        ct.put_prompt(con, editor, r.key, analyses=r.after["analyses"], number=r.after["number"], **fields)
        return
    pid = con.execute("SELECT id FROM prompts WHERE text = ?", (r.key,)).fetchone()[0]
    ct.change_prompt(con, editor, pid, **fields)
    for analysis in set(r.before["analyses"]) ^ set(r.after["analyses"]):
        ct.put_switches(con, editor, analysis, [pid], analysis in r.after["analyses"])


def _put_order(con, editor, before, row, rows, folder):
    """The order of the site types after new ones came in: each new one after the type it follows in the file. The
    file's own order when that is taken over, the database's own types then placed the same way."""
    if not any(r.what in ("site type", "order of site types") for r in rows):
        return
    file = list(config_files.read_tracking_file(config_files.paths(folder).tracking).get("domain_types", {}))
    first, second = (file, before) if row in rows else (before, file)
    order = list(first)
    for n, t in enumerate(second):
        if t not in order:
            order.insert(order.index(second[n - 1]) + 1 if n else 0, t)
    ct.put_type_order(con, editor, [t for t in order if t in ct.declared_types(con) or t in config.ROLES])


def leads_to(con, rows):
    """What these rows, just written, lead to, one line each: figures that change at once, new readings, LLM analyses."""
    def touched(*whats, field=None):
        return [r for r in rows if r.what in whats
                and (field is None or r.before is None or r.before.get(field) != r.after.get(field))]
    out = []
    if at_once := dict.fromkeys(r.what for r in [
            *touched("site type", field="group"), *touched("report", "action settings", "main analysis", "note on charts"),
            *(r for f in ("group_code", "group_name", "weight") for r in touched("prompt", field=f) if r.before)]):
        out.append(f"Figures change at once, those of the past too: {', '.join(at_once)}.")
    if touched("default perspective"):
        out.append("The web app and the MCP server open on another perspective; no stored figure changes.")
    if touched("schedule"):
        out.append(f"The next collections follow the new schedule: {schedule.phrase(con)}.")
    if asked := [r for r in touched("prompt", field="active") if r.after["active"] or r.before]:
        out.append(f"The next collection asks {sum(r.after['active'] for r in asked)} more prompts and "
                   f"{sum(not r.after['active'] for r in asked)} fewer.")
    if readings := dict.fromkeys(r.what for r in [
            *(r for f in ("kind", "patterns") for r in touched("brand", field=f)), *touched("site type", field="role"),
            *touched("page words"), *(r for f in ("type", "brand") for r in touched("domain label", field=f))]):
        today = light_rules.version(ct.light_settings(*ct.light_tables(con)))
        n = redo_requests.light_preview(con, redo_requests.scope(), today)["answers"]
        out.append(f"New answers are read with it: {', '.join(readings)}. {n:,} past answers were read with earlier "
                   "settings and stay so until they are asked to be read again, which spends nothing (Configuration, or "
                   "redo.py light).")
    for r in touched("analysis"):
        p = redo_requests.llm_preview(con, r.key, r.after["version"], redo_requests.scope())
        out.append(f"{r.key}: version {r.after['version']} analyses what is collected from now on. Past records keep "
                   f"their analyses; to make them again would take {redo_requests.analyses(p['records'])} "
                   f"({redo_requests.money(p['cost'], p['about'])}: Configuration, or redo.py llm).")
    return out
