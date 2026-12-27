"""Marks: which answer or page text needs which LLM analysis, and in which version. mark() is the only place that
evaluates an analysis's trigger and stopper. It runs after the light analysis of a record, in the same transaction; the
queue (tasks/analyse.py), the figures and the captions read what it wrote, through the views `current_outputs` and
`mark_states`. docs/llm_analysis.md, "What runs on what".

An output keeps the hash of what its request was filled from (input_hash()): once that differs from what the record
gives now, the output is out of step. It covers only the variables its own version names, so an analysis that doesn't
send the brands found is never out of step for a changed brand."""
import hashlib
import json
from collections import defaultdict

import config
from llm import templates, triggers
from storage import config_tables
from storage.config_tables import ConfigError

COLUMN = {"answer": "answer_id", "page": "text_id"}   # item type: its column in marks
PAGE_MAX_CHARS = 40_000
BATCH = 200


def _in(ids):
    return ",".join("?" * len(ids)) or "NULL"


# ---- What a request is filled from ----------------------------------------------------------------------------------

def cut(text, limit=PAGE_MAX_CHARS):
    """Text cut at `limit` characters, on a paragraph when there is one in the last quarter, marked "[cut]"."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    at = head.rfind("\n\n")
    return (head[:at] if at > limit * 3 // 4 else head).rstrip() + "\n\n[cut]"


def contexts(con, item_type, ids):
    """{item id: its template variables (templates.VARIABLES)} of these answers, one that no longer counts too, or page
    texts."""
    ids, out = list(ids), {}
    if item_type == "answer":
        for r in con.execute("SELECT a.id, a.answer_md, r.engine, c.provider, substr(c.due_at, 1, 10) AS collected_on, "
                             "p.text FROM answers a JOIN replies r ON r.id = a.reply_id "
                             "JOIN collections c ON c.id = r.collection_id JOIN prompts p ON p.id = r.prompt_id "
                             f"WHERE a.id IN ({_in(ids)})", ids):
            out[r["id"]] = {"content": r["answer_md"] or "", "question": r["text"], "engine": r["engine"],
                            "provider": r["provider"], "run_date": r["collected_on"]}
    else:
        for r in con.execute("SELECT v.id, v.text_md, v.title, v.published, p.url, p.domain, l.site_type "
                             "FROM page_texts v JOIN pages p ON p.id = v.page_id JOIN text_light l ON l.text_id = v.id "
                             f"WHERE v.id IN ({_in(ids)})", ids):
            out[r["id"]] = {"content": cut(r["text_md"] or ""), "url": r["url"], "title": r["title"] or "",
                            "published": r["published"] or "no date", "domain": r["domain"],
                            "domain_type": r["site_type"]}
    table, column = {"answer": "mentions", "page": "page_mentions"}[item_type], COLUMN[item_type]
    named = defaultdict(list)
    for r in con.execute(f"SELECT m.{column} AS item, b.name FROM {table} m JOIN brands b ON b.id = m.brand_id "
                         f"WHERE m.{column} IN ({_in(ids)}) ORDER BY m.{column}, m.first_pos", ids):
        named[r["item"]].append(r["name"])
    return {i: {**ctx, "brands_found": ", ".join(named[i]) or "none", "brands_found_list": named[i]}
            for i, ctx in out.items()}


def input_hash(d, item_type, ctx):
    """The hash of the variables that this version ({config, prompt, schema}) names for the item type, as the record
    gives them now."""
    names = {*templates.placeholders(d["prompt"]), *templates.placeholders(d["config"]["message"].get(item_type)),
             *(name for _, name, _ in templates.schema_placeholders(d["schema"]))}
    values = json.dumps({n: ctx.get(n) for n in sorted(names)}, ensure_ascii=False)
    return hashlib.sha256(values.encode()).hexdigest()[:16]


# ---- The analyses' versions ------------------------------------------------------------------------------------------

def _versions(con, keys):
    """{(analysis, version): {config, prompt, schema}} of these versions."""
    keys, out = set(keys), {}
    for name in sorted({name for name, _ in keys}):
        versions = [v for n, v in keys if n == name]
        for r in con.execute("SELECT version, config, prompt, schema FROM analyses WHERE name = ? "
                             f"AND version IN ({_in(versions)})", [name, *versions]):
            out[(name, r["version"])] = {"config": json.loads(r["config"]), "prompt": r["prompt"],
                                         "schema": json.loads(r["schema"])}
    return out


def _with_todays_names(con, conditions):
    """A trigger or stopper whose brands renamed since have their names of today: a version stored before a rename names
    them by the old one."""
    if not isinstance(conditions, dict) or "brands" not in conditions:
        return conditions
    names, renamed = config_tables.brand_kinds(con), config_tables.renamed_brands(con)
    return {**conditions, "brands": [b if b in names else renamed.get(b, b) for b in conditions["brands"]]}


def _selected(con, item_type, cfg, ids):
    """Which of these answers (that count, with a text) or page texts (long enough) a version's trigger selects."""
    if item_type not in cfg["applies_to"]:
        return set()
    where, params = triggers.where(_with_todays_names(con, cfg["trigger"]),
                                   _with_todays_names(con, cfg.get("stopper")), item_type)
    ids = list(ids)
    if item_type == "answer":
        sql = ("SELECT a.answer_id FROM current_answers a WHERE a.has_answer = 1 AND COALESCE(a.answer_md, '') <> '' "
               f"AND a.answer_id IN ({_in(ids)}) AND ({where})")
        return {r[0] for r in con.execute(sql, [*ids, *params])}
    sql = f"SELECT v.id FROM page_texts v WHERE v.word_count >= ? AND v.id IN ({_in(ids)}) AND ({where})"
    return {r[0] for r in con.execute(sql, [config.SCRAPER["min_words"], *ids, *params])}


