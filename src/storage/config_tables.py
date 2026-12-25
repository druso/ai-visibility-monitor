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
import re
import zipfile
from datetime import datetime, timezone

import yaml

import config

KINDS = ("own", "own_property", "competitor")
OWN_KINDS = ("own", "own_property")

# The action rules' thresholds and lever weights; the `actions` setting overrides any of them.
ACTION_DEFAULTS = {
    "min_answers": 2,         # a page must be cited in at least this many non-branded window answers
    "stale_months": 12,       # an own page older than this (published / modified) is stale
    "organic_top": 10,        # "ranks" = in Google's organic top N
    "lift_value": "passing",  # the headline field's value that makes "Lift us on a page" fire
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

def read_brands_file(path=None):
    """{name: (kind, [patterns])} from brands.json; {} when the configuration has none."""
    path = path or config.BRANDS_FILE
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {name: (b["kind"], b["patterns"]) for name, b in data.items()}


def read_prompts_file(path=None, own_patterns=None):
    """Rows of prompts.csv: number, group_code, group_name, text, external_id, analyses (`;`-joined), and optionally
    intent and weight. `branded` is computed from our brands' patterns (default: the seed brands). A number used twice
    raises ValueError naming both lines."""
    if own_patterns is None:
        own_patterns = [p for kind, pats in config.BRANDS.values() if kind in OWN_KINDS for p in pats]
    path = path or config.PROMPTS_FILE
    if not path.exists():
        return []
    rows, lines = [], {}   # lines: prompt number -> the line its record starts on
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for r in reader:
            r["number"] = int(r["number"])
            line = reader.line_num - sum(v.count("\n") for v in r.values() if isinstance(v, str))
            if r["number"] in lines:
                raise ValueError(f"{path}, line {line}: prompt number {r['number']} is already on line "
                                 f"{lines[r['number']]}")
            lines[r["number"]] = line
            rows.append(r)
    for r in rows:
        r["branded"] = int(names_own_brand(r["text"], own_patterns))
        r["external_id"] = r.get("external_id") or None
        r["analyses"] = [a.strip() for a in (r.get("analyses") or "").split(";") if a.strip()]
        r["intent"] = (r.get("intent") or "").strip() or None
        r["weight"] = float(r.get("weight") or 1)
    return rows


def read_labels_file(path=None, brand_names=None):
    """{domain: (type, brand or None)} from domain_types.csv. A bad row raises ValueError naming its line."""
    brand_names = set(config.BRANDS) if brand_names is None else set(brand_names)
    path = path or config.DOMAIN_TYPES_FILE
    labels = {}
    if not path.exists():
        return labels
    with open(path, newline="", encoding="utf-8") as f:
        for line, row in enumerate(csv.DictReader(f), 2):
            d, t, b = row["domain"].strip().lower(), row["type"].strip(), (row["brand"] or "").strip() or None
            try:
                check_label(d, t, b, brand_names)
            except ConfigError as e:
                raise ValueError(f"{path}, line {line}: {e}") from None
            if d in labels:
                raise ValueError(f"{path}, line {line}: {d} is listed twice")
            labels[d] = (t, b)
    return labels


def _read_label_rows(path=None):
    path = path or config.DOMAIN_TYPES_FILE
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["domain"].strip().lower(): r for r in csv.DictReader(f)}


# Per-analysis settings seeded from a YAML file of the analysis's folder: setting key prefix -> file name.
# report: what the Perception page shows; explain: what each field and value means (the dashboard's explanations).
FOLDER_SETTINGS = {"report": "report.yaml", "explain": "explain.yaml"}


# section -> required keys (the Perception page reads them)
REPORT_SECTIONS = {"headline": ("field", "value"), "tone": ("field",), "risks": ("field", "enum"),
                   "strengths": ("field", "enum"), "stances": ("field",)}


def _scalar(v):
    return isinstance(v, (str, int, float, bool)) and v != ""


def report_problems(value):
    """What is wrong with a `report.<analysis>` setting (REPORT_SECTIONS; label and quote optional), as a list of
    messages; [] when it is usable."""
    if not isinstance(value, dict):
        return ["it must be a mapping (headline: …, tone: …)"]
    out = [f"unknown section {k!r} (expected {', '.join(REPORT_SECTIONS)})" for k in value if k not in REPORT_SECTIONS]
    for section, required in REPORT_SECTIONS.items():
        if section not in value:
            continue
        s = value[section]
        if not isinstance(s, dict):
            out.append(f"{section} must be a mapping ({', '.join(f'{r}: …' for r in required)})")
            continue
        out += [f"{section} needs {r}" for r in required if not _scalar(s.get(r))]
        out += [f"{section}.{k} must be a text" for k in ("label", "quote") if k in s and not _scalar(s[k])]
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


