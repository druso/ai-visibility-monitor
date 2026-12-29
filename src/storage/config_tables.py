"""The configuration that editors change, in the database and nowhere else: brands, prompts, domain labels, site types,
analyses with their test cases, settings, annotations, and the log of every change (config_changes). Files bring rows in
and take them out (storage/config_files.py).

A write is validated and logged with the editor's name. The put_… functions leave the commit to the caller, so that an
import is one transaction; the others commit, for one edit on its own. They change only configuration: the light analysis (analysis/light.py) reads it for what is collected from then on, and past records keep
what they were read with (light_settings()). No Streamlit here.
"""
import functools
import json
import math
import re
from datetime import datetime, timedelta, timezone

import config
from common import site_types as rules
from llm import evaluate
from storage import alerts, db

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


def _json(value):
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def log(con, editor, table, key, old, new):
    """One config_changes row. old None = added, new None = deleted. The caller commits."""
    if not (editor or "").strip():
        raise ConfigError("an editor name is needed for the change log")
    con.execute("INSERT INTO config_changes (at, editor, table_name, key, old, new) VALUES (?,?,?,?,?,?)",
                (now(), editor.strip(), table, str(key), _json(old), _json(new)))


def _committed(put):
    """put, committed: for one edit on its own."""
    @functools.wraps(put)
    def save(con, *args, **kw):
        out = put(con, *args, **kw)
        con.commit()
        return out
    return save


# ---- The settings of an analysis --------------------------------------------------------------------------------------

def storable(text):
    """Whether a database can hold this text: Postgres takes no NUL, and UTF-8 has no half of a character pair, which a
    JSON file can write (\\u0000, \\ud83d)."""
    return "\0" not in text and not any("\ud800" <= c <= "\udfff" for c in text)


# The settings of an analysis, each a YAML file of its folder: setting key prefix -> file name.
# report: what the Perception page shows; explain: what each field and value means (the dashboard's explanations).
FOLDER_SETTINGS = {"report": "report.yaml", "explain": "explain.yaml"}


# What a report says of an analysis's fields, for the Perception page, the action rules and the brand candidates.
# section -> (the keys it needs, those it may have)
REPORT_SECTIONS = {"headline": (("field", "value"), ("label", "weak")), "tone": (("field",), ()),
                   "risks": (("field", "enum"), ("quote",)), "strengths": (("field", "enum"), ("quote",)),
                   "stances": (("field",), ("weak",))}
WEAK = "weak"                           # a section's key that is a list: the values worth improving
MISSED_BRANDS = "missed_brands_field"   # beside the sections: the field that lists brands the text search missed


def unstorable(value, where=""):
    """What JSON can't hold in a value read from YAML, at any depth: a settings row is JSON."""
    out, at = [], f"{where}: " if where else ""
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                out.append(f"{at}the key {k} must be a text: put it in quotes (YAML reads a bare yes as true)")
            out += unstorable(v, f"{where}.{k}" if where else str(k))
    elif isinstance(value, list):
        for v in value:
            out += unstorable(v, where)
    elif isinstance(value, str):
        if not storable(value):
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


def actions_problems(value):
    """What is wrong with an `actions` setting: ACTION_DEFAULTS' keys, each a number."""
    if not isinstance(value, dict):
        return ["it must be a mapping (min_answers: …, levers: …)"]
    out = [f"unknown entry {k!r} (known: {', '.join(ACTION_DEFAULTS)})" for k in value if k not in ACTION_DEFAULTS]
    out += [f"{k} must be a whole number, 1 or more" for k in ("min_answers", "stale_months", "organic_top")
            if k in value and not (type(value[k]) is int and value[k] >= 1)]
    levers, known = value.get("levers", {}), ACTION_DEFAULTS["levers"]
    if not isinstance(levers, dict):
        return [*out, "levers must be a mapping of rule: weight"]
    out += [f"levers has no rule {k!r} (known: {', '.join(known)})" for k in levers if k not in known]
    return out + [f"levers.{k} must be a number, 0 or more" for k, v in levers.items() if k in known and not (
        type(v) in (int, float) and math.isfinite(v) and v >= 0)]


def _form_problems(key, value, fields=None):
    """What is wrong with the form of a setting; [] for one without rules here."""
    kind = key.split(".", 1)[0] if "." in key else key
    if kind == "report":
        return report_problems(value, fields)
    check = {"explain": explain_problems, "actions": actions_problems, "page_words": rules.words_problems}.get(kind)
    return check(value) if check else []


