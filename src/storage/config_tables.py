"""The configuration tables: brands, prompts, domain labels, settings, annotations, backfill requests, and the log of
every change (config_changes). The database is the source of truth. The files (brands.json, prompts.csv,
domain_types.csv, analyses/<name>/report.yaml and explain.yaml) only seed empty tables (seed()), and the app downloads the tables back
in the same formats to commit as the new seed.

Writes come from the dashboard's Configuration page: each one is validated, logged with the editor's name and
committed. They change only configuration: what is derived from it (mentions, page mentions, prompts.branded, the
light analyses) is rebuilt by the tick (or `rebuild.py`) when config_version() changes
(analysis.apply_config()). No Streamlit here.
"""
import csv
import hashlib
import io
import json
import math
import re
import zipfile
from datetime import datetime, timezone

import yaml

import config

KINDS = ("own", "own_property", "competitor")
OWN_KINDS = ("own", "own_property")

# The action rules' thresholds and lever weights (0 turns a rule off); the `actions` setting overrides any of them.
ACTION_DEFAULTS = {
    "min_answers": 2,         # a page must be cited in at least this many non-branded window answers
    "stale_months": 12,       # an own page older than this (published / modified) is stale
    "organic_top": 10,        # "ranks" = in Google's organic top N
    "levers": {
        "get_onto_page": 1.0, "lift_on_page": 0.8, "counter_risk": 0.8, "displace_competitor": 0.5,
        "own_the_source": 0.6, "strengthen_page": 0.6, "fix_broken_page": 1.0, "seo_gap": 0.4,
        "reseller_cited": 0.3,
    },
}


class ConfigError(ValueError):
    """A configuration write refused: the message says why, for the editor."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today():
    return now()[:10]


def _empty(con, table):
    return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def _json(value):
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def log(con, editor, table, key, old, new):
    """One config_changes row. old None = added, new None = deleted. The caller commits."""
    if not (editor or "").strip():
        raise ConfigError("an editor name is needed for the change log")
    con.execute("INSERT INTO config_changes (at, editor, table_name, key, old, new) VALUES (?,?,?,?,?,?)",
                (now(), editor.strip(), table, str(key), _json(old), _json(new)))


# ---- Seed files -----------------------------------------------------------------------------------------------------
# The rules of each file, for the seed, for the app's edits (the same *_problems() functions) and for the check of a
# whole folder (instance.check()). A reader given a list `problems` adds what is wrong to it, one line each, and returns
# what is usable; without one it raises ConfigError with every line.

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


def _storable(text):
    """Whether a database can hold this text: Postgres takes no NUL, and UTF-8 has no half of a character pair, which a
    JSON file can write (\\u0000, \\ud83d)."""
    return "\0" not in text and not any("\ud800" <= c <= "\udfff" for c in text)


def read_brands_file(path=None, problems=None):
    """{name: (kind, [patterns])} from brands.json. A brand with a problem is in it, less the patterns that don't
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
            found += [f"{path.name}: {name}: {p}" for p in brand_problems(name, b.get("kind"), b.get("patterns"))]
        patterns = b["patterns"] if isinstance(b.get("patterns"), list) else []
        brands[name] = (b.get("kind"), [p for p in patterns if isinstance(p, str) and not _pattern_problem(p)])
    if brands is not None and all(k in KINDS and k != "own" for k, _ in brands.values()):
        found.append(f"{path.name}: no brand of kind own")
    _give(found, problems)
    return brands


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


def read_prompts_file(path=None, own_patterns=None, analyses=None, problems=None):
    """Rows of prompts.csv: number, group_code, group_name, text, external_id, analyses (`;`-joined), and optionally
    intent and weight. `branded` is computed from our brands' patterns (default: those of brands.json). analyses: the
    names that can be switched on (None = not checked). A row with a problem is left out."""
    if own_patterns is None:
        own_patterns = own_brand_patterns(read_brands_file() or {})
    path = path or config.PROMPTS_FILE
    rows, found, numbers, texts = [], [], {}, {}   # numbers, texts: the line each was first on
    columns = ("number", "group_code", "group_name", "text")
    for line, r in _csv_rows(path, columns, found) if config.present(path) else ():
        number, text, weight = r["number"].strip(), r["text"].strip(), (r.get("weight") or "").strip() or 1
        names = [a.strip() for a in (r.get("analyses") or "").split(";") if a.strip()]
        wrong = prompt_problems(text, weight)
        if not re.fullmatch("[0-9]{1,18}", number) or not 0 < int(number) <= MAX_NUMBER:
            wrong.append(f"the number must be a whole number above 0, at most {MAX_NUMBER}, not {number!r}")
        elif (first := numbers.setdefault(int(number), line)) != line:
            wrong.append(f"prompt number {int(number)} is already on line {first}")
        if text and (first := texts.setdefault(text, line)) != line:
            wrong.append(f"the same text as line {first}")
        if not r["group_code"].strip():
            wrong.append("the group code is empty")
        if analyses is not None:
            wrong += [f"no analysis folder {a!r}" for a in names if a not in analyses]
        if wrong:
            found += [f"{path.name}, line {line}: {w}" for w in wrong]
            continue
        rows.append({**r, "number": int(number), "text": text, "external_id": r.get("external_id") or None,
                     "analyses": names, "intent": (r.get("intent") or "").strip() or None, "weight": float(weight),
                     "branded": int(names_own_brand(text, own_patterns))})
    _give(found, problems)
    return rows


def _label_rows(path=None, brand_names=None, problems=None, check_types=True):
    """{domain: {type, brand, source, note}} from domain_types.csv, an empty cell as None. A row with a problem is left
    out."""
    path = path or config.DOMAIN_TYPES_FILE
    labels, found = {}, []
    for line, r in _csv_rows(path, ("domain", "type", "brand"), found) if config.present(path) else ():
        r = {k: r.get(k, "").strip() for k in ("domain", "type", "brand", "source", "note")}
        domain = r.pop("domain").lower()
        wrong = label_problems(domain, r["type"], r["brand"], brand_names, check_types)
        if domain in labels:
            wrong.append(f"{domain} is listed twice")
        found += [f"{path.name}, line {line}: {w}" for w in wrong]
        if not wrong:
            labels[domain] = {k: v or None for k, v in r.items()}
    _give(found, problems)
    return labels