# ---- Marking ---------------------------------------------------------------------------------------------------------

CITED = ("SELECT l.text_id, pa.analysis, MAX(a.collection_id) AS collection_id FROM source_light l "
         "JOIN sources s ON s.id = l.source_id JOIN current_answers a ON a.answer_id = s.answer_id "
         "JOIN prompt_analyses pa ON pa.prompt_id = a.prompt_id WHERE s.role = 'cited' AND ")


def _asked_answers(con, ids):
    """{(analysis, answer id)} of the analyses switched on for these answers' prompts."""
    return {(r["analysis"], r["answer_id"]) for r in con.execute(
        "SELECT a.answer_id, pa.analysis FROM current_answers a JOIN prompt_analyses pa ON pa.prompt_id = a.prompt_id "
        f"WHERE a.answer_id IN ({_in(ids)})", ids)}


def _asked_texts(con, sources):
    """({(analysis, text id)} of the analyses switched on for the prompts of these citations, and of them those whose
    collection is newer than any that cited the text so before: a collection cites a text many times, and an earlier one
    may still be under way)."""
    now = {(r["analysis"], r["text_id"]): r["collection_id"] for r in con.execute(
        f"{CITED} s.id IN ({_in(sources)}) GROUP BY l.text_id, pa.analysis", sources)}
    texts = sorted({text for _, text in now})
    before = {(r["analysis"], r["text_id"]): r["collection_id"] for r in con.execute(
        f"{CITED} l.text_id IN ({_in(texts)}) AND s.id NOT IN ({_in(sources) if sources else '0'}) "
        "GROUP BY l.text_id, pa.analysis", [*texts, *sources])}
    return set(now), {k for k, collection in now.items() if collection > before.get(k, 0)}


def mark(con, item_type, ids, new=()):
    """Work out which LLM analyses these records need, after their light analysis (analysis/light.py) or after a
    confirmed false match, and whether the outputs they have are still in step with it.

    new: what makes them new records: of answers, the ids read for the first time; of page texts, the ids of the
    citations (sources) that have just taken one of them. A new record is marked, in the current version, by every
    analysis switched on for its prompt whose trigger selects it; a text cited again, in a newer collection, wants the
    current version too and no longer waits for a request. Any other record keeps its marks and the versions wanted and
    set by hand: only whether it is needed is worked out again, by the trigger of the version it wants.

    The caller holds the records (storage/false_matches.lock()) and commits."""
    ids, new = sorted(set(ids)), sorted(set(new))
    for i in range(0, len(ids), BATCH):
        if item_type == "answer":
            some = ids[i:i + BATCH]
            _mark(con, item_type, some, *(2 * [_asked_answers(con, sorted(set(some) & set(new)))]))
        else:
            _mark(con, item_type, ids[i:i + BATCH], set(), set())
    if item_type == "page":
        for i in range(0, len(new), BATCH):
            asked, newer = _asked_texts(con, new[i:i + BATCH])
            _mark(con, item_type, sorted({text for _, text in asked}), asked, newer)