def setting_problems(key, value, fields=None):
    """What is wrong with a setting about to be stored: its form, and what JSON can't hold."""
    try:
        return _form_problems(key, value, fields) + unstorable(value)
    except RecursionError:   # YAML can put a mapping in itself (&a, *a)
        return ["it contains itself"]


def checked_setting(con, key):
    """A `report.<analysis>` or `explain.<analysis>` setting, or None when it is missing or unusable (a bad one
    saved before the check existed must not break the pages that read it)."""
    value = setting(con, key)
    return value if value is not None and not _form_problems(key, value) else None


# ---- Site types and page words ----------------------------------------------------------------------------------------

TYPE_ORDER = "type_order"   # setting: the declared types' names, in the order the figures show their groups


def add_role_types(con):
    """The roles' own types, which every database has (config.ROLE_TYPES): the view source_details gives no owner
    without them. The caller commits."""
    con.executemany("INSERT INTO domain_types (type, type_group, role) VALUES (?,?,?) ON CONFLICT (type) DO NOTHING",
                    [(t, d["group"], d["role"]) for t, d in config.ROLE_TYPES.items()])


def site_types(con):
    """The instance's site types (common.site_types.Types), in their order. Read once per pass."""
    rows = {r["type"]: {"group": r["type_group"], "role": r["role"]}
            for r in con.execute("SELECT type, type_group, role FROM domain_types ORDER BY type")}
    order = [t for t in setting(con, TYPE_ORDER) or [] if t in rows]
    others = [t for t in rows if t not in order and rows[t] != config.ROLE_TYPES.get(t)]
    return rules.Types({t: rows[t] for t in [*order, *others]})


def declared_types(con):
    """{type: {group, role}} of the types the instance declares, in their order: without the roles' own types that it
    doesn't."""
    order = setting(con, TYPE_ORDER) or []
    return {t: d for t, d in site_types(con).items() if t in order or d != config.ROLE_TYPES.get(t)}


def page_words(con):
    """The words of the instance's industry: {list: [words]}, every list of config.PAGE_WORDS."""
    return {**config.PAGE_WORDS, **(setting(con, "page_words") or {})}


def _type(con, name):
    row = con.execute("SELECT type_group, role FROM domain_types WHERE type = ?", (name,)).fetchone()
    return {"group": row["type_group"], "role": row["role"]} if row else None


def put_type(con, editor, name, group, role=None):
    """Declare a site type, or change its group or role. A new one comes last in the order."""
    given = {"group": group, "role": name if name in config.ROLES else role or None}
    if problem := rules.type_problem(name, given):
        raise ConfigError(problem)
    before, after, order = _type(con, name), rules.declared(name, given), list(declared_types(con))
    if before != after:
        con.execute("INSERT INTO domain_types (type, type_group, role) VALUES (?,?,?) ON CONFLICT (type) DO UPDATE SET "
                    "type_group = excluded.type_group, role = excluded.role", (name, after["group"], after["role"]))
        log(con, editor, "domain_types", name, before, after)
    if name not in order:
        put_setting(con, editor, TYPE_ORDER, [*order, name])


save_type = _committed(put_type)


def put_type_order(con, editor, order):
    """The order of the types, which the figures show their groups in: every declared type once."""
    types = set(site_types(con)) - {config.UNCLASSIFIED}
    if len(set(order)) < len(order) or not types - set(config.ROLES) <= set(order) <= types:
        raise ConfigError("the order must name every declared type once")
    put_setting(con, editor, TYPE_ORDER, list(order))


save_type_order = _committed(put_type_order)


@_committed
def delete_type(con, editor, name):
    """Take back a declared type: refused while a label has it, and for a role's own, which is always there."""
    before = _type(con, name)
    if not before:
        raise ConfigError(f"no site type {name!r}")
    if name in config.ROLES:
        raise ConfigError(f"{name!r} is a role's own type, which is always there")
    if n := con.execute("SELECT COUNT(*) FROM domain_labels WHERE type = ?", (name,)).fetchone()[0]:
        raise ConfigError(f"{n} domain label{'s have' if n > 1 else ' has'} the type {name!r}: give them another first")
    con.execute("DELETE FROM domain_types WHERE type = ?", (name,))
    log(con, editor, "domain_types", name, before, None)
    put_setting(con, editor, TYPE_ORDER, [t for t in setting(con, TYPE_ORDER) or [] if t != name])