def read_labels_file(path=None, brand_names=None, problems=None, check_types=True):
    """{domain: (type, brand or None)} from domain_types.csv. brand_names: the brands a label may name (None = not
    checked); check_types False: nor are the types."""
    return {d: (r["type"], r["brand"]) for d, r in _label_rows(path, brand_names, problems, check_types).items()}


# Per-analysis settings seeded from a YAML file of the analysis's folder: setting key prefix -> file name.
# report: what the Perception page shows; explain: what each field and value means (the dashboard's explanations).
FOLDER_SETTINGS = {"report": "report.yaml", "explain": "explain.yaml"}


# What a report says of an analysis's fields, for the Perception page, the action rules and the brand candidates.
# section -> (the keys it needs, those it may have)
REPORT_SECTIONS = {"headline": (("field", "value"), ("label", "weak")), "tone": (("field",), ()),
                   "risks": (("field", "enum"), ("quote",)), "strengths": (("field", "enum"), ("quote",)),
                   "stances": (("field",), ("weak",))}
WEAK = "weak"                           # a section's key that is a list: the values worth improving
MISSED_BRANDS = "missed_brands_field"   # beside the sections: the field that lists brands the text search missed


def _unstorable(value, where=""):
    """What JSON can't hold in a value read from YAML, at any depth: a settings row is JSON."""
    out, at = [], f"{where}: " if where else ""
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                out.append(f"{at}the key {k} must be a text: put it in quotes (YAML reads a bare yes as true)")
            out += _unstorable(v, f"{where}.{k}" if where else str(k))
    elif isinstance(value, list):
        for v in value:
            out += _unstorable(v, where)
    elif isinstance(value, str):
        if not _storable(value):
            out.append(f"{at}a text holds a character that can't be stored")
    elif value is not None and not isinstance(value, int) and not (isinstance(value, float) and math.isfinite(value)):
        out.append(f"{at}{value} can't be stored: put it in quotes")   # a date, .nan
    return out


def _scalar(v):
    return isinstance(v, (str, int, float, bool)) and v != ""


def report_problems(value, fields=None):
    """What is wrong with a `report.<analysis>` setting (REPORT_SECTIONS), as a list of messages; [] when it is usable.
    fields: those of the analysis's schema (llm.flatten.fields()), to check that it has what the report names. Without
    them only the form is checked, as for a stored report: a schema edited later can't blank a page."""
    if not isinstance(value, dict):
        return ["it must be a mapping (headline: …, tone: …)"]
    out = []
    for section, (required, optional) in REPORT_SECTIONS.items():
        if section not in value:
            continue
        s = value[section]
        if not isinstance(s, dict):
            out.append(f"{section} must be a mapping ({', '.join(f'{r}: …' for r in required)})")
            continue
        wrong = [f"{section} needs {k}" for k in required if not _scalar(s.get(k))]
        wrong += [f"{section}.{k} must be a text" for k in optional if k in s and k != WEAK and not _scalar(s[k])]
        if WEAK in optional and WEAK in s and not (isinstance(s[WEAK], list) and all(map(_scalar, s[WEAK]))):
            wrong.append(f"{section}.{WEAK} must be a list of values ([] when none is)")
        out += wrong or ([] if fields is None else _report_misfits(section, s, fields))
    if MISSED_BRANDS in value:
        name = value[MISSED_BRANDS]
        if not (isinstance(name, str) and name):
            out.append(f"{MISSED_BRANDS} must be a text")
        elif fields is not None and not any(f["name"] == name and f["kind"] == "strings" and f["listed"]
                                            for f in fields):
            out.append(f"{MISSED_BRANDS}: the schema has no top-level list of texts {name!r}")
    return out


def _not_among(values, allowed, where, field):
    """A message per value that is not one of a field's fixed values: the same type too (YAML reads a bare no as
    false)."""
    known = {_json(v) for v in allowed}
    return [f"{where}: {v!r} is no value of {field} ({', '.join(map(str, allowed))})"
            + (": YAML reads a bare yes, no, on or off as true or false, put it in quotes" if isinstance(v, bool)
               else "")
            for v in values if _json(v) not in known]


def _report_misfits(section, s, fields):
    """What a section of a report names that the schema's fields don't have."""
    def find(kind, **have):
        return next((f for f in fields if f["name"] == s["field"] and f["kind"] == kind
                     and all(f[k] == v for k, v in have.items())), None)

    if section in ("headline", "tone"):
        if not (f := find("enum", record="")):
            return [f"{section}.field: the schema has no top-level field {s['field']!r} with fixed values"]
        if section == "headline":
            weak = s.get(WEAK, [])
            return [*_not_among([s["value"]], f["values"], "headline.value", s["field"]),
                    *_not_among(weak, f["values"], "headline.weak", s["field"]),
                    *([f"headline.weak: {s['value']!r} is the headline value, not a weak one"]
                      if _json(s["value"]) in map(_json, weak) else [])]
    elif section == "stances":
        if not (f := find("stances")):
            return [f"stances.field: the schema has no object {s['field']!r} of objects with fixed values"]
        return _not_among(s.get(WEAK, []), f["values"], "stances.weak", s["field"])
    else:
        if not (f := find("occurrence", enum=s["enum"])):
            return [f"{section}: the schema has no list of objects {s['field']!r} whose {s['enum']!r} has fixed values"]
        if "quote" in s and s["quote"] not in f["texts"]:
            return [f"{section}.quote: {s['quote']!r} is no text field of {s['field']}"]
    return []


def report_warnings(value):
    """The sections and keys of a report that nothing reads: ignored, since a newer core may know them."""
    if not isinstance(value, dict):
        return []
    out = [f"unknown section {k!r}, ignored" for k in value if k not in REPORT_SECTIONS and k != MISSED_BRANDS]
    for section, keys in REPORT_SECTIONS.items():
        if isinstance(value.get(section), dict):
            out += [f"unknown key {section}.{k}, ignored" for k in value[section] if k not in (*keys[0], *keys[1])]
    return out