def _mark(con, item_type, ids, asked, newer):
    """mark() for a batch. asked: {(analysis, id)} that a new record asks for; newer: those of them that want the current
    version whatever they wanted before."""
    column = COLUMN[item_type]
    if item_type == "answer":   # the reply's earlier answers, which no longer count
        ids = sorted({*ids, *(r[0] for r in con.execute(
            "SELECT e.id FROM answers n JOIN answers e ON e.reply_id = n.reply_id JOIN marks m ON m.answer_id = e.id "
            f"WHERE n.id IN ({_in(ids)})", ids))})
    marks = {(m["analysis"], m["item"]): m for m in con.execute(
        f"SELECT id, analysis, {column} AS item, needed, wanted_version FROM marks WHERE {column} IN ({_in(ids)})", ids)}
    if not (marks or asked):
        return
    current = {r["name"]: r["version"] for r in con.execute("SELECT name, version FROM current_analyses")}
    wanted = {k: m["wanted_version"] for k, m in marks.items()}
    wanted |= {k: current[k[0]] for k in asked if k[0] in current and (k in newer or k not in marks)}
    definitions = _versions(con, {(analysis, version) for (analysis, _), version in wanted.items()})
    needed = set()
    for key in definitions:
        items = [item for (analysis, item), version in wanted.items() if (analysis, version) == key]
        needed |= {(key[0], item) for item in _selected(con, item_type, definitions[key]["config"], items)}
    con.executemany(f"INSERT INTO marks (analysis, {column}, needed, wanted_version) VALUES (?,?,1,?)",
                    [(*k, wanted[k]) for k in sorted(needed - marks.keys())])
    con.executemany("UPDATE marks SET wanted_version = ?, request_id = NULL WHERE id = ?",
                    [(wanted[k], marks[k]["id"]) for k in sorted(newer & marks.keys() & wanted.keys())])
    con.executemany("UPDATE marks SET needed = ? WHERE id = ?",
                    [(int(k in needed), m["id"]) for k, m in marks.items() if m["needed"] != (k in needed)])
    _step(con, item_type, [m["id"] for m in marks.values()])


def _step(con, item_type, mark_ids):
    """Whether the outputs of these marks are in step with what their records give now."""
    column = COLUMN[item_type]
    rows = con.execute(f"SELECT o.id, o.version, o.input_hash, o.out_of_step, m.analysis, m.{column} AS item "
                       f"FROM outputs o JOIN marks m ON m.id = o.mark_id WHERE m.id IN ({_in(mark_ids)})",
                       mark_ids).fetchall()
    if not rows:
        return
    ctx = contexts(con, item_type, sorted({r["item"] for r in rows}))
    definitions = _versions(con, {(r["analysis"], r["version"]) for r in rows})
    changed = [(int(not r["out_of_step"]), r["id"]) for r in rows
               if (input_hash(definitions[(r["analysis"], r["version"])], item_type, ctx[r["item"]])
                   != r["input_hash"]) != bool(r["out_of_step"])]
    con.executemany("UPDATE outputs SET out_of_step = ? WHERE id = ?", changed)


# ---- Set by hand -----------------------------------------------------------------------------------------------------

def pin(con, editor, analysis, item_type, item_id, version):
    """Make this version's output the one that counts for the answer or page text, also after a newer version and a new
    light analysis; version None: the version made current last counts again. Logged and committed. Returns True if
    something changed. Raises ConfigError."""
    row = con.execute(f"SELECT id, pinned_version FROM marks WHERE analysis = ? AND {COLUMN[item_type]} = ?",
                      (analysis, int(item_id))).fetchone()
    if not row:
        raise ConfigError(f"{analysis} has no mark for {item_type} {item_id}")
    if version is not None and not con.execute("SELECT 1 FROM outputs WHERE mark_id = ? AND version = ?",
                                               (row["id"], version)).fetchone():
        had = [r[0] for r in con.execute("SELECT version FROM outputs WHERE mark_id = ? ORDER BY version", (row["id"],))]
        raise ConfigError(f"{analysis} has no output of version {version} for {item_type} {item_id} (it has: "
                          f"{', '.join(had) or 'none'})")
    if row["pinned_version"] == version:
        con.commit()
        return False
    con.execute("UPDATE marks SET pinned_version = ? WHERE id = ?", (version, row["id"]))
    config_tables.log(con, editor, "marks", f"{analysis}:{item_type}:{item_id}",
                      {"pinned_version": row["pinned_version"]}, {"pinned_version": version})
    con.commit()
    return True