SETTING_CHECKS = {"report": report_problems, "explain": explain_problems}


def checked_setting(con, key):
    """A `report.<analysis>` or `explain.<analysis>` setting, or None when it is missing or unusable (a bad one
    saved before the check existed must not break the pages that read it)."""
    value = setting(con, key)
    return value if value is not None and not SETTING_CHECKS[key.split(".", 1)[0]](value) else None


def read_folder_settings(kind, root=None):
    """{analysis: settings} from analyses/<name>/<FOLDER_SETTINGS[kind]>, for the folders that have one."""
    root = root or config.ANALYSES_DIR
    out = {}
    for p in sorted(root.glob(f"*/{FOLDER_SETTINGS[kind]}")):
        if not p.parent.name.startswith(("_", ".")):
            out[p.parent.name] = yaml.safe_load(p.read_text(encoding="utf-8"))
    return out


def read_reports(root=None):
    """{analysis: report settings} from analyses/<name>/report.yaml, for the folders that have one."""
    return read_folder_settings("report", root)


def seed(con):
    """Fill the empty configuration tables from the seed files; settings missing a key get its default. Tables that
    have rows are left alone: the database is the source of truth. The declared domain types come from settings.yaml
    each time, and labels of a type it doesn't declare are named. Commits. Returns the number of prompts added."""
    sync_domain_types(con)
    if _empty(con, "brands"):
        con.executemany("INSERT INTO brands (name, kind, patterns) VALUES (?,?,?) ON CONFLICT (name) DO NOTHING",
                        [(n, k, json.dumps(p, ensure_ascii=False)) for n, (k, p) in read_brands_file().items()])
    n_new = 0
    if _empty(con, "prompts"):
        for p in read_prompts_file(own_patterns=own_patterns(con)):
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
    if _empty(con, "domain_labels"):
        names = brand_names(con)
        labels, rows = read_labels_file(brand_names=names), _read_label_rows()
        con.executemany("INSERT INTO domain_labels (domain, type, brand, source, note) VALUES (?,?,?,?,?) "
                        "ON CONFLICT (domain) DO NOTHING",
                        [(d, t, b, (rows[d].get("source") or "").strip() or None,
                          (rows[d].get("note") or "").strip() or None) for d, (t, b) in labels.items()])
    defaults = {"actions": ACTION_DEFAULTS, "scheduler": {"enabled": False},
                **{f"{kind}.{n}": r for kind in FOLDER_SETTINGS for n, r in read_folder_settings(kind).items()}}
    # The main analysis: the Actions page's former `analysis` key if one was set, else the first folder with a report.
    main = (setting(con, "actions") or {}).get("analysis") or min(read_folder_settings("report"), default=None)
    if main:
        defaults["main_analysis"] = main
    con.executemany("INSERT INTO settings (key, value) VALUES (?,?) ON CONFLICT (key) DO NOTHING",
                    [(k, _json(v)) for k, v in defaults.items()])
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


def own_patterns(con):
    """Every pattern of our brands (kind own or own_property)."""
    return [p for b in brands(con) if b["kind"] in OWN_KINDS for p in b["patterns"]]


def names_own_brand(text, patterns):
    text = re.sub(r"\s+", " ", text)   # as common.brands.squeeze(): patterns are written with plain spaces
    return any(re.search(p, text, re.I) for p in patterns)


def labels(con):
    """{domain: (type, brand or None)} from domain_labels."""
    return {r["domain"]: (r["type"], r["brand"]) for r in con.execute("SELECT domain, type, brand FROM domain_labels")}


def our_domains(con):
    """The domains of our own sites: a label whose type has the role official, with a brand of kind own or
    own_property."""
    types = config.types_with("official")
    return {r["domain"] for r in con.execute(
        "SELECT l.domain FROM domain_labels l JOIN brands b ON b.name = l.brand "
        f"WHERE l.type IN ({','.join('?' * len(types))}) AND b.kind IN ({','.join('?' * len(OWN_KINDS))})",
        [*types, *OWN_KINDS])}


def is_ours(domain, ours):
    """True when the domain, or a domain it is a subdomain of, is one of `ours` (our_domains())."""
    return any(domain == d or domain.endswith("." + d) for d in ours)