def explain_problems(value):
    """What is wrong with an `explain.<analysis>` setting ({field: {text, values: {value: text}, keys: {key:
    text}}}), as a list of messages; [] when it is usable."""
    if not isinstance(value, dict):
        return ["it must be a mapping (field: {text: …, values: …})"]
    out = []
    for name, e in value.items():
        if not isinstance(e, dict):
            out.append(f"{name} must be a mapping (text: …, values: …)")
            continue
        if "text" in e and not _scalar(e["text"]):
            out.append(f"{name}.text must be a text")
        for k in ("values", "keys"):
            if k in e and not (isinstance(e[k], dict) and all(_scalar(t) for t in e[k].values())):
                out.append(f"{name}.{k} must be a mapping of value: text")
    return out


def _form_problems(key, value, fields=None):
    """What is wrong with the form of a setting of FOLDER_SETTINGS; [] for any other."""
    kind = key.split(".", 1)[0] if "." in key else None
    return report_problems(value, fields) if kind == "report" else explain_problems(value) if kind == "explain" else []


def setting_problems(key, value, fields=None):
    """What is wrong with a setting about to be stored: its form, and what JSON can't hold."""
    try:
        return _form_problems(key, value, fields) + _unstorable(value)
    except RecursionError:   # YAML can put a mapping in itself (&a, *a)
        return ["it contains itself"]


def checked_setting(con, key):
    """A `report.<analysis>` or `explain.<analysis>` setting, or None when it is missing or unusable (a bad one
    saved before the check existed must not break the pages that read it)."""
    value = setting(con, key)
    return value if value is not None and not _form_problems(key, value) else None


def read_folder_setting(folder, kind, fields=None):
    """(value, problems) of the report.yaml or explain.yaml (FOLDER_SETTINGS) of an analysis's folder."""
    file = FOLDER_SETTINGS[kind]
    try:
        value = yaml.safe_load(_text(folder / file))
        found = setting_problems(f"{kind}.{folder.name}", value, fields)
    except (ValueError, yaml.YAMLError) as e:   # ValueError: ConfigError, or an impossible date
        value, found = None, [" ".join(str(e).split())]
    return value, [f"analyses/{folder.name}/{file}: {p}" for p in found]


def seed(con):
    """Fill the empty configuration tables, and the settings not yet stored, from the seed files; the database is the
    source of truth for the rest, whose files are not read. Every file is read and checked before anything is written. A
    bad one stops a fresh database (no brands and no prompts): ConfigError with every problem, nothing written. In a
    database in use it is not loaded, and named in a printed line. The declared domain types come from settings.yaml
    each time, and labels of a type it doesn't declare are named. Commits. Returns the number of prompts added."""
    empty = {t for t in ("brands", "prompts", "domain_labels") if _empty(con, t)}
    fresh = {"brands", "prompts"} <= empty
    stored = {r[0] for r in con.execute("SELECT key FROM settings")}
    bad, folders = [], analysis_folders(problems=(unread := []))   # bad: per file, what is wrong with it
    if unread:
        bad.append(unread)

    def usable(read, *args, **kw):
        """What the file holds; when it has a problem, nothing."""
        value = read(*args, problems=(found := []), **kw)
        if found:
            bad.append(found)
        return value if not found or fresh else type(value)()

    brands_ = usable(read_brands_file) if "brands" in empty else {}
    names = None if fresh and brands_ is None else {*brand_names(con), *(brands_ or {})}
    prompts = usable(read_prompts_file, own_patterns=[*own_patterns(con), *own_brand_patterns(brands_ or {})],
                     analyses=None if unread else folders) if "prompts" in empty else []
    labels_ = usable(_label_rows, brand_names=names) if "domain_labels" in empty else {}
    settings, reports, bad_report = {"scheduler": {"enabled": False}}, [], False
    for kind, file in FOLDER_SETTINGS.items():
        for name in folders:
            key, folder, found = f"{kind}.{name}", config.ANALYSES_DIR / name, []
            if not config.present(folder / file):
                continue
            if key not in stored:
                settings[key], found = read_folder_setting(folder, kind)
            if found:
                bad.append(found)
                bad_report |= kind == "report"
                del settings[key]
            elif kind == "report":
                reports.append(name)
    if bad and fresh:
        con.rollback()
        raise ConfigError("\n".join(p for found in bad for p in found))
    for found in bad:
        print(f"Not loaded: {found[0]}" + (f" (and {len(found) - 1} more: src/check_config.py lists them)"
                                           if len(found) > 1 else ""))
    sync_domain_types(con)
    con.executemany("INSERT INTO brands (name, kind, patterns) VALUES (?,?,?) ON CONFLICT (name) DO NOTHING",
                    [(n, k, json.dumps(p, ensure_ascii=False)) for n, (k, p) in (brands_ or {}).items()])
    n_new = 0
    for p in prompts:
        row = con.execute(
            "INSERT INTO prompts (number, group_code, group_name, text, external_id, branded, intent, weight) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING RETURNING id",
            (p["number"], p["group_code"], p["group_name"], p["text"], p["external_id"], p["branded"],
             p["intent"], p["weight"])).fetchone()
        if not row:      # seeded at the same moment by another process (dashboard start and first tick)
            continue
        pid = row[0]
        con.executemany("INSERT INTO prompt_analyses (prompt_id, analysis, since) VALUES (?,?,?) "
                        "ON CONFLICT DO NOTHING", [(pid, a, today()) for a in p["analyses"]])
        n_new += 1
    con.executemany("INSERT INTO domain_labels (domain, type, brand, source, note) VALUES (?,?,?,?,?) "
                    "ON CONFLICT (domain) DO NOTHING",
                    [(d, r["type"], r["brand"], r["source"], r["note"]) for d, r in labels_.items()])
    # The main analysis: the first folder with a report; not while one is left out, since it stays once stored.
    if reports and not bad_report and not unread:
        settings["main_analysis"] = min(reports)
    con.executemany("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT (key) DO NOTHING",
                    [(k, _json(v)) for k, v in settings.items()])
    con.commit()
    if note := undeclared_note(con):
        print(note)
    return n_new


# ---- Domain types ---------------------------------------------------------------------------------------------------

