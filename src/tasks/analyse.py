"""Queue tasks `analyse_answer` and `analyse_page`: the LLM analyses (analyses/<name>/, src/llm/) on answers and
cited pages, one job per analysis × item. docs/llm_analysis.md has the whole picture.

- Definitions: sync_definitions() loads analyses/ into the `analyses` table (a folder whose content is not yet a
  version becomes the current one); the sweep and the jobs read the table, so a version saved by the app is used too.
- Sweep: for each current analysis whose `applies_to` has the item type, the items its trigger selects (and its
  stopper doesn't), of prompts that have it switched on (prompt_analyses), from the day it was switched on, with no
  job yet. Answers wait until their run has nothing queued or pending (one batch per collection). backfill() queues,
  on purpose, earlier items with no result of the current version. Job keys: `<analysis>:<response id>:<answer hash>`
  (ANSWER_HASH, of answer_md: an answer is analysed again when its text changes, not when only its sources do),
  `<analysis>:<page id>:<version id>` (a page is analysed again when its text changes). The job's version is the
  analysis's.
- Request: the analysis's prompt and message templates filled from the item's context (contexts()).
- Check: the quotes (`quote_fields`) are the content's own words.
- Store: analysis_results (status `false_match` when every trigger brand found is a false match confirmed by hand) and
  analysis_fields (the reply flattened). A re-analysis replaces the item's row.
"""
import json
from collections import defaultdict
from datetime import datetime, timezone

import config
import jobqueue
from llm import checks, definitions, flatten, templates, triggers
from scraping import sites
from storage import config_tables, db, retries
from storage.retries import ANSWER_HASH, ITEM_TASKS
from tasks import llm

PAGE_MAX_CHARS = 40_000
BACKFILL_KINDS = ("new", "failed", "older")
KEYS_STATE = "answer_job_keys"   # scheduler_state row: answer job keys moved from extracted_hash to ANSWER_HASH


def answer_hash(answer_md):
    """ANSWER_HASH in Python."""
    return db.md5(answer_md or "")[:16]


# ---- Definitions -------------------------------------------------------------------------------------------------

def sync_definitions(con, root=definitions.ROOT):
    """Load every folder of analyses/ into `analyses`: a new content becomes a new, current version; a content that
    is already a version (even an older one, or one the app replaced) changes nothing. Creates each folder's
    views.sql. Returns {name: "new" | "unchanged" | "older" (a known version that isn't the current one)}. Raises
    DefinitionError on a bad folder, the database's error on a bad views.sql; nothing is loaded then."""
    out = {}
    with db.savepoint(con):
        for name, d in definitions.load_all(root, config_tables.brand_names(con)).items():
            known = con.execute("SELECT is_current FROM analyses WHERE name = ? AND version = ?",
                                (name, d["version"])).fetchone()
            if known:
                out[name] = "unchanged" if known[0] else "older"
            else:
                con.execute("UPDATE analyses SET is_current = 0 WHERE name = ?", (name,))
                con.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) "
                            "VALUES (?,?,1,?,?,?)",
                            (name, d["version"], json.dumps(d["config"], ensure_ascii=False), d["prompt"],
                             json.dumps(d["schema"], ensure_ascii=False)))
                out[name] = "new"
            if d["views"]:
                db.script(con, d["views"])
    con.commit()
    return out


_cache = {}   # (name, version) -> definition: validated once per process


def definition(con, name, version=None):
    """The definition of an analysis version (default: the current one), from the table. None if there is none."""
    sql, params = ("SELECT * FROM analyses WHERE name = ? AND version = ?", (name, version)) if version else \
                  ("SELECT * FROM analyses WHERE name = ? AND is_current = 1", (name,))
    row = con.execute(sql, params).fetchone()
    if not row:
        return None
    key = (row["name"], row["version"])
    if key not in _cache:
        d = definitions.from_parts(row["name"], json.loads(row["config"]), row["prompt"], json.loads(row["schema"]),
                                   brand_names=config_tables.brand_names(con))
        _cache[key] = dict(d, version=row["version"])
    return _cache[key]


def current(con, item_type=None):
    """{name: definition} of the current analyses (that apply to item_type)."""
    out = {}
    for (name,) in con.execute("SELECT name FROM analyses WHERE is_current = 1 ORDER BY name").fetchall():
        d = definition(con, name)
        if item_type is None or item_type in d["config"]["applies_to"]:
            out[name] = d
    return out


# ---- Items -------------------------------------------------------------------------------------------------------

def parse_key(key, item_type):
    """(analysis, item id) from a job key: the response id of `<analysis>:<response id>:<answer hash>`, the
    version id of `<analysis>:<page id>:<version id>`."""
    name, item, rest = key.split(":", 2)
    return name, int(item if item_type == "answer" else rest)


