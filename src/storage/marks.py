"""Marks: which answer or page text needs which LLM analysis, and in which version. mark() is the only place that
evaluates an analysis's trigger and stopper. It runs after the light analysis of a record, in the same transaction; the
queue (tasks/analyse.py), the figures and Data quality read what it wrote, through the views `current_outputs` and
`mark_states`. docs/llm_analysis.md, "What runs on what".

What a request about the past (storage/redo_requests.py) brings is marked under it and waits (marks.waits) until someone
says yes. A new collection that asks for the same record doesn't wait.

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

COLUMN = {"answer": "answer_id", "page": "text_id"}            # item type: its column in marks
TASKS = {"answer": "analyse_answer", "page": "analyse_page"}   # ... the queue task that analyses it
TASK = "CASE WHEN m.answer_id IS NULL THEN 'analyse_page' ELSE 'analyse_answer' END"   # ... that of a mark m, in SQL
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
    """Which of these answers (that count, with a text) or page texts (long enough, not replaced by a newer reading) a
    version's trigger selects."""
    if item_type not in cfg["applies_to"]:
        return set()
    where, params = triggers.where(_with_todays_names(con, cfg["trigger"]),
                                   _with_todays_names(con, cfg.get("stopper")), item_type)
    ids = list(ids)
    if item_type == "answer":
        sql = ("SELECT a.answer_id FROM current_answers a WHERE a.has_answer = 1 AND COALESCE(a.answer_md, '') <> '' "
               f"AND a.answer_id IN ({_in(ids)}) AND ({where})")
        return {r[0] for r in con.execute(sql, [*ids, *params])}
    sql = ("SELECT v.id FROM page_texts v WHERE v.word_count >= ? AND v.replaced_by IS NULL "
           f"AND v.id IN ({_in(ids)}) AND ({where})")
    return {r[0] for r in con.execute(sql, [config.SCRAPER["min_words"], *ids, *params])}


# ---- Marking ---------------------------------------------------------------------------------------------------------

def _asked_answers(con, ids):
    """{(analysis, answer id): its collection} of the analyses switched on for these answers' prompts."""
    return {(r["analysis"], r["answer_id"]): r["collection_id"] for r in con.execute(
        "SELECT a.answer_id, a.collection_id, pa.analysis FROM current_answers a "
        f"JOIN prompt_analyses pa ON pa.prompt_id = a.prompt_id WHERE a.answer_id IN ({_in(ids)})", ids)}


def _asked_texts(con, sources):
    """{(analysis, text id): the latest collection} of the analyses switched on for the prompts of these citations."""
    return {(r["analysis"], r["text_id"]): r["collection_id"] for r in con.execute(
        "SELECT l.text_id, pa.analysis, MAX(a.collection_id) AS collection_id FROM source_light l "
        "JOIN sources s ON s.id = l.source_id JOIN current_answers a ON a.answer_id = s.answer_id "
        "JOIN prompt_analyses pa ON pa.prompt_id = a.prompt_id "
        f"WHERE s.role = 'cited' AND s.id IN ({_in(sources)}) GROUP BY l.text_id, pa.analysis", sources)}


def mark(con, item_type, ids, new=(), request=None):
    """Work out which LLM analyses these records need, after their light analysis (analysis/light.py) or after a
    confirmed false match, and whether the outputs they have are still in step with it.

    new: what makes them new records: of answers, the ids read for the first time; of page texts, the ids of the
    citations (sources) that have just taken one of them. A new record is marked, in the current version, by every
    analysis switched on for its prompt whose trigger selects it; a text cited again no longer waits for a request, and
    by a later collection than any that asked for it, it wants the current version too. Any other record keeps its marks
    and the versions wanted and set by hand: only whether it is needed is worked out again, by the trigger of the
    version it wants.

    request: these are past records, made again for this request (redo_requests.id). They get the marks that they lack
    (`new` as above), and what has to be analysed because of it waits for a yes. An answer read again takes over what
    the reply's earlier one had (_take_over()).

    The caller holds the records (storage/false_matches.lock()) and commits."""
    ids, new = sorted(set(ids)), sorted(set(new))
    for i in range(0, len(ids), BATCH):
        some = ids[i:i + BATCH]
        _mark(con, item_type, some,
              _asked_answers(con, sorted(set(some) & set(new))) if item_type == "answer" else {}, request)
    if item_type == "page":
        for i in range(0, len(new), BATCH):
            asked = _asked_texts(con, new[i:i + BATCH])
            _mark(con, item_type, sorted({text for _, text in asked}), asked, request)


