"""The configuration folder's files: how each is read and checked, and what of them a database takes at its start. The
database holds the configuration (storage/config_tables.py); docs/configuration.md, "Files and database".

fill() runs at every start: what the database doesn't have yet is read from its file, once; the rest of a file isn't
read. storage/config_exchange.py takes the configuration out as files, compares and brings files in.

The rules of a value are config_tables' *_problems() functions, for a file as for an edit. A reader given a list
`problems` adds what is wrong to it, one line each, and returns what is usable; without one it raises ConfigError with
every line. instance.check() reads a whole folder with them."""
import csv
import io
import json
import os
import re
from datetime import date
from types import SimpleNamespace

import yaml

import config
from common import site_types
from llm import definitions, evaluate, flatten
from storage import config_tables as ct
from storage import dashboards, db, schedule
from storage.config_tables import ConfigError


# ---- Reading them ----------------------------------------------------------------------------------------------------

def paths(folder=None):
    """Where the files of a folder are; of the instance's own without one."""
    own = {"brands": config.BRANDS_FILE, "prompts": config.PROMPTS_FILE, "labels": config.DOMAIN_TYPES_FILE,
           "tracking": config.TRACKING_FILE, "analyses": config.ANALYSES_DIR,
           "dashboards": config.DASHBOARDS_DIR}
    return SimpleNamespace(**{k: p if folder is None else folder / p.name for k, p in own.items()})


def _give(found, problems):
    if problems is not None:
        problems += found
    elif found:
        raise ConfigError("\n".join(found))


def _text(path):
    """A file's text. Raises ConfigError."""
    try:
        with open(path, newline="", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"can't be read: {e}") from None
    if "\0" in text:
        raise ConfigError("can't be read: it holds a NUL character")
    return text


def read_brand_rows(path=None, problems=None):
    """{name: {kind, patterns, note}} from brands.json. A brand with a problem is in it, less the patterns that don't
    compile, so that what names it isn't a problem too. None without the file, or when it can't be read."""
    path, found, brands = path or config.BRANDS_FILE, [], None
    if config.present(path):
        try:
            data = json.loads(_text(path))
            if isinstance(data, dict):
                brands = {}
            else:
                found.append(f"{path.name}: must be a mapping of brands: {{name: {{kind, patterns}}}}")
        except json.JSONDecodeError as e:
            found.append(f"{path.name}: not valid JSON: {e}")
        except ConfigError as e:
            found.append(f"{path.name}: {e}")
    for name, b in (data.items() if brands is not None else ()):
        if not isinstance(b, dict):
            found.append(f"{path.name}: {name} must be a mapping of kind and patterns")
            b = {}
        else:
            found += [f"{path.name}: {name}: {p}" for p in
                      ct.brand_problems(name, b.get("kind"), b.get("patterns"), b.get("note"))]
        patterns = b["patterns"] if isinstance(b.get("patterns"), list) else []
        brands[name] = {"kind": b.get("kind"), "note": (b.get("note") or None) if isinstance(b.get("note"), str) else None,
                        "patterns": [p for p in patterns if isinstance(p, str) and not ct.pattern_problem(p)]}
    if brands is not None and all(b["kind"] in ct.KINDS and b["kind"] != "own" for b in brands.values()):
        found.append(f"{path.name}: no brand of kind own")
    _give(found, problems)
    return brands


def read_brands_file(path=None, problems=None):
    """The same as {name: (kind, [patterns])}."""
    rows = read_brand_rows(path, problems)
    return None if rows is None else {name: (b["kind"], b["patterns"]) for name, b in rows.items()}