def _answer_sql(d, scope, scope_params, todo):
    """The answers (id, k: job key) of `scope` the analysis's trigger selects and whose key passes todo(key) -> an
    SQL condition, its parameters appended by the caller."""
    name = d["name"]
    key = f"'{name}:' || r.id || ':' || {ANSWER_HASH}"
    where, params = triggers.where(d["config"]["trigger"], d["config"].get("stopper"), "answer")
    sql = (f"SELECT r.id, {key} AS k FROM responses r JOIN runs u ON u.id = r.run_id "
           "WHERE r.status = 'done' AND r.extracted_hash IS NOT NULL "
           "AND NOT EXISTS (SELECT 1 FROM responses x WHERE x.run_id = r.run_id AND x.status IN ('queued', 'pending')) "
           f"AND {scope} AND ({where}) AND {todo(key)} ORDER BY r.id")
    return sql, [*scope_params, *params]


def _page_sql(d, answer_scope, scope_params, todo):
    """_answer_sql() for the current page versions cited by answers of `answer_scope` (id: the version's)."""
    name = d["name"]
    key = f"'{name}:' || p.id || ':' || v.id"
    where, params = triggers.where(d["config"]["trigger"], d["config"].get("stopper"), "page")
    # A video or thread is kept under its clean address, which answers may cite only through its aliases.
    routes = [m.route for m in sites.METHODS.values()]
    cited = ("EXISTS (SELECT 1 FROM {} JOIN responses r ON r.id = s.response_id JOIN runs u ON u.id = r.run_id "
             f"WHERE {{}} = p.id AND s.role = 'cited' AND {answer_scope})")
    sql = (f"SELECT v.id, {key} AS k FROM pages p JOIN page_versions v ON v.id = p.current_version_id "
           "WHERE p.alias_of IS NULL AND v.word_count >= ? "
           f"AND ({cited.format('sources s', 's.page_id')} OR (v.route IN ({','.join('?' * len(routes))}) AND "
           f"{cited.format('pages a JOIN sources s ON s.page_id = a.id', 'a.alias_of')})) "
           f"AND ({where}) AND {todo(key)} ORDER BY v.id")
    return sql, [config.SCRAPER["min_words"], *scope_params, *routes, *scope_params, *params]


# Switched on for the answer's prompt, from that day.
SWITCHED_ON = ("EXISTS (SELECT 1 FROM prompt_analyses pa WHERE pa.prompt_id = r.prompt_id AND pa.analysis = ? "
               "AND u.run_date >= pa.since)")


def migrate_answer_keys(con):
    """Once per database: rewrite the answer jobs keyed on the answer's current extracted_hash (the old key) to
    ANSWER_HASH, so the change of key queues nothing again. Jobs of an older extraction keep their key (history).
    Returns the number of keys rewritten."""
    if con.execute("SELECT 1 FROM scheduler_state WHERE task = ?", (KEYS_STATE,)).fetchone():
        return 0
    task = ITEM_TASKS["answer"]
    n = 0
    for j in con.execute("SELECT id, item_key, version FROM jobs WHERE task = ?", (task,)).fetchall():
        name, rid, h = j["item_key"].split(":", 2)
        r = con.execute("SELECT extracted_hash, answer_md FROM responses WHERE id = ?", (int(rid),)).fetchone()
        if not r or h != r["extracted_hash"]:
            continue
        new = f"{name}:{rid}:{answer_hash(r['answer_md'])}"
        if con.execute("SELECT 1 FROM jobs WHERE task = ? AND item_key = ? AND version = ?",
                       (task, new, j["version"])).fetchone():
            continue
        con.execute("UPDATE jobs SET item_key = ? WHERE id = ?", (new, j["id"]))
        n += 1
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES (?, ?, ?) ON CONFLICT (task) DO NOTHING",
                (KEYS_STATE, datetime.now(timezone.utc).isoformat(timespec="seconds"), "answer_md"))
    con.commit()
    if n:
        print(f"[analyse_answer] {n} answer job keys moved from the extraction hash to the answer-text hash.")
    return n


def items(con, item_type, d, reanalyse):
    """The (key, version) pairs the sweep queues for one analysis."""
    if item_type == "answer":
        migrate_answer_keys(con)
    build = _answer_sql if item_type == "answer" else _page_sql
    sql, params = build(d, SWITCHED_ON, [d["name"]], jobqueue.not_queued)
    rows = con.execute(sql, (*params, ITEM_TASKS[item_type], d["version"], reanalyse)).fetchall()
    return [(r["k"], d["version"]) for r in rows]