def undeclared_types(con):
    """{type: labels} of the labels whose type isn't declared. They stay as they are: no role, in the group `other`,
    until they get a declared type."""
    known = site_types(con).of_labels()
    return {r[0]: r[1] for r in con.execute("SELECT type, COUNT(*) FROM domain_labels GROUP BY type ORDER BY type")
            if r[0] not in known}


def undeclared_note(con):
    """A line naming them, or None."""
    if not (types := undeclared_types(con)):
        return None
    return (f"Domain labels of a type that isn't declared, shown in the group '{config.OTHER_GROUP}': "
            + ", ".join(f"{t} ({n})" for t, n in types.items())
            + ". Declare the type (Configuration › Site types), or give these domains a declared one.")


# ---- Readers --------------------------------------------------------------------------------------------------------

def brands(con):
    """The tracked brands: [{id, name, kind, patterns}], by name. A deleted one isn't: brand_kinds()."""
    return [{"id": r["id"], "name": r["name"], "kind": r["kind"], "patterns": json.loads(r["patterns"])}
            for r in con.execute("SELECT id, name, kind, patterns FROM brands WHERE deleted_at IS NULL ORDER BY name")]


def brand_names(con):
    return [b["name"] for b in brands(con)]


def brand_kinds(con):
    """{name: kind today} of every brand past records can name: the tracked ones and the deleted."""
    return {r["name"]: r["kind"] for r in con.execute("SELECT name, kind FROM brands")}


def own_brand_patterns(brands_):
    """Every pattern of our brands (kind own or own_property) among {name: (kind, patterns)}."""
    return [p for kind, patterns in brands_.values() if kind in OWN_KINDS for p in patterns]


def names_own_brand(text, patterns):
    text = re.sub(r"\s+", " ", text)   # as common.brands.squeeze(): patterns are written with plain spaces
    return any(re.search(p, text, re.I) for p in patterns)


def prompts_naming(con, brand=None):
    """{prompt id} of the prompts whose text names one of our brands (or this one), by today's brands: for a prompt
    shown without an answer. What an answer's question named is kept with it (question_brands)."""
    patterns = own_brand_patterns({b["name"]: (b["kind"], b["patterns"]) for b in brands(con)
                                   if brand in (None, b["name"])})
    return {r[0] for r in con.execute("SELECT id, text FROM prompts") if names_own_brand(r[1], patterns)}


LABELS = "SELECT l.domain, l.type, b.name AS brand, l.source, l.note FROM domain_labels l " \
         "LEFT JOIN brands b ON b.id = l.brand_id"


def labels(con):
    """{domain: (type, brand or None)} from domain_labels."""
    return {r["domain"]: (r["type"], r["brand"]) for r in con.execute(LABELS)}


def setting(con, key, default=None):
    row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def main_analysis(con):
    """The main analysis (setting `main_analysis`): the one Overview, Sources, Actions and the MCP server report, and
    whose missed brands and false-match flags are read. Other analyses of the same content show only in the
    selectors and on Compare analyses. The setting when it names a current analysis, else the first current one by
    name with report settings, else None."""
    names = [r[0] for r in con.execute("SELECT name FROM current_analyses ORDER BY name")]
    chosen = setting(con, "main_analysis")
    if chosen in names:
        return chosen
    return next((n for n in names if setting(con, f"report.{n}")), None)


def put_main_analysis(con, editor, name):
    """Make `name` (a current analysis) the main analysis. Logged."""
    if not con.execute("SELECT 1 FROM current_analyses WHERE name = ?", (name,)).fetchone():
        raise ConfigError(f"no current analysis named {name!r}")
    put_setting(con, editor, "main_analysis", name)


set_main_analysis = _committed(put_main_analysis)


def actions_settings(con):
    """The action thresholds and lever weights: ACTION_DEFAULTS overridden by the `actions` setting, whose other keys
    are ignored."""
    s = setting(con, "actions") or {}
    levers = s.get("levers", {})
    return {**{k: s.get(k, v) for k, v in ACTION_DEFAULTS.items()},
            "levers": {k: levers.get(k, v) for k, v in ACTION_DEFAULTS["levers"].items()}}