def label_types():
    """The types a label can have: every declared one but `unclassified`, which is having no label."""
    return [t for t in config.DOMAIN_TYPES if t != config.UNCLASSIFIED]


def brand_types():
    """The types whose label can name a brand: the site of its owner, or of one who resells it."""
    return config.types_with("official", "reseller")


def sync_domain_types(con):
    """Make the table domain_types, which the view source_details reads, what settings.yaml declares. Writes only a
    difference. The caller commits."""
    declared = {t: (d["group"], d["role"]) for t, d in config.DOMAIN_TYPES.items()}
    stored = {r["type"]: (r["type_group"], r["role"])
              for r in con.execute("SELECT type, type_group, role FROM domain_types")}
    for t in stored.keys() - declared.keys():
        con.execute("DELETE FROM domain_types WHERE type = ?", (t,))
    changed = [(t, *d) for t, d in declared.items() if stored.get(t) != d]
    if changed:
        con.executemany("INSERT INTO domain_types (type, type_group, role) VALUES (?,?,?) ON CONFLICT (type) "
                        "DO UPDATE SET type_group = excluded.type_group, role = excluded.role", changed)


def undeclared_types(con):
    """{type: labels} of the labels whose type settings.yaml doesn't declare. They stay as they are: no role, in the
    group `other`, until they get a declared type."""
    return {r[0]: r[1] for r in con.execute("SELECT type, COUNT(*) FROM domain_labels GROUP BY type ORDER BY type")
            if r[0] not in label_types()}


def undeclared_note(con):
    """A line naming them, or None."""
    if not (types := undeclared_types(con)):
        return None
    return ("Domain labels of a type that settings.yaml doesn't declare, shown in the group "
            f"'{config.OTHER_GROUP}': " + ", ".join(f"{t} ({n})" for t, n in types.items())
            + ". Declare the type (domain_types), or give these domains a declared one (src/labels.py).")


# ---- Readers --------------------------------------------------------------------------------------------------------

def brands(con):
    """Every brand: [{id, name, kind, patterns}], by name."""
    return [{"id": r["id"], "name": r["name"], "kind": r["kind"], "patterns": json.loads(r["patterns"])}
            for r in con.execute("SELECT id, name, kind, patterns FROM brands ORDER BY name")]


def brand_names(con):
    return [r[0] for r in con.execute("SELECT name FROM brands ORDER BY name")]


def own_brand_patterns(brands_):
    """Every pattern of our brands (kind own or own_property) among {name: (kind, patterns)}."""
    return [p for kind, patterns in brands_.values() if kind in OWN_KINDS for p in patterns]


def own_patterns(con):
    return own_brand_patterns({b["name"]: (b["kind"], b["patterns"]) for b in brands(con)})


def names_own_brand(text, patterns):
    text = re.sub(r"\s+", " ", text)   # as common.brands.squeeze(): patterns are written with plain spaces
    return any(re.search(p, text, re.I) for p in patterns)


def labels(con):
    """{domain: (type, brand or None)} from domain_labels."""
    return {r["domain"]: (r["type"], r["brand"]) for r in con.execute("SELECT domain, type, brand FROM domain_labels")}


def setting(con, key, default=None):
    row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def main_analysis(con):
    """The main analysis (setting `main_analysis`): the one Overview, Sources, Actions and the MCP server report, and
    whose missed brands and false-match flags are read. Other analyses of the same content show only in the
    selectors and on Compare analyses. The setting when it names a current analysis, else the first current one by
    name with report settings, else None."""
    names = [r[0] for r in con.execute("SELECT name FROM analyses WHERE is_current = 1 ORDER BY name")]
    chosen = setting(con, "main_analysis")
    if chosen in names:
        return chosen
    return next((n for n in names if setting(con, f"report.{n}")), None)


def set_main_analysis(con, editor, name):
    """Make `name` (a current analysis) the main analysis. Logged."""
    if not con.execute("SELECT 1 FROM analyses WHERE name = ? AND is_current = 1", (name,)).fetchone():
        raise ConfigError(f"no current analysis named {name!r}")
    set_setting(con, editor, "main_analysis", name)


def actions_settings(con):
    """The action thresholds and lever weights: ACTION_DEFAULTS overridden by the `actions` setting, whose other keys
    are ignored."""
    s = setting(con, "actions") or {}
    levers = s.get("levers", {})
    return {**{k: s.get(k, v) for k, v in ACTION_DEFAULTS.items()},
            "levers": {k: levers.get(k, v) for k, v in ACTION_DEFAULTS["levers"].items()}}


def _hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def matching_hash(con):
    """Hash of what brand matching, domain classification and the page-type rules read: brands, domain labels, and the
    domain types and words settings.yaml declares (the light analyses' version includes it)."""
    return _hash({"brands": [(b["name"], b["kind"], b["patterns"]) for b in brands(con)],
                  "labels": sorted((d, t, b) for d, (t, b) in labels(con).items()),
                  "types": config.DOMAIN_TYPES, "words": config.PAGE_WORDS})


def config_version(con):
    """Hash of brands, domain labels, declared types and words, and active prompts: when it changes, the tick
    and rebuild.py rebuild what is derived from them (analysis.apply_config())."""
    prompts = [tuple(r) for r in con.execute("SELECT id, text FROM prompts WHERE active = 1 ORDER BY id")]
    return _hash({"matching": matching_hash(con), "prompts": prompts})


def analysis_brands(con):
    """{brand name: [analyses]} for the brands named in a current analysis's trigger or stopper."""
    out = {}
    for r in con.execute("SELECT name, config FROM analyses WHERE is_current = 1"):
        cfg = json.loads(r["config"])
        for section in ("trigger", "stopper"):
            cond = cfg.get(section)
            if isinstance(cond, dict):
                for b in cond.get("brands", []):
                    out.setdefault(b, []).append(r["name"])
    return out