def _csv_rows(path, columns, found):
    """[(line, row)] of a CSV file that must have these columns; line: the one its record starts on. A row lacking a
    cell or holding too many is left out, and named in `found` like the rest."""
    rows = []
    try:
        reader = csv.DictReader(io.StringIO(_text(path), newline=""))
        header = reader.fieldnames or []
        if missing := [c for c in columns if c not in header]:
            found.append(f"{path.name}: no column {', '.join(missing)} (it has: {', '.join(header) or 'none'})")
            return []
        for r in reader:
            extra = r.pop(None, [])
            line = reader.line_num - sum(v.count("\n") for v in (*r.values(), *extra) if v)
            if extra:
                found.append(f"{path.name}, line {line}: more cells than columns (a text with a comma needs quotes)")
            elif None in r.values():
                found.append(f"{path.name}, line {line}: fewer cells than columns")
            else:
                rows.append((line, r))
    except ConfigError as e:
        found.append(f"{path.name}: {e}")
    except csv.Error as e:
        found.append(f"{path.name}, line {reader.line_num}: {e}")
    return rows


def analysis_folders(root=None, problems=None):
    """The names of the analysis folders (those starting with `_` are skipped)."""
    root, names, found = root or config.ANALYSES_DIR, [], []
    try:
        if root.is_dir():
            names = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))
    except OSError as e:
        found.append(f"{root.name}: can't be read: {e}")
    _give(found, problems)
    return names


def read_prompts_file(path=None, analyses=None, problems=None):
    """Rows of prompts.csv: number, group_code, group_name, text, external_id, analyses (`;`-joined), and optionally
    intent, weight and active (1, or 0 for one that isn't asked). analyses: the names that can be switched on (None = not
    checked). A row with a problem is left out."""
    path = path or config.PROMPTS_FILE
    rows, found, numbers, texts = [], [], {}, {}   # numbers, texts: the line each was first on
    columns = ("number", "group_code", "group_name", "text")
    for line, r in _csv_rows(path, columns, found) if config.present(path) else ():
        number, text, weight = r["number"].strip(), r["text"].strip(), (r.get("weight") or "").strip() or 1
        names = [a.strip() for a in (r.get("analyses") or "").split(";") if a.strip()]
        active = (r.get("active") or "").strip() or "1"
        wrong = ct.prompt_problems(text, weight)
        if not re.fullmatch("[0-9]{1,18}", number) or not 0 < int(number) <= ct.MAX_NUMBER:
            wrong.append(f"the number must be a whole number above 0, at most {ct.MAX_NUMBER}, not {number!r}")
        elif (first := numbers.setdefault(int(number), line)) != line:
            wrong.append(f"prompt number {int(number)} is already on line {first}")
        if text and (first := texts.setdefault(text, line)) != line:
            wrong.append(f"the same text as line {first}")
        if not r["group_code"].strip():
            wrong.append("the group code is empty")
        if active not in ("0", "1"):
            wrong.append(f"active must be 1 or 0, not {active!r}")
        if analyses is not None:
            wrong += [f"no analysis folder {a!r}" for a in names if a not in analyses]
        if wrong:
            found += [f"{path.name}, line {line}: {w}" for w in wrong]
            continue
        rows.append({**r, "number": int(number), "text": text, "external_id": r.get("external_id") or None,
                     "analyses": names, "intent": (r.get("intent") or "").strip() or None, "weight": float(weight),
                     "active": int(active)})
    _give(found, problems)
    return rows


def read_label_rows(path=None, brand_names=None, problems=None, types=None):
    """{domain: {type, brand, source, note}} from domain_types.csv, an empty cell as None. A row with a problem is left
    out."""
    path = path or config.DOMAIN_TYPES_FILE
    labels, found = {}, []
    for line, r in _csv_rows(path, ("domain", "type", "brand"), found) if config.present(path) else ():
        r = {k: r.get(k, "").strip() for k in ("domain", "type", "brand", "source", "note")}
        domain = r.pop("domain").lower()
        wrong = ct.label_problems(domain, r["type"], r["brand"], brand_names, types)
        if domain in labels:
            wrong.append(f"{domain} is listed twice")
        found += [f"{path.name}, line {line}: {w}" for w in wrong]
        if not wrong:
            labels[domain] = {k: v or None for k, v in r.items()}
    _give(found, problems)
    return labels