def _mark(con, item_type, ids, asked, request):
    """mark() for a batch. asked: {(analysis, id): the collection of the new record that asks for it}."""
    column = COLUMN[item_type]
    if item_type == "answer":
        _take_over(con, ids, request)
        ids = sorted({*ids, *(r[0] for r in con.execute(   # the reply's earlier answers, which no longer count
            "SELECT e.id FROM answers n JOIN answers e ON e.reply_id = n.reply_id JOIN marks m ON m.answer_id = e.id "
            f"WHERE n.id IN ({_in(ids)})", ids))})
    marks = {(m["analysis"], m["item"]): m for m in con.execute(
        f"SELECT id, analysis, {column} AS item, needed, wanted_version, collection_id, waits FROM marks "
        f"WHERE {column} IN ({_in(ids)})", ids)}
    if not (marks or asked):
        return
    current = {r["name"]: r["version"] for r in con.execute("SELECT name, version FROM current_analyses")}
    asked = {k: c for k, c in asked.items() if k[0] in current and (
        k not in marks or request is None and (c > marks[k]["collection_id"] or marks[k]["waits"]))}
    later = {k for k in asked if k not in marks or asked[k] > marks[k]["collection_id"]}
    wanted = {k: m["wanted_version"] for k, m in marks.items()} | {k: current[k[0]] for k in later}
    definitions = _versions(con, {(analysis, version) for (analysis, _), version in wanted.items()})
    needed = set()
    for key in definitions:
        items = [item for (analysis, item), version in wanted.items() if (analysis, version) == key]
        needed |= {(key[0], item) for item in _selected(con, item_type, definitions[key]["config"], items)}
    con.executemany(f"INSERT INTO marks (analysis, {column}, needed, wanted_version, collection_id, request_id, waits) "
                    "VALUES (?,?,1,?,?,?,?)", [(*k, wanted[k], asked[k], request, int(request is not None))
                                               for k in sorted(needed - marks.keys())])
    con.executemany("UPDATE marks SET wanted_version = ?, collection_id = ?, request_id = NULL, waits = 0 WHERE id = ?",
                    [(wanted[k], max(asked[k], marks[k]["collection_id"]), marks[k]["id"])
                     for k in sorted(asked.keys() & marks.keys())])
    con.executemany("UPDATE marks SET needed = ? WHERE id = ?",
                    [(int(k in needed), m["id"]) for k, m in marks.items() if m["needed"] != (k in needed)])
    if request is not None:
        _wait(con, item_type, [m["id"] for k, m in marks.items() if k in needed and not m["needed"]], request)
    _step(con, item_type, [m["id"] for m in marks.values()])


def _wait(con, item_type, mark_ids, request):
    """These marks, needed from now on, wait for the request where that means an analysis nobody asked for: where the
    version wanted has no output and no job under way or failed."""
    con.execute(
        f"UPDATE marks SET request_id = ?, waits = 1 WHERE id IN ({_in(mark_ids)}) "
        "AND NOT EXISTS (SELECT 1 FROM outputs o WHERE o.mark_id = marks.id AND o.version = marks.wanted_version) "
        "AND NOT EXISTS (SELECT 1 FROM jobs j WHERE j.task = ? AND j.item_key = CAST(marks.id AS TEXT) "
        "AND j.version = marks.wanted_version AND j.status IN ('queued', 'running', 'waiting', 'failed'))",
        [request, *mark_ids, TASKS[item_type]])


# ---- A record read again ---------------------------------------------------------------------------------------------

def _take_over(con, ids, request):
    """An answer read again isn't a new record: it takes over the marks of the reply's earlier one, with the version
    wanted and the one set by hand. Where an earlier answer had the same text, its mark itself moves over, with every
    output and any job under way, so nothing is counted or paid twice; else the text has to be analysed again, under the
    request."""
    rows = con.execute(
        "SELECT n.id AS item, m.id, m.analysis, m.wanted_version, m.pinned_version, m.collection_id, "
        "CASE WHEN COALESCE(n.answer_md, '') = COALESCE(e.answer_md, '') THEN 1 ELSE 0 END AS same "
        "FROM answers n JOIN replies r ON r.answer_id = n.id JOIN answers e ON e.reply_id = n.reply_id AND e.id < n.id "
        f"JOIN marks m ON m.answer_id = e.id WHERE n.id IN ({_in(ids)}) AND NOT EXISTS "
        "(SELECT 1 FROM marks h WHERE h.answer_id = n.id AND h.analysis = m.analysis) ORDER BY e.id DESC", ids).fetchall()
    earlier = defaultdict(list)
    for r in rows:
        earlier[(r["analysis"], r["item"])].append(r)
    for (analysis, item), had in earlier.items():
        last, same = had[0], next((r for r in had if r["same"]), None)
        if same:
            con.execute("UPDATE marks SET answer_id = ?, wanted_version = ?, pinned_version = ? WHERE id = ?",
                        (item, last["wanted_version"], last["pinned_version"], same["id"]))
        elif request is not None:
            _carry(con, "answer", analysis, item, last)