def renamed_brands(con):
    """{old name: current name} from the brand renames in the change log (chains followed), so past LLM results
    that name a brand by an old name still find it."""
    out = {}
    for r in con.execute("SELECT old, new FROM config_changes WHERE table_name = 'brands' AND old IS NOT NULL "
                         "AND new IS NOT NULL ORDER BY id"):
        old, new = json.loads(r["old"])["name"], json.loads(r["new"])["name"]
        if old != new:
            for k, v in out.items():
                if v == old:
                    out[k] = new
            out[old] = new
    return out


def default_perspective(con):
    """The instance's default perspective (setting `perspective`, config.PERSPECTIVE): the current name of that brand
    of ours (a rename in Configuration is followed), or None (our brands as one) when unset. Raises ConfigError when
    it names no brand, or a brand that isn't ours: no figure is read under an unintended "us"."""
    name = config.PERSPECTIVE
    if not name:
        return None
    current = renamed_brands(con).get(name, name)
    kinds = {b["name"]: b["kind"] for b in brands(con)}
    if kinds.get(current) not in OWN_KINDS:
        own = [n for n, k in kinds.items() if k in OWN_KINDS]
        what = "no brand" if current not in kinds else f"a brand of kind {kinds[current]}"
        raise ConfigError(f"settings.yaml sets perspective: {name!r}, which is {what}; it must be one of our brands "
                          f"({', '.join(own) or 'none yet'}), or be removed")
    return current


def _default_perspective_guard(con, name, change):
    """Refuse a change that would leave the default perspective naming no brand of ours."""
    try:
        default = default_perspective(con)
    except ConfigError:
        return
    if default == name:
        raise ConfigError(f"{name!r} is the default perspective (settings.yaml, perspective): change settings.yaml "
                          f"before {change}")


# ---- Brands ---------------------------------------------------------------------------------------------------------

def _pattern_problem(pattern):
    try:
        re.compile(pattern, re.I)
    except re.error as e:
        return f"pattern {pattern!r} is not a valid regular expression: {e}"
    return None


def brand_problems(name, kind, patterns):
    """What is wrong with a brand, as a list of messages."""
    out = []
    if not (name or "").strip():
        out.append("a brand needs a name")
    if kind not in KINDS:
        out.append(f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p.strip() for p in patterns):
        return [*out, "a brand needs at least one pattern"]
    if not all(_storable(t) for t in (name or "", *patterns)):
        return [*out, "a text holds a character that can't be stored"]
    return out + [problem for p in patterns if (problem := _pattern_problem(p))]


def check_brand(name, kind, patterns):
    if problems := brand_problems(name, kind, patterns):
        raise ConfigError("; ".join(problems))


def save_brand(con, editor, name, kind, patterns, old_name=None):
    """Add a brand (old_name None) or change one (kind, patterns, or its name: a rename is refused while a current
    analysis names the brand, and carries over to the domain labels; making the default perspective's brand a
    competitor is refused). Logged and committed."""
    name = (name or "").strip()
    check_brand(name, kind, patterns)
    before = None
    if old_name is not None:
        row = con.execute("SELECT name, kind, patterns FROM brands WHERE name = ?", (old_name,)).fetchone()
        if not row:
            raise ConfigError(f"no brand named {old_name!r}")
        before = {"name": row["name"], "kind": row["kind"], "patterns": json.loads(row["patterns"])}
    if name != old_name and con.execute("SELECT 1 FROM brands WHERE name = ?", (name,)).fetchone():
        raise ConfigError(f"a brand named {name!r} exists already")
    if old_name is not None and name != old_name and (used := analysis_brands(con).get(old_name)):
        raise ConfigError(f"{old_name!r} is named by the analysis {', '.join(used)}: change the analysis first")
    if old_name is not None and kind not in OWN_KINDS:
        _default_perspective_guard(con, old_name, f"making it a {kind}")
    after = {"name": name, "kind": kind, "patterns": patterns}
    if before == after:
        return
    if before is None:
        con.execute("INSERT INTO brands (name, kind, patterns) VALUES (?,?,?)",
                    (name, kind, json.dumps(patterns, ensure_ascii=False)))
    else:
        con.execute("UPDATE brands SET name = ?, kind = ?, patterns = ? WHERE name = ?",
                    (name, kind, json.dumps(patterns, ensure_ascii=False), old_name))
        if name != old_name:
            for d, t, n in con.execute("SELECT domain, type, note FROM domain_labels WHERE brand = ?",
                                       (old_name,)).fetchall():
                con.execute("UPDATE domain_labels SET brand = ? WHERE domain = ?", (name, d))
                log(con, editor, "domain_labels", d, {"type": t, "brand": old_name, "note": n},
                    {"type": t, "brand": name, "note": n})
    log(con, editor, "brands", name, before, after)
    con.commit()


def delete_brand(con, editor, name):
    """Delete a brand: refused while a current analysis names it, or while it is the default perspective. Domain labels lose it (an official site stays
    official, with no tracked owner). Its mentions go with it (ON DELETE CASCADE)."""
    row = con.execute("SELECT name, kind, patterns FROM brands WHERE name = ?", (name,)).fetchone()
    if not row:
        raise ConfigError(f"no brand named {name!r}")
    if used := analysis_brands(con).get(name):
        raise ConfigError(f"{name!r} is named by the analysis {', '.join(used)}: change the analysis first")
    _default_perspective_guard(con, name, "deleting it")
    for d, t, n in con.execute("SELECT domain, type, note FROM domain_labels WHERE brand = ?", (name,)).fetchall():
        con.execute("UPDATE domain_labels SET brand = NULL WHERE domain = ?", (d,))
        log(con, editor, "domain_labels", d, {"type": t, "brand": name, "note": n}, {"type": t, "brand": None, "note": n})
    con.execute("DELETE FROM brands WHERE name = ?", (name,))
    log(con, editor, "brands", name, {"name": row["name"], "kind": row["kind"], "patterns": json.loads(row["patterns"])},
        None)
    con.commit()


# ---- Domain labels --------------------------------------------------------------------------------------------------