def read_labels_file(path=None, brand_names=None, problems=None, types=None):
    """{domain: (type, brand or None)} from domain_types.csv. brand_names: the brands a label may name (None = not
    checked); types: the site types (None = not checked)."""
    return {d: (r["type"], r["brand"]) for d, r in read_label_rows(path, brand_names, problems, types).items()}


def read_folder_setting(folder, kind, fields=None):
    """(value, problems) of the report.yaml or explain.yaml (config_tables.FOLDER_SETTINGS) of an analysis's folder."""
    file = ct.FOLDER_SETTINGS[kind]
    try:
        value = yaml.safe_load(_text(folder / file))
        found = ct.setting_problems(f"{kind}.{folder.name}", value, fields)
    except (ValueError, yaml.YAMLError) as e:   # ValueError: ConfigError, or an impossible date
        value, found = None, [" ".join(str(e).split())]
    return value, [f"analyses/{folder.name}/{file}: {p}" for p in found]


CASES = "eval/cases.yaml"


def read_analysis(folder, brand_names=None):
    """(parts, problems, warnings) of an analysis's folder. parts: what it has and can be used, of `definition`,
    `report`, `explain` and `eval` (its test cases). problems: {part: what is wrong with it, one line each}.
    brand_names: those a trigger may name (None = not checked)."""
    where, parts, problems, warnings = f"analyses/{folder.name}", {}, {}, []
    if not os.access(folder, os.R_OK | os.X_OK):
        return {}, {"definition": [f"{where}: can't be read: permission denied"]}, []
    fields = None
    try:
        parts["definition"] = definitions.load(folder, brand_names=brand_names)
        fields = flatten.fields(parts["definition"]["schema"])
    except definitions.DefinitionError as e:
        problems["definition"] = [f"{where}{' '.join(str(e).split()).removeprefix(str(folder))}"]
    for kind, file in ct.FOLDER_SETTINGS.items():
        if config.present(folder / file):
            value, found = read_folder_setting(folder, kind, fields)
            if found:
                problems[kind] = found
            else:
                parts[kind] = value
            if kind == "report":
                warnings += [f"{where}/{file}: {w}" for w in ct.report_warnings(value)]
    if config.present(folder / CASES):
        cases, found, unsure = _read_cases(folder, parts.get("definition"))
        if found:
            problems["eval"] = [f"{where}/{CASES}: {p}" for p in found]
        else:
            parts["eval"] = cases
        warnings += [f"{where}/{CASES}: {w}" for w in unsure]
    return parts, problems, warnings


def _read_cases(folder, definition):
    """(cases, problems, warnings); against the definition, unless there is none to use."""
    cases = evaluate.load_cases(folder / "eval", problems=(problems := []))
    for c in cases:
        problems += [f"case {c['id']}: {p}" for p in ct.unstorable(evaluate.parts(c)[0])
                     + ct.unstorable(c["front"]) + ct.unstorable(c["text"])]
    if not definition:
        return cases, problems, []
    never = evaluate.check(cases, {definition["name"]: definition["schema"]}, problems)
    for c in cases:
        try:   # without the text, which may hold braces of its own
            request = evaluate.build_request(definition, {**c, "text": ""})
        except KeyError as e:
            problems.append(f"case {c['id']}: no value for {e} in a request about this item_type or context")
        except ValueError as e:   # an enum with no value for this case
            problems.append(f"case {c['id']}: {e}")
        else:
            if left := re.search(r"\{\{.*?(\}\}|$)", f"{request['system']}\n{request['user']}", re.M):
                problems.append(f"case {c['id']}: the request keeps an unfilled {left[0]}")
    return cases, problems, [*(f"case {n}: the schema has no such key or value" for n in never),
                             *(f"case {c['id']}: expects nothing" for c in cases if not c["expect"])]


# ---- tracking.yaml: the small settings ---------------------------------------------------------------------------------