def light_tables(con):
    """(brands, labels, roles, words) as the light analysis reads them: [(id, name, kind, patterns)] of the tracked
    brands by id, [(domain, type, brand id or None)] by domain, {site type: role or None} and page_words(). In one
    statement, so an edit made meanwhile is in all or in none; sorted here, as each database sorts text its own way."""
    rows = con.execute(
        "SELECT 'brand' AS what, id, name, kind, patterns FROM brands WHERE deleted_at IS NULL "
        "UNION ALL SELECT 'label', brand_id, domain, type, NULL FROM domain_labels "
        "UNION ALL SELECT 'type', NULL, type, role, NULL FROM domain_types "
        "UNION ALL SELECT 'words', NULL, key, NULL, value FROM settings WHERE key = 'page_words'").fetchall()
    words = next((json.loads(r["patterns"]) for r in rows if r["what"] == "words"), {})
    return (sorted((r["id"], r["name"], r["kind"], json.loads(r["patterns"])) for r in rows if r["what"] == "brand"),
            sorted((r["name"], r["kind"], r["id"]) for r in rows if r["what"] == "label"),
            {**{t: d["role"] for t, d in config.ROLE_TYPES.items()},
             **{r["name"]: r["kind"] for r in rows if r["what"] == "type"}}, {**config.PAGE_WORDS, **words})


def light_settings(brands_, labels_, roles, words):
    """The configuration that the light analysis reads (light_tables()), as JSON. Part of its version
    (analysis/light.py), and kept with it (light_versions.config): the same configuration must give the same text."""
    return _json({"brands": brands_, "labels": labels_, "types": roles, "words": words})


def analysis_brands(con):
    """{brand name: [analyses]} for the brands named in a current analysis's trigger or stopper."""
    out = {}
    for r in con.execute("SELECT name, config FROM current_analyses"):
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
    """The perspective the dashboard and the MCP server open on (setting `perspective`): one of our brands' names, or
    None (our brands as one). Readers can still switch. Raises ConfigError when it names no brand of ours, which no
    write allows: no figure is read under an unintended "us"."""
    name = setting(con, "perspective")
    if problem := name and _not_ours(con, name):
        raise ConfigError(problem)
    return name or None


def _not_ours(con, name):
    kinds = {b["name"]: b["kind"] for b in brands(con)}
    if kinds.get(name) in OWN_KINDS:
        return None
    return (f"the default perspective {name!r} is {'a competitor' if name in kinds else 'no tracked brand'}; it must be "
            f"one of our brands ({', '.join(n for n, k in kinds.items() if k in OWN_KINDS) or 'none yet'})")


def put_perspective(con, editor, name):
    """The default perspective: one of our brands, or None."""
    if problem := name and _not_ours(con, name):
        raise ConfigError(problem)
    put_setting(con, editor, "perspective", name or None)


save_perspective = _committed(put_perspective)


def _default_perspective_guard(con, name, change):
    """Refuse a change that would leave the default perspective naming no brand of ours."""
    if setting(con, "perspective") == name:
        raise ConfigError(f"{name!r} is the default perspective: choose another before {change}")


# ---- Brands ---------------------------------------------------------------------------------------------------------

def pattern_problem(pattern):
    try:
        re.compile(pattern, re.I)
    except re.error as e:
        return f"pattern {pattern!r} is not a valid regular expression: {e}"
    return None


def brand_problems(name, kind, patterns, note=None):
    """What is wrong with a brand, as a list of messages."""
    out = []
    if not (name or "").strip():
        out.append("a brand needs a name")
    if kind not in KINDS:
        out.append(f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p.strip() for p in patterns):
        return [*out, "a brand needs at least one pattern"]
    if not all(storable(t) for t in (name or "", *patterns)):
        return [*out, "a text holds a character that can't be stored"]
    if note is not None and not (isinstance(note, str) and storable(note)):
        out.append("the note must be a text")
    return out + [problem for p in patterns if (problem := pattern_problem(p))]


def check_brand(name, kind, patterns, note=None):
    if problems := brand_problems(name, kind, patterns, note):
        raise ConfigError("; ".join(problems))