def label_problems(domain, type_, brand, brand_names, check_types=True):
    """What is wrong with a domain's label, as a list of messages. brand_names: the tracked brands (None = not checked);
    check_types False: the declared types aren't known."""
    out = []
    if not domain or "/" in domain or " " in domain:
        out.append(f"{domain!r} is not a domain (e.g. example.com)")
    if check_types and type_ not in label_types():
        out.append(f"unknown type {type_!r} (settings.yaml, domain_types, declares {', '.join(label_types())})")
    elif check_types and brand and type_ not in brand_types():
        out.append(f"a brand only goes with {' or '.join(brand_types())}")
    if brand and brand_names is not None and brand not in brand_names:
        out.append(f"brand {brand!r} is not a tracked brand")
    return out


def save_label(con, editor, domain, type_, brand=None, note=None, source="app"):
    """Add or change a label. Logged and committed. Returns True if something changed."""
    domain, brand, note = domain.strip().lower(), (brand or None), (note or None)
    if problems := label_problems(domain, type_, brand, brand_names(con)):
        raise ConfigError("; ".join(problems))
    row = con.execute("SELECT type, brand, note FROM domain_labels WHERE domain = ?", (domain,)).fetchone()
    before = dict(zip(("type", "brand", "note"), row)) if row else None
    after = {"type": type_, "brand": brand, "note": note}
    if before == after:
        return False
    con.execute("INSERT INTO domain_labels (domain, type, brand, source, note) VALUES (?,?,?,?,?) "
                "ON CONFLICT (domain) DO UPDATE SET type = excluded.type, brand = excluded.brand, "
                "source = excluded.source, note = excluded.note", (domain, type_, brand, source, note))
    log(con, editor, "domain_labels", domain, before, after)
    con.commit()
    return True


def label_changes(con, path=None):
    """What the labels file has that the table lacks or has otherwise: (new, changed, only_here). new and changed: rows
    {domain, type, brand, note, source, before}, before the table's {type, brand, note} or None; only_here: the domains
    labelled in the table alone, which an import leaves. A bad file raises ConfigError."""
    labels = _label_rows(path, brand_names(con))
    here = {r["domain"]: {"type": r["type"], "brand": r["brand"], "note": r["note"]}
            for r in con.execute("SELECT domain, type, brand, note FROM domain_labels")}
    new, changed = [], []
    for d, r in labels.items():
        if here.get(d) != {k: r[k] for k in ("type", "brand", "note")}:
            (changed if d in here else new).append({"domain": d, **r, "before": here.get(d)})
    return new, changed, sorted(here.keys() - labels.keys())


def delete_label(con, editor, domain):
    row = con.execute("SELECT type, brand, note FROM domain_labels WHERE domain = ?", (domain,)).fetchone()
    if not row:
        raise ConfigError(f"no label for {domain!r}")
    con.execute("DELETE FROM domain_labels WHERE domain = ?", (domain,))
    log(con, editor, "domain_labels", domain, dict(zip(("type", "brand", "note"), row)), None)
    con.commit()


# ---- Prompts --------------------------------------------------------------------------------------------------------

MAX_NUMBER, MAX_WEIGHT = 1_000_000_000, 1000   # well within what Postgres's columns hold
PROMPT_FIELDS = ("group_code", "group_name", "intent", "weight", "active", "external_id")


def _prompt(con, prompt_id):
    row = con.execute(f"SELECT id, number, text, {', '.join(PROMPT_FIELDS)} FROM prompts WHERE id = ?",
                      (prompt_id,)).fetchone()
    if not row:
        raise ConfigError(f"no prompt {prompt_id}")
    return {k: row[k] for k in row.keys()}


def _weight_problems(weight):
    try:
        ok = 1 / MAX_WEIGHT <= float(weight) <= MAX_WEIGHT
    except (TypeError, ValueError):
        ok = False
    return [] if ok else [f"the weight must be a number, {1 / MAX_WEIGHT} to {MAX_WEIGHT}"]


def prompt_problems(text, weight):
    """What is wrong with a prompt's own text and weight, as a list of messages."""
    wrong = "the prompt text is empty" if not text else "" if _storable(text) else \
        "the prompt text holds a character that can't be stored"
    return ([wrong] if wrong else []) + _weight_problems(weight)


def add_prompt(con, editor, text, group_code, group_name, intent=None, weight=1.0, analyses=()):
    """A new prompt (collected from the next run), with the analyses switched on from today. The text is never
    edited afterwards: a reworded prompt is a new row. Returns its id."""
    text = (text or "").strip()
    if problems := prompt_problems(text, weight):
        raise ConfigError("; ".join(problems))
    if con.execute("SELECT 1 FROM prompts WHERE text = ?", (text,)).fetchone():
        raise ConfigError("this prompt exists already (reactivate it instead)")
    number = (con.execute("SELECT MAX(number) FROM prompts").fetchone()[0] or 0) + 1
    branded = int(names_own_brand(text, own_patterns(con)))
    pid = con.execute("INSERT INTO prompts (number, group_code, group_name, text, branded, intent, weight) "
                      "VALUES (?,?,?,?,?,?,?) RETURNING id",
                      (number, group_code, group_name, text, branded, intent or None, float(weight))).fetchone()[0]
    for a in analyses:
        con.execute("INSERT INTO prompt_analyses (prompt_id, analysis, since) VALUES (?,?,?)", (pid, a, today()))
    log(con, editor, "prompts", pid, None, {**_prompt(con, pid), "analyses": list(analyses)})
    con.commit()
    return pid


def update_prompt(con, editor, prompt_id, **fields):
    """Change a prompt's group, intent, weight, active flag or external id (never its text)."""
    if bad := set(fields) - set(PROMPT_FIELDS):
        raise ConfigError(f"cannot edit {sorted(bad)} (editable: {', '.join(PROMPT_FIELDS)})")
    if "weight" in fields and (problems := _weight_problems(fields["weight"])):
        raise ConfigError("; ".join(problems))
    before = _prompt(con, prompt_id)
    changed = {k: v for k, v in fields.items() if before[k] != v}
    if not changed:
        return
    con.execute(f"UPDATE prompts SET {', '.join(f'{k} = ?' for k in changed)} WHERE id = ?",
                (*changed.values(), prompt_id))
    log(con, editor, "prompts", prompt_id, {k: before[k] for k in changed}, changed)
    con.commit()