def _schedule(value):
    if not isinstance(value, dict):
        return None, ["schedule must be a mapping"]
    out, found = dict(config.SCHEDULE), []
    for k, v in value.items():
        if k not in out:
            found.append(f"unknown schedule entry {k!r} (known: {', '.join(out)})")
            continue
        try:
            out[k] = schedule.text(config.interval(v)) if k == "every" else v and schedule.iso(config.moment(v))
        except ValueError as e:
            found.append(f"schedule.{k} {e}")
    return out, found


def _perspective(value, kinds):
    if value is None:
        return None, []
    if not isinstance(value, str) or not value.strip():
        return None, ["perspective must be one of our brands' names, or null"]
    if kinds is not None and (value not in kinds or kinds[value] == "competitor"):   # a wrong kind is named already
        what = "a competitor" if value in kinds else "no tracked brand"
        return None, [f"perspective: {value!r} is {what}; it must be one of our brands"]
    return value, []


def _main_analysis(value, analyses):
    if not isinstance(value, str) or analyses is not None and value not in analyses:
        return None, [f"main_analysis: there is no analysis {value!r}"]
    return value, []


def _domain_types(value):
    if found := site_types.types_problems(value):
        return None, found
    return {t: site_types.declared(t, d) for t, d in value.items()}, []


def _page_words(value):
    return ({**config.PAGE_WORDS, **value}, []) if not (found := site_types.words_problems(value)) else (None, found)


def actions(value):
    """Without what equals a default, as the app stores them."""
    if found := ct.actions_problems(value):
        return None, [f"actions: {p}" for p in found]
    out = {k: v for k, v in value.items() if k != "levers" and v != ct.ACTION_DEFAULTS[k]}
    if levers := {k: v for k, v in value.get("levers", {}).items() if v != ct.ACTION_DEFAULTS["levers"][k]}:
        out["levers"] = levers
    return out, []


def _annotations(value):
    if not isinstance(value, list):
        return None, ["annotations must be a list of notes: {date, text, engine (optional)}"]
    out, found = [], []
    for n, a in enumerate(value, 1):
        if not isinstance(a, dict) or set(a) - {"date", "text", "engine"}:
            found.append(f"annotations, entry {n}: must be a mapping of date, text and engine (optional)")
            continue
        day = a["date"].isoformat()[:10] if isinstance(a.get("date"), date) else a.get("date")
        if wrong := ct.annotation_problems(day, a.get("text"), a.get("engine")):
            found += [f"annotations, entry {n}: {w}" for w in wrong]
        else:
            out.append((day, a.get("engine") or None, a["text"].strip()))
    return list(dict.fromkeys(out)), found


SECTIONS = ("schedule", "perspective", "main_analysis", "domain_types", "page_words", "actions", "annotations")


def read_tracking(path, kinds=None, analyses=None):
    """({section (SECTIONS): its value} of the usable ones that tracking.yaml has, {section: what is wrong with it});
    section '' for the file as a whole. kinds: {brand: kind} of the tracked brands, analyses: the names of the analyses
    (None = not checked)."""
    if not config.present(path):
        return {}, {}
    try:
        data = yaml.safe_load(_text(path)) or {}
    except (ValueError, yaml.YAMLError) as e:   # ValueError: ConfigError, or an impossible date
        return {}, {"": [f"can't be read: {' '.join(str(e).split())}"]}
    if not isinstance(data, dict):
        return {}, {"": ["expected a mapping of settings"]}
    if unknown := [f"unknown setting {k!r} (known: {', '.join(SECTIONS)})" for k in data if k not in SECTIONS]:
        return {}, {"": unknown}
    read = {"schedule": _schedule, "perspective": lambda v: _perspective(v, kinds),
            "main_analysis": lambda v: _main_analysis(v, analyses), "domain_types": _domain_types,
            "page_words": _page_words, "actions": actions, "annotations": _annotations}
    got = {k: read[k](v) for k, v in data.items()}
    return {k: v for k, (v, wrong) in got.items() if not wrong}, {k: wrong for k, (_, wrong) in got.items() if wrong}