def put_brand(con, editor, name, kind, patterns, old_name=None, note=None):
    """Add a brand (old_name None; one with a deleted brand's name brings that brand back) or change one (kind,
    patterns, or its name: a rename is refused while a current analysis names the brand; making the default
    perspective's brand a competitor is refused). The default perspective follows a rename. Logged."""
    name, note = (name or "").strip(), (note or "").strip() or None
    check_brand(name, kind, patterns, note)
    before = None
    if old_name is not None:
        before = _brand(con, old_name)
    taken = con.execute("SELECT deleted_at FROM brands WHERE name = ?", (name,)).fetchone() if name != old_name else None
    if taken and not taken[0]:
        raise ConfigError(f"a brand named {name!r} exists already")
    if taken and before:
        raise ConfigError(f"a deleted brand was named {name!r} and past answers still name it: add {name!r} instead, "
                          "which brings it back")
    if old_name is not None and name != old_name and (used := analysis_brands(con).get(old_name)):
        raise ConfigError(f"{old_name!r} is named by the analysis {', '.join(used)}: change the analysis first")
    if old_name is not None and kind not in OWN_KINDS:
        _default_perspective_guard(con, old_name, f"making it a {kind}")
    after = {"name": name, "kind": kind, "patterns": patterns, "note": note}
    if before == after:
        return
    if before is None:
        con.execute("INSERT INTO brands (name, kind, patterns) VALUES (?,?,?) ON CONFLICT (name) DO UPDATE SET "
                    "kind = excluded.kind, patterns = excluded.patterns, deleted_at = NULL",
                    (name, kind, json.dumps(patterns, ensure_ascii=False)))
    else:
        con.execute("UPDATE brands SET name = ?, kind = ?, patterns = ? WHERE name = ?",
                    (name, kind, json.dumps(patterns, ensure_ascii=False), old_name))
    if note or before and before["note"]:   # one taken away stays as '': it isn't read from the file again
        con.execute("INSERT INTO brand_notes (brand_id, note) SELECT id, ? FROM brands WHERE name = ? "
                    "ON CONFLICT (brand_id) DO UPDATE SET note = excluded.note", (note or "", name))
    log(con, editor, "brands", name, before, after)
    if before and name != old_name and setting(con, "perspective") == old_name:
        put_setting(con, editor, "perspective", name)


save_brand = _committed(put_brand)


def brand_notes(con):
    """{brand's name: its note} of the brands that have one."""
    return dict(con.execute("SELECT b.name, n.note FROM brand_notes n JOIN brands b ON b.id = n.brand_id "
                            "WHERE n.note <> ''").fetchall())


def _brand(con, name):
    """A tracked brand as the change log keeps it. Raises ConfigError."""
    row = con.execute("SELECT name, kind, patterns FROM brands WHERE name = ? AND deleted_at IS NULL",
                      (name,)).fetchone()
    if not row:
        raise ConfigError(f"no brand named {name!r}")
    return {"name": row["name"], "kind": row["kind"], "patterns": json.loads(row["patterns"]),
            "note": brand_notes(con).get(name)}


@_committed
def delete_brand(con, editor, name):
    """Stop tracking a brand: refused while a current analysis names it, or while it is the default perspective. New
    answers aren't searched for it and no filter offers it; what past records found stays. Domain labels lose it (an
    official site stays official, with no tracked owner). Adding it again by its name brings it back."""
    before = _brand(con, name)
    if used := analysis_brands(con).get(name):
        raise ConfigError(f"{name!r} is named by the analysis {', '.join(used)}: change the analysis first")
    _default_perspective_guard(con, name, "deleting it")
    for r in con.execute(f"{LABELS} WHERE b.name = ?", (name,)).fetchall():
        con.execute("UPDATE domain_labels SET brand_id = NULL WHERE domain = ?", (r["domain"],))
        log(con, editor, "domain_labels", r["domain"], {"type": r["type"], "brand": name, "note": r["note"]},
            {"type": r["type"], "brand": None, "note": r["note"]})
    con.execute("UPDATE brands SET deleted_at = ? WHERE name = ?", (now(), name))
    log(con, editor, "brands", name, before, None)


# ---- Domain labels --------------------------------------------------------------------------------------------------