def backfill_items(con, item_type, d, date_from=None, date_to=None, prompt_ids=None):
    """The earlier items a backfill takes: those the analysis's trigger selects, from runs dated date_from..date_to
    (inclusive; None = open), of the given prompts (default: those that have the analysis switched on, whatever the
    date), with no job of the current version that is queued, running, waiting or done. Their job keys by kind:
    {"new": [...], "failed": [...] (the job failed), "older": [...] (only results of an older version)}."""
    if item_type == "answer":
        migrate_answer_keys(con)
    if prompt_ids is None:
        scope = "EXISTS (SELECT 1 FROM prompt_analyses pa WHERE pa.prompt_id = r.prompt_id AND pa.analysis = ?)"
        params = [d["name"]]
    else:
        scope = f"r.prompt_id IN ({','.join('?' * len(prompt_ids)) or 'NULL'})"
        params = list(prompt_ids)
    if date_from:
        scope += " AND u.run_date >= ?"
        params.append(date_from)
    if date_to:
        scope += " AND u.run_date <= ?"
        params.append(date_to)
    task, name, version = ITEM_TASKS[item_type], d["name"], d["version"]
    build = _answer_sql if item_type == "answer" else _page_sql
    sql, params = build(d, scope, params, jobqueue.not_current)
    rows = con.execute(sql, (*params, task, version)).fetchall()
    failed = defaultdict(set)   # job key -> the versions it failed under
    for j in con.execute("SELECT item_key, version FROM jobs WHERE task = ? AND status = 'failed'", (task,)):
        failed[j["item_key"]].add(j["version"])
    col = "response_id" if item_type == "answer" else "version_id"
    older = {r[0] for r in con.execute(f"SELECT {col} FROM analysis_results WHERE analysis = ? AND version != ?",
                                       (name, version))}
    out = {kind: [] for kind in BACKFILL_KINDS}
    for r in rows:
        if version in failed.get(r["k"], ()):
            kind = "failed"
        elif r["id"] in older:
            kind = "older"
        else:
            kind = "failed" if r["k"] in failed else "new"
        out[kind].append(r["k"])
    return out


def backfill(con, d, date_from=None, date_to=None, prompt_ids=None, dry_run=False):
    """Queue backfill_items() of each item type of the analysis under its current version: a new job, or the failed
    or skipped job of this version again. So a repeated backfill queues nothing twice, and an item done on this
    version is never analysed again. The caller commits. Returns {task: {kind: how many}}."""
    out = {}
    for item_type in d["config"]["applies_to"]:
        task = ITEM_TASKS[item_type]
        found = backfill_items(con, item_type, d, date_from, date_to, prompt_ids)
        out[task] = {kind: len(keys) for kind, keys in found.items()}
        if not dry_run:
            keys = [k for ks in found.values() for k in ks]
            jobqueue.enqueue(con, task, keys, d["version"])
            wanted = set(keys)
            retries.requeue(con, [j["id"] for j in con.execute(
                "SELECT id, item_key FROM jobs WHERE task = ? AND version = ? AND status IN ('failed', 'skipped')",
                (task, d["version"])).fetchall() if j["item_key"] in wanted])
    return out


def kinds(counts):
    """A backfill's counts in words: `12 (new 5, failed 4, older version 3)`."""
    return (f"{sum(counts.values())} (new {counts['new']}, failed {counts['failed']}, "
            f"older version {counts['older']})")


def brands_found(con, item_type, item_id):
    if item_type == "answer":
        sql = ("SELECT b.name FROM mentions m JOIN brands b ON b.id = m.brand_id WHERE m.response_id = ? "
               "ORDER BY m.first_pos")
    else:
        sql = ("SELECT b.name FROM page_mentions m JOIN brands b ON b.id = m.brand_id WHERE m.version_id = ? "
               "ORDER BY m.first_pos")
    return [r[0] for r in con.execute(sql, (item_id,))]