def setting(con, key, default=None):
    row = con.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def main_analysis(con):
    """The main analysis (setting `main_analysis`): the one Overview, Sources, Actions and the MCP server report, and
    whose `missed_brands` and false-match flags are read. Other analyses of the same content show only in the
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
    """The action thresholds and lever weights: ACTION_DEFAULTS overridden by the `actions` setting."""
    s = setting(con, "actions", {}) or {}
    return {**ACTION_DEFAULTS, **{k: v for k, v in s.items() if k != "levers"},
            "levers": {**ACTION_DEFAULTS["levers"], **s.get("levers", {})}}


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

def check_brand(name, kind, patterns):
    if not (name or "").strip():
        raise ConfigError("a brand needs a name")
    if kind not in KINDS:
        raise ConfigError(f"kind must be one of {', '.join(KINDS)}")
    if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p.strip() for p in patterns):
        raise ConfigError("a brand needs at least one pattern")
    for p in patterns:
        try:
            re.compile(p, re.I)
        except re.error as e:
            raise ConfigError(f"pattern {p!r} is not a valid regular expression: {e}") from None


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

def check_label(domain, type_, brand, brand_names):
    if not domain or "/" in domain or " " in domain:
        raise ConfigError(f"{domain!r} is not a domain (e.g. example.com)")
    if type_ not in label_types():
        raise ConfigError(f"unknown type {type_!r} (settings.yaml, domain_types, declares {', '.join(label_types())})")
    if brand and brand not in brand_names:
        raise ConfigError(f"brand {brand!r} is not a tracked brand")
    if brand and type_ not in brand_types():
        raise ConfigError(f"a brand only goes with {' or '.join(brand_types())}")


def save_label(con, editor, domain, type_, brand=None, note=None, source="app"):
    """Add or change a label. Logged and committed. Returns True if something changed."""
    domain, brand, note = domain.strip().lower(), (brand or None), (note or None)
    check_label(domain, type_, brand, brand_names(con))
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
    labelled in the table alone, which an import leaves. A bad file raises ValueError."""
    labels, rows = read_labels_file(path, brand_names(con)), _read_label_rows(path)
    here = {r["domain"]: {"type": r["type"], "brand": r["brand"], "note": r["note"]}
            for r in con.execute("SELECT domain, type, brand, note FROM domain_labels")}
    new, changed = [], []
    for d, (t, b) in labels.items():
        after = {"type": t, "brand": b, "note": (rows[d].get("note") or "").strip() or None}
        if here.get(d) != after:
            (changed if d in here else new).append(
                {"domain": d, **after, "source": (rows[d].get("source") or "").strip() or None, "before": here.get(d)})
    return new, changed, sorted(here.keys() - labels.keys())


def delete_label(con, editor, domain):
    row = con.execute("SELECT type, brand, note FROM domain_labels WHERE domain = ?", (domain,)).fetchone()
    if not row:
        raise ConfigError(f"no label for {domain!r}")
    con.execute("DELETE FROM domain_labels WHERE domain = ?", (domain,))
    log(con, editor, "domain_labels", domain, dict(zip(("type", "brand", "note"), row)), None)
    con.commit()


# ---- Prompts --------------------------------------------------------------------------------------------------------

PROMPT_FIELDS = ("group_code", "group_name", "intent", "weight", "active", "external_id")


def _prompt(con, prompt_id):
    row = con.execute(f"SELECT id, number, text, {', '.join(PROMPT_FIELDS)} FROM prompts WHERE id = ?",
                      (prompt_id,)).fetchone()
    if not row:
        raise ConfigError(f"no prompt {prompt_id}")
    return {k: row[k] for k in row.keys()}


def add_prompt(con, editor, text, group_code, group_name, intent=None, weight=1.0, analyses=()):
    """A new prompt (collected from the next run), with the analyses switched on from today. The text is never
    edited afterwards: a reworded prompt is a new row. Returns its id."""
    text = (text or "").strip()
    if not text:
        raise ConfigError("the prompt text is empty")
    if con.execute("SELECT 1 FROM prompts WHERE text = ?", (text,)).fetchone():
        raise ConfigError("this prompt exists already (reactivate it instead)")
    if not (weight or 0) > 0:
        raise ConfigError("the weight must be above 0")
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
    if "weight" in fields and not (fields["weight"] or 0) > 0:
        raise ConfigError("the weight must be above 0")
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
    """The tick service's last heartbeat (tick.py): {at, commit, service, database, keys, enabled}, or None."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = 'tick_heartbeat'").fetchone()
    return json.loads(row[0]) if row and row[0] else None


# ---- Settings and annotations ---------------------------------------------------------------------------------------

def set_setting(con, editor, key, value):
    """Save a setting (logged). report.<analysis> and explain.<analysis> are checked first (SETTING_CHECKS)."""
    kind = key.split(".", 1)[0]
    if "." in key and kind in SETTING_CHECKS and (problems := SETTING_CHECKS[kind](value)):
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
    except OSError:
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