def read_tracking_file(path=None, kinds=None, analyses=None, problems=None):
    """read_tracking()'s values."""
    path = path or config.TRACKING_FILE
    values, found = read_tracking(path, kinds, analyses)
    _give(tracking_lines(found, path), problems)
    return values


def tracking_lines(found, path):
    return [f"{path.name}: {p}" for wrong in found.values() for p in wrong]


def declared_in(values, found):
    """The site types of read_tracking()'s result; None when they can't be told."""
    return None if found.keys() & {"", "domain_types"} else site_types.Types(values.get("domain_types", {}))


def read_dashboards(folder=None, problems=None, check=dashboards.problems):
    """{key: dashboard} from the files of the folder: <key>.yaml each, the form of the core's starters. check: (key,
    dashboard) -> what is wrong with one; dashboards.boards.problems() reads its modules too, a layer above."""
    folder, out, found = folder or config.DASHBOARDS_DIR, {}, []
    try:
        files = sorted(folder.glob("*.yaml")) if folder.is_dir() else []
    except OSError as e:
        files, found = [], [f"{folder.name}: can't be read: {e}"]
    for path in files:
        name = f"{folder.name}/{path.name}"
        try:
            board = yaml.safe_load(_text(path))
        except (ValueError, yaml.YAMLError) as e:   # ValueError: ConfigError, or an impossible date
            found.append(f"{name}: can't be read: {' '.join(str(e).split())}")
            continue
        if not isinstance(board, dict):
            found.append(f"{name}: expected a mapping of settings")
            continue
        board = dashboards.DEFAULTS | board
        if wrong := check(path.stem, board):
            found += [f"{name}: {p}" for p in wrong]
        else:
            out[path.stem] = board
    _give(found, problems)
    return out


# ---- At the start -----------------------------------------------------------------------------------------------------

def _empty(con, table):
    return not con.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()


def fill(con):
    """Read into the database what it doesn't have yet: the empty tables, the settings not stored, the analyses it
    doesn't know. Every file read is checked before anything is written. A bad one stops a fresh database (no brands and
    no prompts): ConfigError with every problem, nothing written. In a database in use it is not loaded, and named in a
    printed line. Labels of a type that isn't declared are named too. Commits. Returns the number of prompts added."""
    at = paths()
    empty = {t for t in ("brands", "prompts", "domain_labels", "brand_notes") if _empty(con, t)}
    fresh = {"brands", "prompts"} <= empty
    stored = {r[0] for r in con.execute("SELECT key FROM settings")}
    bad, folders = [], analysis_folders(at.analyses, unread := [])   # bad: per file, what is wrong with it
    if unread:
        bad.append(unread)

    def usable(read, *args, **kw):
        """What the file holds; when it has a problem, nothing."""
        value = read(*args, problems=(found := []), **kw)
        if found:
            bad.append(found)
        return value if not found or fresh else type(value)()

    # The brands, and who they are: what the other files may name.
    brands = usable(read_brand_rows, at.brands) if "brands" in empty else {}
    nameless = fresh and brands is None                     # no brands.json, or one that can't be read
    kinds = {b["name"]: b["kind"] for b in ct.brands(con)} | {n: b["kind"] for n, b in (brands or {}).items()}
    renamed = ct.renamed_brands(con)
    if "brand_notes" in empty and "brands" not in empty:    # a database older than the notes; a bad file is no matter
        brands = {renamed.get(n, n): b for n, b in (read_brand_rows(at.brands, []) or {}).items()}
        brands = {n: b for n, b in brands.items() if n in kinds}

    known = {r[0] for r in con.execute("SELECT DISTINCT name FROM analyses")}
    analyses = _missing_analyses(con, at, folders, stored, known, None if nameless else kinds, bad)
    unsure = []                                             # not loaded, though nothing is wrong with the file
    if nameless:
        for name, parts in analyses.items():
            try:
                if "definition" in parts:
                    definitions.load(at.analyses / name, brand_names=())
            except definitions.DefinitionError as e:
                unsure.append([str(e)])
                del parts["definition"]

    names = None if unread else {*folders, *known}
    prompts = usable(read_prompts_file, at.prompts, analyses=names) if "prompts" in empty else []
    tracking, wrong = _missing_settings(con, at, stored, None if nameless else
                                        kinds | {old: kinds.get(new) for old, new in renamed.items()}, names)
    bad += [tracking_lines({k: v}, at.tracking) for k, v in wrong.items()]
    if nameless and tracking.get("perspective"):
        unsure.append([f"{at.tracking.name}: perspective: there are no brands yet"])
        del tracking["perspective"]
    types = declared_in(tracking, wrong) if "domain_types" in tracking or wrong else ct.site_types(con)
    labels = usable(read_label_rows, at.labels, brand_names=None if nameless else kinds, types=types) \
        if "domain_labels" in empty else {}

    boards = usable(read_dashboards, at.dashboards) if fresh and _only_starters(con) else {}

    if bad and fresh:
        con.rollback()
        raise ConfigError("\n".join(p for found in bad for p in found))
    for found in [*bad, *unsure]:
        print(f"Not loaded: {found[0]}" + (f" (and {len(found) - 1} more: src/check_config.py lists them)"
                                           if len(found) > 1 else ""))
    n_new = _store(con, brands or {}, prompts, labels, analyses)
    _store_dashboards(con, boards)
    # The main analysis: the first folder with a report; not while one is left out, since it stays once stored.
    reports = [n for n in folders if f"report.{n}" in stored or "report" in analyses.get(n, {})]
    if "main_analysis" not in tracking and reports and not bad:
        tracking["main_analysis"] = min(reports)
    if tracking.get("perspective"):
        tracking["perspective"] = renamed.get(tracking["perspective"], tracking["perspective"])
    _store_settings(con, tracking, analyses, stored)
    con.commit()
    if note := ct.undeclared_note(con):
        print(note)
    return n_new