def cut(text, limit=PAGE_MAX_CHARS):
    """Text cut at `limit` characters, on a paragraph when there is one in the last quarter, marked "[cut]"."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    at = head.rfind("\n\n")
    return (head[:at] if at > limit * 3 // 4 else head).rstrip() + "\n\n[cut]"


def context(con, item_type, item_id):
    """The template variables of an item (templates.VARIABLES)."""
    found = brands_found(con, item_type, item_id)
    if item_type == "answer":
        r = con.execute("SELECT r.answer_md, r.engine, u.provider, u.run_date, p.text FROM responses r "
                        "JOIN runs u ON u.id = r.run_id JOIN prompts p ON p.id = r.prompt_id WHERE r.id = ?",
                        (item_id,)).fetchone()
        if not r:
            raise ValueError(f"answer {item_id} not found")
        ctx = {"content": r["answer_md"] or "", "question": r["text"], "engine": r["engine"],
               "provider": r["provider"], "run_date": r["run_date"]}
    else:
        r = con.execute("SELECT v.text_md, v.title, v.published, p.url, p.domain, d.type FROM page_versions v "
                        "JOIN pages p ON p.id = v.page_id LEFT JOIN domains d ON d.domain = p.domain WHERE v.id = ?",
                        (item_id,)).fetchone()
        if not r:
            raise ValueError(f"page version {item_id} not found")
        ctx = {"content": cut(r["text_md"] or ""), "url": r["url"], "title": r["title"] or "",
               "published": r["published"] or "no date", "domain": r["domain"],
               "domain_type": r["type"] or "unclassified"}
    return {**ctx, "brands_found": ", ".join(found) or "none", "brands_found_list": found}


def build_request(con, d, item_type, item_id):
    ctx = context(con, item_type, item_id)
    return {"name": d["name"], "analysis": d, "item_type": item_type, "item_id": item_id, "context": ctx,
            "system": templates.fill_text(d["prompt"], ctx),
            "user": templates.fill_text(d["config"]["message"][item_type], ctx),
            "schema": templates.fill_schema(d["schema"], ctx),
            "models": {"sync": definitions.models(d, item_type, sync=True),
                       **({} if definitions.mode(d) == "sync" else
                          {"batch": definitions.models(d, item_type, sync=False)})}}


def check(con, job, data, req):
    checks.check_quotes(data, req["analysis"]["config"].get("quote_fields") or [], req["context"]["content"])


def status(con, d, item_type, item_id, found):
    """`false_match` when the analysis's trigger brands found in the item are all confirmed false matches (by hand, on
    Data quality: config_tables.confirm_false_match()); else `ok`. The analysis's own false_match_field is only an
    alert: it changes nothing by itself."""
    return config_tables.result_status(config_tables.trigger_brands(d["config"]), found,
                                       config_tables.confirmed_false_matches(con, item_type, item_id))


def store(con, job, data, req, model):
    d, item_type, item_id = req["analysis"], req["item_type"], req["item_id"]
    col = "response_id" if item_type == "answer" else "version_id"
    con.execute(f"DELETE FROM analysis_results WHERE analysis = ? AND {col} = ?", (d["name"], item_id))
    result_id = con.execute(
        f"INSERT INTO analysis_results (analysis, version, item_type, {col}, job_id, model, status, output) "
        "VALUES (?,?,?,?,?,?,?,?) RETURNING id",
        (d["name"], d["version"], item_type, item_id, job["id"], model,
         status(con, d, item_type, item_id, req["context"]["brands_found_list"]),
         json.dumps(data, ensure_ascii=False))).fetchone()[0]
    con.executemany("INSERT INTO analysis_fields (result_id, record, position, field, n, value, number) "
                    "VALUES (?,?,?,?,?,?,?)", [(result_id, *row) for row in flatten.flatten(data)])
    return result_id


# ---- Registration ------------------------------------------------------------------------------------------------

def _register(item_type):
    name = ITEM_TASKS[item_type]

    def versions(con):
        return [d["version"] for d in current(con, item_type).values()]

    def modes(con):
        return {d["version"]: m for d in current(con, item_type).values() if (m := definitions.mode(d))}

    def sweep(con, _versions, reanalyse):
        return [k for d in current(con, item_type).values() for k in items(con, item_type, d, reanalyse)]

    def request(con, job):
        analysis, item_id = parse_key(job["item_key"], item_type)
        d = definition(con, analysis, job["version"])
        if d is None:
            raise ValueError(f"analysis {analysis} version {job['version']} is not in the analyses table")
        return build_request(con, d, item_type, item_id)

    def sync_models(con, version):
        row = con.execute("SELECT name FROM analyses WHERE version = ?", (version,)).fetchone()
        return definitions.models(definition(con, row["name"], version), item_type, sync=True)

    llm.register(name, versions=versions, modes=modes, sweep=sweep, request=request, check=check, store=store,
                 sync_models=sync_models)


for _t in ITEM_TASKS:
    _register(_t)


def run_backfills(con, dry_run=False):
    """Queue the backfills requested in the app or with --request (analysis_backfills), then mark each done, with
    how many items of each kind it queued. Returns {request id: {kind: how many}}."""
    out = {}
    for req in config_tables.pending_backfills(con):
        d = definition(con, req["analysis"])
        total = dict.fromkeys(BACKFILL_KINDS, 0)
        if d is not None:
            prompt_ids = json.loads(req["prompt_ids"]) if req["prompt_ids"] else None
            for counts in backfill(con, d, req["date_from"], None, prompt_ids, dry_run).values():
                total = {kind: total[kind] + counts[kind] for kind in BACKFILL_KINDS}
        if not dry_run:
            config_tables.finish_backfill(con, req["id"], req["editor"], total)
            con.commit()
        out[req["id"]] = total
    return out