def recompute_branded(con):
    """prompts.branded from our brands' current patterns. The caller commits. Returns the prompts changed."""
    pats, n = own_patterns(con), 0
    for pid, text, branded in con.execute("SELECT id, text, branded FROM prompts").fetchall():
        b = int(names_own_brand(text, pats))
        if b != branded:
            con.execute("UPDATE prompts SET branded = ? WHERE id = ?", (b, pid))
            n += 1
    return n


def switch_analysis(con, editor, analysis, prompt_ids, on):
    """Switch an analysis on (from today: forward only) or off for these prompts. Returns the rows changed."""
    n = 0
    for pid in prompt_ids:
        row = con.execute("SELECT since FROM prompt_analyses WHERE prompt_id = ? AND analysis = ?",
                          (pid, analysis)).fetchone()
        if on and not row:
            con.execute("INSERT INTO prompt_analyses (prompt_id, analysis, since) VALUES (?,?,?)",
                        (pid, analysis, today()))
            log(con, editor, "prompt_analyses", f"{pid}:{analysis}", None, {"since": today()})
            n += 1
        elif not on and row:
            con.execute("DELETE FROM prompt_analyses WHERE prompt_id = ? AND analysis = ?", (pid, analysis))
            log(con, editor, "prompt_analyses", f"{pid}:{analysis}", {"since": row[0]}, None)
            n += 1
    con.commit()
    return n


def request_backfill(con, editor, analysis, prompt_ids=None, date_from=None):
    """Ask the tick to queue an analysis's earlier items (tasks.analyse.backfill()). Returns the request id."""
    rid = con.execute("INSERT INTO analysis_backfills (analysis, prompt_ids, date_from, requested_at, editor) "
                      "VALUES (?,?,?,?,?) RETURNING id",
                      (analysis, _json(list(prompt_ids)) if prompt_ids is not None else None, date_from, now(),
                       editor)).fetchone()[0]
    log(con, editor, "analysis_backfills", rid, None,
        {"analysis": analysis, "prompt_ids": prompt_ids, "date_from": date_from})
    con.commit()
    return rid


def pending_backfills(con):
    return con.execute("SELECT id, analysis, prompt_ids, date_from, editor FROM analysis_backfills "
                       "WHERE done_at IS NULL ORDER BY id").fetchall()


def finish_backfill(con, request_id, editor, counts):
    """Mark a request done: its total in n_queued, the counts by kind in the change log. The caller commits."""
    con.execute("UPDATE analysis_backfills SET done_at = ?, n_queued = ? WHERE id = ?",
                (now(), sum(counts.values()), request_id))
    log(con, editor, "analysis_backfills", request_id, {"done_at": None}, {"queued": counts})


# ---- Analyses -------------------------------------------------------------------------------------------------------

def save_analysis(con, editor, name, version, cfg, prompt, schema):
    """Make this content the analysis's current version (validated by the caller with llm.definitions.from_parts(),
    which gives the version). A content already known as a version becomes current again. Returns True if a new
    version row was added."""
    before = con.execute("SELECT version FROM analyses WHERE name = ? AND is_current = 1", (name,)).fetchone()
    if before and before[0] == version:
        return False
    known = con.execute("SELECT 1 FROM analyses WHERE name = ? AND version = ?", (name, version)).fetchone()
    con.execute("UPDATE analyses SET is_current = 0 WHERE name = ?", (name,))
    if known:
        con.execute("UPDATE analyses SET is_current = 1 WHERE name = ? AND version = ?", (name, version))
    else:
        con.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) VALUES (?,?,1,?,?,?)",
                    (name, version, json.dumps(cfg, ensure_ascii=False), prompt,
                     json.dumps(schema, ensure_ascii=False)))
    log(con, editor, "analyses", name, {"version": before[0]} if before else None, {"version": version})
    con.commit()
    return not known


# ---- False matches confirmed by hand --------------------------------------------------------------------------------
# An analysis with a false_match_field only flags brands it thinks the text search mistook (an alert, Data quality).
# A person confirms a flag here; only confirmed ones change the figures.

ITEM_TABLES = {"answer": ("mentions", "response_id"), "page": ("page_mentions", "version_id")}


def trigger_brands(cfg):
    """The tracked brands an analysis config's trigger names (`trigger: always` names none)."""
    trigger = cfg.get("trigger")
    return list(trigger.get("brands") or []) if isinstance(trigger, dict) else []


def result_status(trigger, found, confirmed):
    """`false_match` when the analysis's trigger brands found in the item are all confirmed false matches (nothing
    real triggered it); else `ok`."""
    hit = [b for b in trigger if b in found]
    return "false_match" if hit and all(b in confirmed for b in hit) else "ok"


def confirmed_false_matches(con, item_type, item_id):
    return {r[0] for r in con.execute("SELECT brand FROM confirmed_false_matches WHERE item_type = ? AND item_id = ?",
                                      (item_type, item_id))}


def confirm_false_match(con, editor, item_type, item_id, brand, confirmed=True):
    """Confirm (or withdraw) that `brand`, found by the text search in this answer or page version, is not that brand.
    Logged; the item's analysis results get their status again. Returns True if something changed."""
    if item_type not in ITEM_TABLES:
        raise ConfigError(f"unknown item type {item_type!r}")
    item_id, have = int(item_id), brand in confirmed_false_matches(con, item_type, int(item_id))
    if have == confirmed:
        return False
    key = f"{item_type}:{item_id}:{brand}"
    if confirmed:
        con.execute("INSERT INTO confirmed_false_matches (item_type, item_id, brand, editor, at) VALUES (?,?,?,?,?)",
                    (item_type, item_id, brand, editor, now()))
        log(con, editor, "confirmed_false_matches", key, None, {"confirmed": True})
    else:
        con.execute("DELETE FROM confirmed_false_matches WHERE item_type = ? AND item_id = ? AND brand = ?",
                    (item_type, item_id, brand))
        log(con, editor, "confirmed_false_matches", key, {"confirmed": True}, None)
    _restatus(con, item_type, item_id)
    con.commit()
    return True