def _only_starters(con):
    """Whether the dashboards are those the core brought, which nobody has touched."""
    return dashboards.every(con) == dashboards.starters() and not con.execute(
        "SELECT 1 FROM config_changes WHERE table_name = 'dashboards' LIMIT 1").fetchone()


def _store_dashboards(con, boards):
    """A new instance's own in place of the core's starters (one in use imports them), unless another process did
    it at the same moment."""
    if not boards:
        return
    db.lock_table(con, "dashboards")
    if _only_starters(con):
        for key in {**dashboards.starters(), **boards}:
            dashboards.put(con, key, boards.get(key))


def _missing_analyses(con, at, folders, stored, known, brand_names, bad):
    """{analysis: read_analysis()'s parts that the database lacks and the folder has}."""
    out = {}
    tested = {r[0] for r in con.execute("SELECT DISTINCT analysis FROM eval_cases")}
    for name in folders:
        folder = at.analyses / name
        lacks = set() if name in known else {"definition"}
        lacks |= {k for k, file in ct.FOLDER_SETTINGS.items()
                  if f"{k}.{name}" not in stored and config.present(folder / file)}
        if name not in tested and config.present(folder / CASES):
            lacks.add("eval")
        if lacks:
            parts, problems, _ = read_analysis(folder, brand_names)
            out[name] = {k: v for k, v in parts.items() if k in lacks}
            bad += [found for k, found in problems.items() if k in lacks]
    return out


def _missing_settings(con, at, stored, kinds, analyses):
    """read_tracking(), of the sections that the database lacks."""
    keys = {"perspective": "perspective", "main_analysis": "main_analysis", "domain_types": ct.TYPE_ORDER,
            "page_words": "page_words", "actions": "actions"}
    lacks = {section for section, key in keys.items() if key not in stored}
    if not (ct.setting(con, "schedule") or {}).keys() >= config.SCHEDULE.keys():
        lacks.add("schedule")
    if _empty(con, "annotations") and not con.execute(   # none left because an editor deleted them is not none yet
            "SELECT 1 FROM config_changes WHERE table_name = 'annotations'").fetchone():
        lacks.add("annotations")
    if not lacks:
        return {}, {}
    values, found = read_tracking(at.tracking, kinds, analyses)
    return ({k: v for k, v in values.items() if k in lacks},
            {k: wrong for k, wrong in found.items() if k in lacks or not k})