def label_problems(domain, type_, brand, brand_names, types):
    """What is wrong with a domain's label, as a list of messages. brand_names: the tracked brands (None = not checked);
    types: the site types (common.site_types.Types; None = not checked)."""
    out = []
    if not domain or "/" in domain or " " in domain:
        out.append(f"{domain!r} is not a domain (e.g. example.com)")
    if types is not None and type_ not in types.of_labels():
        out.append(f"unknown type {type_!r} (declared: {', '.join(types.of_labels())})")
    elif types is not None and brand and type_ not in types.of_brands():
        out.append(f"a brand only goes with {' or '.join(types.of_brands())}")
    if brand and brand_names is not None and brand not in brand_names:
        out.append(f"brand {brand!r} is not a tracked brand")
    return out


def _label(con, domain):
    """A domain's label as the change log keeps it, or None."""
    row = con.execute(f"{LABELS} WHERE l.domain = ?", (domain,)).fetchone()
    return {k: row[k] for k in ("type", "brand", "note")} if row else None


def put_label(con, editor, domain, type_, brand=None, note=None, source="app"):
    """Add or change a label. Logged. Returns True if something changed."""
    domain, brand, note = domain.strip().lower(), (brand or None), (note or None)
    if problems := label_problems(domain, type_, brand, brand_names(con), site_types(con)):
        raise ConfigError("; ".join(problems))
    before = _label(con, domain)
    after = {"type": type_, "brand": brand, "note": note}
    if before == after:
        return False
    brand_id = next((b["id"] for b in brands(con) if b["name"] == brand), None)
    con.execute("INSERT INTO domain_labels (domain, type, brand_id, source, note) VALUES (?,?,?,?,?) "
                "ON CONFLICT (domain) DO UPDATE SET type = excluded.type, brand_id = excluded.brand_id, "
                "source = excluded.source, note = excluded.note", (domain, type_, brand_id, source, note))
    log(con, editor, "domain_labels", domain, before, after)
    return True


save_label = _committed(put_label)


@_committed
def delete_label(con, editor, domain):
    before = _label(con, domain)
    if not before:
        raise ConfigError(f"no label for {domain!r}")
    con.execute("DELETE FROM domain_labels WHERE domain = ?", (domain,))
    log(con, editor, "domain_labels", domain, before, None)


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
    wrong = "the prompt text is empty" if not text else "" if storable(text) else \
        "the prompt text holds a character that can't be stored"
    return ([wrong] if wrong else []) + _weight_problems(weight)


def put_prompt(con, editor, text, group_code, group_name, intent=None, weight=1.0, analyses=(), external_id=None,
               active=1, number=None):
    """A new prompt (asked from the next collection on), with the analyses switched on. The text is never edited
    afterwards: a reworded prompt is a new row. number: the one it should have, unless another has it. Logged. Returns
    its id."""
    text = (text or "").strip()
    if problems := prompt_problems(text, weight):
        raise ConfigError("; ".join(problems))
    if con.execute("SELECT 1 FROM prompts WHERE text = ?", (text,)).fetchone():
        raise ConfigError("this prompt exists already (reactivate it instead)")
    if not number or con.execute("SELECT 1 FROM prompts WHERE number = ?", (number,)).fetchone():
        number = (con.execute("SELECT MAX(number) FROM prompts").fetchone()[0] or 0) + 1
    pid = con.execute("INSERT INTO prompts (number, group_code, group_name, text, intent, weight, external_id, active) "
                      "VALUES (?,?,?,?,?,?,?,?) RETURNING id", (number, group_code, group_name, text, intent or None,
                                                                float(weight), external_id or None, int(active))
                      ).fetchone()[0]
    for a in analyses:
        con.execute("INSERT INTO prompt_analyses (prompt_id, analysis) VALUES (?,?)", (pid, a))
    log(con, editor, "prompts", pid, None, {**_prompt(con, pid), "analyses": list(analyses)})
    return pid


add_prompt = _committed(put_prompt)


def change_prompt(con, editor, prompt_id, **fields):
    """Change a prompt's group, intent, weight, active flag or external id (never its text). Logged."""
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


update_prompt = _committed(change_prompt)


def prompt_ids(con, spec, active=True):
    """Prompt ids from `all` or numbers and ranges (`1-25,48`), by prompts.number; active: of active prompts only. Raises
    ConfigError."""
    rows = con.execute("SELECT id, number FROM prompts" + (" WHERE active = 1" if active else "")).fetchall()
    if spec == "all":
        return [r["id"] for r in rows]
    wanted = set()
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        if not (a.isdigit() and (b or a).isdigit()):
            raise ConfigError(f"{part.strip()!r} is no prompt number or range (1-25,48)")
        wanted |= set(range(int(a), int(b or a) + 1))
    by_number = {r["number"]: r["id"] for r in rows}
    if missing := sorted(wanted - set(by_number)):
        raise ConfigError(f"there is no {'active ' if active else ''}prompt numbered {', '.join(map(str, missing))}")
    return [by_number[n] for n in sorted(wanted)]