def _carry(con, item_type, analysis, item, had):
    """A mark for a record whose text another reading changed, with what its earlier one (had) wants. _mark() then says
    whether it is needed."""
    con.execute(f"INSERT INTO marks (analysis, {COLUMN[item_type]}, needed, wanted_version, pinned_version, collection_id) "
                "VALUES (?,?,0,?,?,?)", (analysis, item, had["wanted_version"], had["pinned_version"],
                                         had["collection_id"]))


def follow_text(con, old, new):
    """The marks of a page text that newer rules read as another one: the new text wants what the old one wanted, and
    keeps the version set by hand. Then the light analysis of the new one says what is needed. The caller commits."""
    has = {r["analysis"]: r for r in con.execute("SELECT id, analysis, pinned_version FROM marks WHERE text_id = ?",
                                                 (new,))}
    for m in con.execute("SELECT analysis, wanted_version, pinned_version, collection_id FROM marks WHERE text_id = ?",
                         (old,)).fetchall():
        if m["analysis"] not in has:
            _carry(con, "page", m["analysis"], new, m)
        elif m["pinned_version"] and not has[m["analysis"]]["pinned_version"]:
            con.execute("UPDATE marks SET pinned_version = ? WHERE id = ?",
                        (m["pinned_version"], has[m["analysis"]]["id"]))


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


# ---- For a request ---------------------------------------------------------------------------------------------------

def selected(con, analysis, version, items):
    """Which of these records, (item type, id), the trigger of a version selects."""
    cfg, out = _versions(con, {(analysis, version)})[(analysis, version)]["config"], set()
    for item_type in COLUMN:
        ids = sorted(i for t, i in items if t == item_type)
        for i in range(0, len(ids), BATCH):
            out |= {(item_type, x) for x in _selected(con, item_type, cfg, ids[i:i + BATCH])}
    return out


def want(con, request, analysis, version, due):
    """An approved `llm` request: these records (redo_requests.llm_due()) want the version from now on. Those with a
    reason are the request's, and wait for nothing; a job that failed or whose output is out of step is queued again. The
    caller holds the records and commits."""
    still = selected(con, analysis, version, [(d["item_type"], d["item"]) for d in due])   # as they are now, held
    due = [d for d in due if (d["item_type"], d["item"]) in still]
    for item_type, column in COLUMN.items():
        con.executemany(f"INSERT INTO marks (analysis, {column}, needed, wanted_version, collection_id, request_id) "
                        "VALUES (?,?,1,?,?,?)", [(analysis, d["item"], version, d["collection_id"], request)
                                                 for d in due if d["item_type"] == item_type and not d["mark_id"]])
    con.executemany("UPDATE marks SET needed = 1, wanted_version = ? WHERE id = ?",
                    [(version, d["mark_id"]) for d in due if d["mark_id"]])
    con.executemany("UPDATE marks SET request_id = ?, waits = 0 WHERE id = ?",
                    [(request, d["mark_id"]) for d in due if d["mark_id"] and d["reason"]])
    requeue(con, [d["job_id"] for d in due if d["job_id"] and d["reason"]])


def requeue(con, job_ids, statuses=("failed", "done", "skipped")):
    """Queue the jobs in one of these statuses again, their attempts and their age (tasks/llm.py, give_up()) starting
    over; one keeps its last error, so the reason a reply was rejected for reaches the next attempt. The caller commits.
    Returns the ids queued (a job in any other status is left alone)."""
    at = config_tables.now()
    return [int(i) for i in job_ids if con.execute(
        "UPDATE jobs SET status = 'queued', attempts = 0, run_after = NULL, locked_until = NULL, created_at = ?, "
        f"updated_at = ? WHERE id = ? AND status IN ({_in(statuses)})",
        (at[:19].replace("T", " "), at, int(i), *statuses)).rowcount]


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