def _store(con, brands, prompts, labels, analyses):
    """The rows, unless another process stored them at the same moment (settings app start and first tick)."""
    con.executemany("INSERT INTO brands (name, kind, patterns) VALUES (?,?,?) ON CONFLICT (name) DO NOTHING",
                    [(n, b["kind"], json.dumps(b["patterns"], ensure_ascii=False)) for n, b in brands.items()])
    con.executemany("INSERT INTO brand_notes (brand_id, note) SELECT id, ? FROM brands WHERE name = ? "
                    "ON CONFLICT (brand_id) DO NOTHING", [(b["note"], n) for n, b in brands.items() if b["note"]])
    n_new = 0
    for p in prompts:
        row = con.execute(
            "INSERT INTO prompts (number, group_code, group_name, text, external_id, intent, weight, active) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id",
            (p["number"], p["group_code"], p["group_name"], p["text"], p["external_id"], p["intent"], p["weight"],
             p["active"])).fetchone()
        if row:
            con.executemany("INSERT INTO prompt_analyses (prompt_id, analysis) VALUES (?,?) ON CONFLICT DO NOTHING",
                            [(row[0], a) for a in p["analyses"]])
            n_new += 1
    ids = {b["name"]: b["id"] for b in ct.brands(con)}
    con.executemany("INSERT INTO domain_labels (domain, type, brand_id, source, note) VALUES (?,?,?,?,?) "
                    "ON CONFLICT (domain) DO NOTHING",
                    [(d, r["type"], ids.get(r["brand"]), r["source"], r["note"]) for d, r in labels.items()])
    if any(parts for parts in analyses.values()):
        db.lock_table(con, "analyses")
    for name, parts in analyses.items():
        if (d := parts.get("definition")) and not con.execute("SELECT 1 FROM analyses WHERE name = ?",
                                                              (name,)).fetchone():
            ct.add_version(con, name, d["version"], d["config"], d["prompt"], d["schema"])
        for n, case in enumerate(parts.get("eval", []), 1):
            ct.store_case(con, name, case, n)
    return n_new


def _store_settings(con, tracking, analyses, stored):
    settings = {"scheduler": {"enabled": False}}
    settings |= {k: tracking[k] for k in ("perspective", "main_analysis", "page_words", "actions") if k in tracking}
    settings |= {f"{k}.{name}": parts[k] for name, parts in analyses.items() for k in ct.FOLDER_SETTINGS if k in parts}
    if "domain_types" in tracking:
        types = site_types.Types(tracking["domain_types"])
        con.execute(f"DELETE FROM domain_types WHERE type NOT IN ({','.join('?' * len(types))})", list(types))
        con.executemany("INSERT INTO domain_types (type, type_group, role) VALUES (?,?,?) ON CONFLICT (type) DO UPDATE "
                        "SET type_group = excluded.type_group, role = excluded.role",
                        [(t, d["group"], d["role"]) for t, d in types.items()])
        settings[ct.TYPE_ORDER] = list(tracking["domain_types"])
    if "schedule" in tracking:
        db.lock_table(con, "settings")   # a tick may be storing the first start
        settings["schedule"] = {**tracking["schedule"], **(ct.setting(con, "schedule") or {})}
        con.execute("DELETE FROM settings WHERE key = 'schedule'")
    con.executemany("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT (key) DO NOTHING",
                    [(k, json.dumps(v, ensure_ascii=False, sort_keys=True)) for k, v in settings.items()
                     if k not in stored or k == "schedule"])
    if tracking.get("annotations") and _empty(con, "annotations"):
        con.executemany("INSERT INTO annotations (date, engine, text) VALUES (?,?,?)", tracking["annotations"])