def _restatus(con, item_type, item_id):
    table, col = ITEM_TABLES[item_type]
    found = {r[0] for r in con.execute(f"SELECT b.name FROM {table} m JOIN brands b ON b.id = m.brand_id "
                                       f"WHERE m.{col} = ?", (item_id,))}
    confirmed = confirmed_false_matches(con, item_type, item_id)
    for rid, cfg in con.execute(f"SELECT r.id, a.config FROM analysis_results r JOIN analyses a "
                                f"ON a.name = r.analysis AND a.version = r.version WHERE r.{col} = ?",
                                (item_id,)).fetchall():
        con.execute("UPDATE analysis_results SET status = ? WHERE id = ?",
                    (result_status(trigger_brands(json.loads(cfg)), found, confirmed), rid))


# ---- The scheduler switch ---------------------------------------------------------------------------------------------

def scheduler_enabled(con):
    """Whether ticks run the pipeline (setting `scheduler`; off by default)."""
    return bool((setting(con, "scheduler") or {}).get("enabled"))


def set_scheduler(con, editor, enabled):
    """Start (True) or pause (False) the pipeline: the next tick follows it. Logged."""
    set_setting(con, editor, "scheduler", {"enabled": bool(enabled)})


def collect_every_days(con):
    """Days between scheduled collections: setting `schedule` (Configuration › Schedule), else config.SCHEDULE."""
    days = (setting(con, "schedule") or {}).get("collect_every_days")
    return int(days) if days else config.SCHEDULE["collect_every_s"] // 86400


def set_collect_every_days(con, editor, days):
    """Collect every `days` days (whole days, config.COLLECT_EVERY_DAYS), counted from the start of the last scheduled
    collection. Logged."""
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise ConfigError("the interval is a whole number of days") from None
    low, high = config.COLLECT_EVERY_DAYS
    if not low <= days <= high:
        raise ConfigError(f"the interval must be {low} to {high} days")
    set_setting(con, editor, "schedule", {"collect_every_days": days})


def heartbeat(con):
    """The tick service's last heartbeat (tick.py): {at, core_version, commit, service, database, keys, enabled}, or
    None."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = 'tick_heartbeat'").fetchone()
    return json.loads(row[0]) if row and row[0] else None


# ---- Settings and annotations ---------------------------------------------------------------------------------------

def set_setting(con, editor, key, value, fields=None):
    """Save a setting (logged). report.<analysis> (against the schema's fields, when given: report_problems()) and
    explain.<analysis> are checked first."""
    if problems := setting_problems(key, value, fields):
        raise ConfigError(f"{key} not saved: " + "; ".join(problems))
    before = setting(con, key)
    if before == value:
        return
    con.execute("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, _json(value)))
    log(con, editor, "settings", key, before, value)
    con.commit()


def add_annotation(con, editor, date, text, engine=None):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or "") or not (text or "").strip():
        raise ConfigError("an annotation needs a date (YYYY-MM-DD) and a text")
    aid = con.execute("INSERT INTO annotations (date, engine, text) VALUES (?,?,?) RETURNING id",
                      (date, engine or None, text.strip())).fetchone()[0]
    log(con, editor, "annotations", aid, None, {"date": date, "engine": engine, "text": text.strip()})
    con.commit()
    return aid


def delete_annotation(con, editor, annotation_id):
    row = con.execute("SELECT date, engine, text FROM annotations WHERE id = ?", (annotation_id,)).fetchone()
    if not row:
        raise ConfigError(f"no annotation {annotation_id}")
    con.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
    log(con, editor, "annotations", annotation_id, dict(zip(("date", "engine", "text"), row)), None)
    con.commit()


# ---- Downloads (the seed formats) -----------------------------------------------------------------------------------

def _csv(header, rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return out.getvalue()


def prompts_csv(con):
    """The active prompts as prompts.csv."""
    switches = {}
    for pid, a in con.execute("SELECT prompt_id, analysis FROM prompt_analyses ORDER BY analysis"):
        switches.setdefault(pid, []).append(a)
    rows = con.execute("SELECT id, number, group_code, group_name, text, external_id, intent, weight FROM prompts "
                       "WHERE active = 1 ORDER BY number").fetchall()
    return _csv(["number", "group_code", "group_name", "text", "external_id", "analyses", "intent", "weight"],
                [(r["number"], r["group_code"], r["group_name"], r["text"], r["external_id"] or "",
                  ";".join(switches.get(r["id"], [])), r["intent"] or "", f"{r['weight']:g}") for r in rows])


def domain_types_csv(con):
    rows = con.execute("SELECT domain, type, brand, source, note FROM domain_labels ORDER BY domain").fetchall()
    return _csv(["domain", "type", "brand", "source", "note"], [tuple(v or "" for v in r) for r in rows])


def brands_json(con):
    """The brands as brands.json (notes kept from the seed file for brands still there)."""
    try:
        notes = {n: b.get("note") for n, b in json.loads(config.BRANDS_FILE.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, AttributeError):   # no file, or a bad one, which a database in use doesn't read
        notes = {}
    out = {b["name"]: {"kind": b["kind"], "patterns": b["patterns"], **({"note": notes[b["name"]]}
                                                                         if notes.get(b["name"]) else {})}
           for b in brands(con)}
    return json.dumps(out, ensure_ascii=False, indent=2) + "\n"


def analysis_zip(con, name):
    """The current version of an analysis as its folder (analysis.yaml, prompt.md, schema.json, report.yaml,
    explain.yaml), zipped.
    YAML comments of the original folder are not kept."""
    row = con.execute("SELECT config, prompt, schema FROM analyses WHERE name = ? AND is_current = 1",
                      (name,)).fetchone()
    if not row:
        raise ConfigError(f"no current analysis {name!r}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{name}/analysis.yaml", yaml.safe_dump(json.loads(row["config"]), sort_keys=False,
                                                           allow_unicode=True, width=120))
        z.writestr(f"{name}/prompt.md", row["prompt"])
        z.writestr(f"{name}/schema.json", json.dumps(json.loads(row["schema"]), ensure_ascii=False, indent=2) + "\n")
        for kind, file in FOLDER_SETTINGS.items():
            if (value := setting(con, f"{kind}.{name}")) is not None:
                z.writestr(f"{name}/{file}", yaml.safe_dump(value, sort_keys=False, allow_unicode=True, width=120))
    return buf.getvalue()