def put_switches(con, editor, analysis, prompt_ids, on):
    """Switch an analysis on or off for these prompts, for what is collected from now on: past records keep their marks.
    Logged, which dates it (switched_on_since()). Returns the rows changed."""
    n = 0
    for pid in prompt_ids:
        row = con.execute("SELECT 1 FROM prompt_analyses WHERE prompt_id = ? AND analysis = ?",
                          (pid, analysis)).fetchone()
        if on and not row:
            con.execute("INSERT INTO prompt_analyses (prompt_id, analysis) VALUES (?,?)", (pid, analysis))
            log(con, editor, "prompt_analyses", f"{pid}:{analysis}", None, {"on": True})
            n += 1
        elif not on and row:
            con.execute("DELETE FROM prompt_analyses WHERE prompt_id = ? AND analysis = ?", (pid, analysis))
            log(con, editor, "prompt_analyses", f"{pid}:{analysis}", {"on": True}, None)
            n += 1
    return n


switch_analysis = _committed(put_switches)


def switched_on_since(con, analysis):
    """{prompt id: the UTC date the analysis was last switched on for it} of the prompts that have it on; None: with the
    prompt itself, or by the first start."""
    out = {r[0]: None for r in con.execute("SELECT prompt_id FROM prompt_analyses WHERE analysis = ?", (analysis,))}
    for key, at in con.execute("SELECT key, at FROM config_changes WHERE table_name = 'prompt_analyses' "
                               "AND new IS NOT NULL ORDER BY id"):
        prompt_id, _, name = key.partition(":")
        if name == analysis and int(prompt_id) in out:
            out[int(prompt_id)] = at[:10]
    return out


# ---- Analyses -------------------------------------------------------------------------------------------------------

def _next_since(con, name):
    """A current_since for a version of this analysis: now, and later than every other version's."""
    db.lock_table(con, "analyses")
    at = datetime.now(timezone.utc)
    if last := con.execute("SELECT MAX(current_since) FROM analyses WHERE name = ?", (name,)).fetchone()[0]:
        at = max(at, datetime.fromisoformat(last) + timedelta(microseconds=1))
    return at.isoformat(timespec="microseconds")


def add_version(con, name, version, cfg, prompt, schema):
    """Store a new version of an analysis, the current one from now on. Not logged: put_analysis(). The caller
    commits."""
    con.execute("INSERT INTO analyses (name, version, current_since, config, prompt, schema) VALUES (?,?,?,?,?,?)",
                (name, version, _next_since(con, name), json.dumps(cfg, ensure_ascii=False), prompt,
                 json.dumps(schema, ensure_ascii=False)))


def put_analysis(con, editor, name, version, cfg, prompt, schema):
    """Make this content the analysis's current version (validated by the caller with llm.definitions.from_parts(),
    which gives the version). A content already known as a version becomes current again. Returns True if a new
    version row was added."""
    before = con.execute("SELECT version FROM current_analyses WHERE name = ?", (name,)).fetchone()
    if before and before[0] == version:
        return False
    known = con.execute("UPDATE analyses SET current_since = ? WHERE name = ? AND version = ?",
                        (_next_since(con, name), name, version)).rowcount
    if not known:
        add_version(con, name, version, cfg, prompt, schema)
    log(con, editor, "analyses", name, {"version": before[0]} if before else None, {"version": version})
    return not known


save_analysis = _committed(put_analysis)


# ---- Test cases of an analysis --------------------------------------------------------------------------------------

def eval_cases(con, analysis, only=None):
    """The test cases of an analysis, as llm.evaluate.load_cases() reads them from a folder. only: id prefixes."""
    return [evaluate.case(r["case_id"], json.loads(r["expected"]), json.loads(r["front"]), r["text"])
            for r in con.execute("SELECT * FROM eval_cases WHERE analysis = ? ORDER BY position, case_id", (analysis,))
            if not only or any(r["case_id"].startswith(p) for p in only)]


def put_case(con, editor, analysis, case, position=None):
    """Add or change a test case; a new one comes last unless a position is given. The log holds a hash of each content
    and not the content: the MCP server's role reads the log and has no right to the cases."""
    where = "analysis = ? AND case_id = ?", (analysis, case["id"])
    row = con.execute(f"SELECT * FROM eval_cases WHERE {where[0]}", where[1]).fetchone()
    before = row and evaluate.case(row["case_id"], json.loads(row["expected"]), json.loads(row["front"]), row["text"])
    if before == case:
        return
    if row:
        position = row["position"]
    elif position is None:
        position = 1 + (con.execute("SELECT MAX(position) FROM eval_cases WHERE analysis = ?",
                                    (analysis,)).fetchone()[0] or 0)
    store_case(con, analysis, case, position)
    log(con, editor, "eval_cases", f"{analysis}/{case['id']}", before and {"content": evaluate.version(before)},
        {"content": evaluate.version(case)})


def store_case(con, analysis, case, position):
    """Its row. Not logged; the caller commits."""
    expected, front, text = evaluate.parts(case)
    con.execute("INSERT INTO eval_cases (analysis, case_id, position, expected, front, text) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT (analysis, case_id) DO UPDATE SET position = excluded.position, "
                "expected = excluded.expected, front = excluded.front, text = excluded.text",
                (analysis, case["id"], position, json.dumps(expected, ensure_ascii=False),
                 json.dumps(front, ensure_ascii=False), text))


# ---- The scheduler switch ---------------------------------------------------------------------------------------------

def scheduler_enabled(con):
    """Whether ticks run the pipeline (setting `scheduler`; off by default)."""
    return bool((setting(con, "scheduler") or {}).get("enabled"))


def set_scheduler(con, editor, enabled):
    """Start (True) or pause (False) the pipeline: the next tick follows it. Logged. A start counts a provider's
    refusals from now (alerts.py)."""
    if enabled and not scheduler_enabled(con):
        alerts.start_again(con)
    set_setting(con, editor, "scheduler", {"enabled": bool(enabled)})


def heartbeat(con):
    """The tick service's last heartbeat (tick.py): {at, core_version, commit, service, database, keys, enabled}, or
    None."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = 'tick_heartbeat'").fetchone()
    return json.loads(row[0]) if row and row[0] else None


# ---- Settings and annotations ---------------------------------------------------------------------------------------

def put_setting(con, editor, key, value, fields=None):
    """Save a setting. Logged. Its form is checked first; report.<analysis> against the schema's fields too, when given
    (report_problems())."""
    if problems := setting_problems(key, value, fields):
        raise ConfigError(f"{key} not saved: " + "; ".join(problems))
    row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()   # a stored null is a value
    before = json.loads(row[0]) if row else None
    if row and before == value:
        return
    con.execute("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False, sort_keys=True)))
    log(con, editor, "settings", key, before, value)


set_setting = _committed(put_setting)


def annotation_problems(date, text, engine=None):
    out = []
    try:
        datetime.strptime(date, "%Y-%m-%d")
        ok = re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) and isinstance(text, str) and text.strip() and storable(text)
    except (TypeError, ValueError):
        ok = False
    if not ok:
        out.append("an annotation needs a date (YYYY-MM-DD) and a text")
    if engine and engine not in config.CORE_SETTINGS["ENGINES"]:
        out.append(f"unknown engine {engine!r} (known: {', '.join(config.CORE_SETTINGS['ENGINES'])})")
    return out


def put_annotation(con, editor, date, text, engine=None):
    if problems := annotation_problems(date, text, engine):
        raise ConfigError("; ".join(problems))
    aid = con.execute("INSERT INTO annotations (date, engine, text) VALUES (?,?,?) RETURNING id",
                      (date, engine or None, text.strip())).fetchone()[0]
    log(con, editor, "annotations", aid, None, {"date": date, "engine": engine or None, "text": text.strip()})
    return aid


add_annotation = _committed(put_annotation)


@_committed
def delete_annotation(con, editor, annotation_id):
    row = con.execute("SELECT date, engine, text FROM annotations WHERE id = ?", (annotation_id,)).fetchone()
    if not row:
        raise ConfigError(f"no annotation {annotation_id}")
    con.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
    log(con, editor, "annotations", annotation_id, dict(zip(("date", "engine", "text"), row)), None)
