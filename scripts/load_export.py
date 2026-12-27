"""Load an export of the last release with the former tables (0.11) into the app's empty database, once per instance:
its configuration, its collections and raw replies, its pages with their texts, and its LLM results with what they cost,
all with their ids. The answers, their sources and the light analysis are made again by today's code. Calls nothing
outside the two databases.

    python scripts/load_export.py geo_export.zip

The database is the one the app uses: DATABASE_URL, or geo.db in the data folder. It must be empty, so load before
anything of the app starts on it. The instance's configuration folder must be the one the app will run with.

Everything is put together in a temporary SQLite file, then written to the database in one transaction, which is
committed only once what the database holds has been read back and compared with the export. So one that was interrupted,
or that found a difference, leaves the database empty. The pipeline is loaded paused, and nothing loaded is due: LLM
analyses that records lack wait for an OK, one request per analysis (Pipeline page, or src/redo.py).

An export this release made goes through `python src/export.py restore` instead.
"""
import argparse
import hashlib
import json
import sqlite3
import sys
import tempfile
import zipfile
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import config  # noqa: E402
from analysis import light  # noqa: E402
from collection import reading, replies  # noqa: E402
from extraction import Unreadable, store  # noqa: E402
from llm.flatten import flatten  # noqa: E402
from storage import config_tables, db, marks, redo_requests, schedule  # noqa: E402
from tasks import fetch_page  # noqa: E402

BATCH = 200
EDITOR = "load_export"                     # who asks for the analyses that are missing
LIGHT_VERSION = "before the run model"     # of the LLM results: the light analysis they were made from
UNFINISHED = "unfinished in the export"
# What only the exports this loads have: these tables, and this column of `sources`.
SHAPE = {"runs", "responses", "source_redirects", "page_versions", "analysis_results", "confirmed_false_matches"}
MARKER = "marked"
ALL_ONES = 2 ** 128 - 1
CAME = "raw_json IS NOT NULL AND (status IN ('done', 'no_answer') OR error LIKE 'parse:%')"   # a reply to read again
OUTCOME = f"""CASE WHEN {CAME} THEN 'received' ELSE 'failed' END AS status,
               CASE WHEN {CAME} THEN NULL WHEN status IN ('queued', 'pending') THEN '{UNFINISHED}'
                    ELSE COALESCE(error, 'no reply in the export') END AS error,
               CASE WHEN raw_json IS NOT NULL THEN completed_at END AS received_at"""
PAGES = """
        SELECT p.id, p.url_key, p.url, p.domain, p.status, p.route, p.http_status, p.next_fetch, p.attempts, p.last_error,
               p.current_version_id AS current_text_id, p.alias_of, COALESCE(p.last_fetched, v.fetched_at) AS last_fetched,
               CASE WHEN v.id IS NOT NULL AND p.status = 'ok' THEN COALESCE(p.last_fetched, v.fetched_at)
                    ELSE v.fetched_at END AS checked_at
        FROM pages p LEFT JOIN page_versions v ON v.id = p.current_version_id ORDER BY p.id"""
FAILED = "task IN ('analyse_answer', 'analyse_page') AND status = 'failed' " \
         "AND id NOT IN (SELECT job_id FROM analysis_results WHERE job_id IS NOT NULL)"


# ---- Reading and writing rows ----------------------------------------------------------------------------------------

def _in(ids):
    return ",".join("?" * len(ids)) or "NULL"


def _batches(items):
    items = list(items)
    return [items[i:i + BATCH] for i in range(0, len(items), BATCH)]


def _md5(value):
    """As Postgres's md5()."""
    return None if value is None else hashlib.md5(value.encode() if isinstance(value, str) else value).hexdigest()


def _insert(con, table, rows):
    """Insert dicts with the same keys."""
    for some in _batches(rows):
        con.executemany(f"INSERT INTO {table} ({', '.join(some[0])}) VALUES ({_in(some[0])})",
                        [tuple(r.values()) for r in some])


def _take(old, new, table, sql):
    """Insert what a query on the export gives, its columns named as the table's."""
    cur = old.execute(sql)
    insert = f"INSERT INTO {table} ({', '.join(c[0] for c in cur.description)}) VALUES ({_in(cur.description)})"
    while rows := cur.fetchmany(BATCH):
        new.executemany(insert, [tuple(r) for r in rows])


def open_export(zip_path, folder):
    """The export's database, unpacked in this folder. Only read."""
    with zipfile.ZipFile(zip_path) as z:
        if "geo.db" not in z.namelist():
            raise SystemExit(f"{zip_path} has no geo.db; is it an export from this tool?")
        z.extract("geo.db", folder)
    old = sqlite3.connect(Path(folder) / "geo.db")   # not db.connect(): it refuses the old tables
    old.row_factory = sqlite3.Row
    old.create_function("md5", 1, _md5, deterministic=True)
    old.create_function("iso", 1, lambda at: schedule.iso(datetime.fromisoformat(at)), deterministic=True)
    has = {r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not has & SHAPE and not db.made_by_an_earlier_release(old):
        raise SystemExit(f"{zip_path} has today's tables: load it with `python src/export.py restore`.")
    if not SHAPE <= has or MARKER not in [r["name"] for r in old.execute("PRAGMA table_info(sources)")]:
        raise SystemExit(f"{zip_path} wasn't made by release 0.11, the only one this loads. Start that release on the "
                         "database the export is of (it brings an earlier one up to date), export it again "
                         "(`python src/export.py export <zip>`), and load that. Nothing was changed.")
    return old


def refuse_rows(con):
    """The database must be empty."""
    for table in db.TABLES:
        if con.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise SystemExit(
                f"{db.location()} is not empty: it has rows in {table}. Nothing was changed. An export is loaded only "
                "into an empty database, before anything of the app starts on it: make a new one, and run this again. "
                "These rows aren't half of an earlier load: one that was interrupted leaves none.")


# ---- What is loaded --------------------------------------------------------------------------------------------------

class Notes:
    """What was not loaded, or not as it was, by name: printed at the end. lost: a result that found no record, which
    must not happen."""

    def __init__(self):
        self.named, self.lost, self.jobs_left, self.matches_left = [], [], 0, 0


def configuration(old, new, notes):
    """Prompts, brands, labels, settings, notes on the charts and the change log; the pipeline paused. The analyses come
    after the light analysis (analyses()), so that it marks no record for them."""
    _take(old, new, "prompts", "SELECT id, number, group_code, group_name, text, external_id, active, intent, weight, "
                               "created_at FROM prompts ORDER BY id")
    _take(old, new, "brands", "SELECT id, name, kind, patterns FROM brands ORDER BY id")
    _take(old, new, "config_changes", "SELECT id, at, editor, table_name, key, old, new FROM config_changes ORDER BY id")
    ids = {r["name"]: r["id"] for r in old.execute("SELECT id, name FROM brands")}
    ids = {**{was: ids[now] for was, now in config_tables.renamed_brands(new).items() if now in ids}, **ids}
    old.create_function("brand_id", 1, ids.get)
    _take(old, new, "domain_labels", "SELECT domain, type, brand_id(brand) AS brand_id, source, note FROM domain_labels")
    notes.named += [f"The label of {r['domain']} names no brand: {r['brand']!r} isn't one." for r in old.execute(
        "SELECT domain, brand FROM domain_labels WHERE brand IS NOT NULL AND brand_id(brand) IS NULL ORDER BY domain")]
    _take(old, new, "annotations", "SELECT id, date, engine, text FROM annotations ORDER BY id")
    _take(old, new, "settings", "SELECT key, value FROM settings WHERE key NOT IN ('scheduler', 'schedule')")
    every, slot = _rhythm(old)
    _insert(new, "settings", [
        {"key": "scheduler", "value": json.dumps({"enabled": False})},
        {"key": "schedule", "value": json.dumps({"every": schedule.text(every), "start": slot and schedule.iso(slot)})}])


def _rhythm(old):
    """(the interval between collections, the time the last scheduled one stands for, or None)."""
    row = old.execute("SELECT value FROM settings WHERE key = 'schedule'").fetchone()
    every = timedelta(days=json.loads(row[0])["collect_every_days"]) if row else config.interval(config.SCHEDULE["every"])
    row = old.execute("SELECT last_started FROM scheduler_state WHERE task = 'collect'").fetchone()
    return every, datetime.fromisoformat(row[0]).astimezone(timezone.utc) if row else None


def _runs(old):
    """{provider: its runs, in the order they started}."""
    runs = defaultdict(list)
    for r in old.execute("SELECT id, provider, run_date, started_at, finished_at FROM runs ORDER BY id"):
        started = datetime.fromisoformat(r["started_at"]).astimezone(timezone.utc)
        runs[r["provider"]].append({**dict(r), "started": started})
    return {p: sorted(rs, key=lambda r: (r["started"], r["id"])) for p, rs in runs.items()}


def _run_of_slot(runs, slot):
    """The one of a provider's runs that used the last slot, or None. The old tick took a slot from SLACK before it. If
    the provider had a run that day already, by hand, the tick started none and the slot was used all the same; else it
    started one, late if it came late. SLACK before a slot just after midnight is the day before: then a run of either
    day that started since counts first."""
    opens = slot - schedule.SLACK
    before = [r for r in runs if r["started"] < opens and r["run_date"] == opens.date().isoformat()]
    since = [r for r in runs if r["started"] >= opens]
    midnight = [r for r in since if opens.date() < slot.date() and r["run_date"] <= slot.date().isoformat()]
    return next(iter(midnight[:1] + before[-1:] + since[:1]), None)


def collections(old, new):
    """The runs. The one that used the last slot stands for that slot, from which the next one is counted; the others for
    the time they started. Of those, one from before the slot is `scheduled` when its day (SLACK later, for one just
    before midnight) is a whole number of intervals from the slot's; the rest were started by hand and move no slot."""
    every, slot = _rhythm(old)
    rows = []
    for runs in _runs(old).values():
        used = _run_of_slot(runs, slot) if slot else None
        for r in runs:
            in_rhythm = slot and r["started"] < slot - schedule.SLACK and \
                ((r["started"] + schedule.SLACK).date() - slot.date()).days % max(every.days, 1) == 0
            rows.append({"id": r["id"], "provider": r["provider"],
                         "due_at": schedule.iso(slot if r is used else r["started"]),
                         "kind": "scheduled" if r is used or in_rhythm else "manual",
                         "started_at": schedule.iso(r["started"]), "ended_at": r["finished_at"]})
    _insert(new, "collections", sorted(rows, key=lambda r: r["id"]))


def collected(old, new):
    """The raw replies and their redirects, the pages and their texts, and the crashed fetches, which would else be tried
    again."""
    collections(old, new)
    _take(old, new, "replies", f"""
        SELECT id, run_id AS collection_id, prompt_id, engine, location, sample_no, request_id, attempts, submitted_at,
               raw_json, cost, cost_unit, {OUTCOME}
        FROM responses ORDER BY id""")
    _take(old, new, "reply_redirects", f"""
        SELECT id, response_id AS reply_id, url, target, attempts, cost, checked_at,
               CASE status WHEN 'pending' THEN 'given_up' ELSE status END AS status,
               CASE status WHEN 'pending' THEN COALESCE(error, '{UNFINISHED}') ELSE error END AS error
        FROM source_redirects ORDER BY id""")
    _take(old, new, "pages", PAGES)
    _take(old, new, "page_texts", """
        SELECT id, page_id, fetched_at, content_hash, final_url, title, description, site_name, lang, published, modified,
               word_count, text_md, links, meta_types, html_gz, route, location, extractor_version
        FROM page_versions ORDER BY id""")
    _take(old, new, "domains", "SELECT domain, route, blocked_count FROM domains "
                               "WHERE route IS NOT NULL OR blocked_count > 0")
    _take(old, new, "jobs", "SELECT id, task, item_key, version, status, attempts, last_error, rejected, model, cost, "
                            "input_tokens, output_tokens, created_at, updated_at FROM jobs WHERE task = 'fetch_page' "
                            "AND status = 'failed' ORDER BY id")
    reading.remap(new)


def false_matches(old, new, notes):
    """The confirmed false matches, on the reply or the page text; the light analysis then leaves them out."""
    known = {"answer": {r[0] for r in new.execute("SELECT id FROM replies")},
             "page": {r[0] for r in new.execute("SELECT id FROM page_texts")}}
    rows = {}
    for r in old.execute("SELECT item_type, item_id, brand, brand_id(brand) AS brand_id, editor, at "
                         "FROM confirmed_false_matches ORDER BY at, item_type, item_id"):
        key = (r["item_type"], r["item_id"], r["brand_id"])
        if r["brand_id"] is None or r["item_id"] not in known[r["item_type"]] or key in rows:
            notes.matches_left += 1
            notes.named.append(f"A false match stays in the export: {r['brand']!r} in {r['item_type']} {r['item_id']}.")
            continue
        rows[key] = {"reply_id": r["item_id"] if r["item_type"] == "answer" else None,
                     "text_id": r["item_id"] if r["item_type"] == "page" else None,
                     "brand_id": r["brand_id"], "editor": r["editor"], "at": r["at"]}
    _insert(new, "false_matches", list(rows.values()))


def read_again(new, notes):
    """The answers read from the replies, and the light analysis of everything, each citation with its text."""
    setup = light.load(new)
    light.texts(new, [r[0] for r in new.execute("SELECT id FROM page_texts ORDER BY id")], setup)
    answers = []
    for r in new.execute("SELECT r.id, r.engine, c.provider FROM replies r JOIN collections c ON c.id = r.collection_id "
                         "WHERE r.status = 'received' ORDER BY r.id").fetchall():
        reply = (r["id"], r["engine"], r["provider"], store.raw_reply(new, r["id"]))
        try:
            with db.savepoint(new):
                answer_id = store.extract(new, *reply)
                if answer_id is None:   # redirects the old release never looked up
                    n = new.execute("UPDATE reply_redirects SET status = 'given_up', error = ? WHERE reply_id = ? "
                                    "AND status = 'pending'", (UNFINISHED, r["id"])).rowcount
                    notes.named.append(f"Reply {r['id']} is read without {n} links, which nobody had looked up.")
                    answer_id = store.extract(new, *reply)
            answers.append(answer_id)
        except Unreadable as e:
            new.execute("UPDATE replies SET status = 'unreadable', error = ? WHERE id = ?", (str(e), r["id"]))
            notes.named.append(f"Reply {r['id']} can't be read: {e}")
    _texts_of_citations(new, setup)
    light.answers(new, answers, setup)
    replies.end(new)
    store.write_coverage(new)


def _texts_of_citations(new, setup):
    """Which text each citation was read with: the first one of its page fetched after the answer came, else the last
    before it. The light analysis keeps it."""
    texts = defaultdict(list)
    for r in new.execute("SELECT id, page_id, fetched_at FROM page_texts ORDER BY fetched_at, id"):
        texts[r["page_id"]].append((r["fetched_at"], r["id"]))
    rows = []
    for r in new.execute(
            "SELECT s.id, COALESCE(p.alias_of, p.id) AS page_id, COALESCE(r.received_at, c.started_at) AS at "
            "FROM sources s JOIN pages p ON p.id = s.page_id JOIN answers a ON a.id = s.answer_id "
            "JOIN replies r ON r.id = a.reply_id JOIN collections c ON c.id = r.collection_id ORDER BY s.id"):
        if of_page := texts.get(r["page_id"]):
            i = min(bisect_left(of_page, (r["at"],)), len(of_page) - 1)
            rows.append({"source_id": r["id"], "light_version": setup.version, "text_id": of_page[i][1],
                         "page_type": "unknown"})   # which light.answers() then finds out
    _insert(new, "source_light", rows)


# ---- The LLM analyses ------------------------------------------------------------------------------------------------

def analyses(old, new):
    """Every version, made current when it was made, but for the current one, which was so last; and which prompts each is
    switched on for."""
    since = {}
    for r in old.execute("SELECT name, version, config, prompt, schema, is_current, created_at FROM analyses "
                         "ORDER BY name, is_current, created_at, version").fetchall():
        at = datetime.fromisoformat(r["created_at"]).replace(tzinfo=timezone.utc)
        if r["name"] in since:
            at = max(at, since[r["name"]] + timedelta(microseconds=1))
        since[r["name"]] = at
        _insert(new, "analyses", [{"current_since": at.isoformat(timespec="microseconds"),
                                   **{k: r[k] for k in ("name", "version", "config", "prompt", "schema", "created_at")}}])
    _take(old, new, "prompt_analyses", "SELECT prompt_id, analysis FROM prompt_analyses")


def llm_results(old, new, notes):
    """The results and the failed jobs, each under the mark of its record, which wants the version it has: so nothing is
    due."""
    current = {r["id"]: r["answer_id"] for r in new.execute("SELECT id, answer_id FROM replies")}
    records = {"answer": current, "page": {r[0]: r[0] for r in new.execute("SELECT id FROM page_texts")}}
    versions = {(r["name"], r["version"]): {"config": json.loads(r["config"]), "prompt": r["prompt"],
                                            "schema": json.loads(r["schema"]), "since": r["current_since"]}
                for r in new.execute("SELECT * FROM analyses")}
    found, jobs = [], {r["id"]: r for r in old.execute("SELECT * FROM jobs WHERE task IN ('analyse_answer', 'analyse_page')")}
    for r in old.execute("SELECT * FROM analysis_results ORDER BY id"):
        old_id = r["response_id"] if r["item_type"] == "answer" else r["version_id"]
        item = records[r["item_type"]].get(old_id)
        missing = "answer or page text" if item is None else "definition" if (r["analysis"], r["version"]) not in versions \
            else "job" if r["job_id"] not in jobs else None
        if missing:
            notes.lost.append(f"Result {r['id']} ({r['analysis']} {r['version']}, {r['item_type']} {old_id}) finds no "
                              f"{missing}.")
            continue
        found.append({"analysis": r["analysis"], "version": r["version"], "type": r["item_type"], "old": old_id,
                      "item": item, "job": jobs[r["job_id"]], "result": r})
    found += _failed(old, records, versions, {(f["analysis"], f["type"], f["item"]) for f in found}, notes)
    _marks(new, found, versions)
    _jobs(new, found)
    _outputs(old, new, [f for f in found if f["result"]], versions)


def _failed(old, records, versions, analysed, notes):
    """The failed jobs of records without a result: of several, the one of the version made current last. The others stay
    in the export."""
    texts = {r["id"]: _md5(r["answer_md"] or "")[:16] for r in old.execute("SELECT id, answer_md FROM responses")}
    out = {}
    for j in sorted(old.execute(f"SELECT * FROM jobs WHERE {FAILED}"), key=lambda j: j["id"]):
        item_type = j["task"].removeprefix("analyse_")
        analysis, first, last = j["item_key"].split(":")
        old_id = int(first if item_type == "answer" else last)
        key = (analysis, item_type, records[item_type].get(old_id))
        why = None
        if key[2] is None or item_type == "answer" and texts[old_id] != last:
            why = "the text it was about isn't there any more"
        elif (analysis, j["version"]) not in versions:
            why = "its definition isn't there any more"
        elif key in analysed:
            why = "its record has a result of another version"
        elif key in out:
            if versions[analysis, out[key]["version"]]["since"] > versions[analysis, j["version"]]["since"]:
                why = "its record has a later one"
            else:
                j, out[key] = out[key]["job"], {**out[key], "version": j["version"], "job": j}
                why = "its record has a later one"
        else:
            out[key] = {"analysis": analysis, "version": j["version"], "type": item_type, "old": old_id, "item": key[2],
                        "job": j, "result": None}
        if why:
            notes.jobs_left += 1
            notes.named.append(f"Failed LLM job {j['id']} ({analysis} {j['version']}, {item_type} {old_id}) stays in the "
                               f"export: {why}.")
    return list(out.values())


def _marks(new, found, versions):
    """A mark per record, still needed if the version's trigger selects the record, and if an answer that counts cites
    the page text."""
    of_answer = {r["answer_id"]: r["collection_id"] for r in new.execute("SELECT answer_id, collection_id "
                                                                         "FROM current_answers")}
    of_text = {r[0]: r[1] for r in new.execute(
        "SELECT l.text_id, MAX(a.collection_id) FROM source_light l JOIN sources s ON s.id = l.source_id "
        "JOIN current_answers a ON a.answer_id = s.answer_id WHERE s.role = 'cited' GROUP BY l.text_id")}
    counts = {"answer": of_answer, "page": of_text}
    needed = {(*key, *item) for key in versions for item in marks.selected(
        new, *key, {(f["type"], f["item"]) for f in found if (f["analysis"], f["version"]) == key})}
    for i, f in enumerate(found, 1):
        f["mark"] = i
    _insert(new, "marks", [
        {"id": f["mark"], "analysis": f["analysis"], "answer_id": f["item"] if f["type"] == "answer" else None,
         "text_id": f["item"] if f["type"] == "page" else None, "wanted_version": f["version"],
         "needed": int((f["analysis"], f["version"], f["type"], f["item"]) in needed and f["item"] in counts[f["type"]]),
         "collection_id": counts[f["type"]].get(f["item"], 0)} for f in found])


def _jobs(new, found):
    """What each result and each failure cost. One queued again for a record that has its result is over."""
    kept = ("id", "task", "version", "attempts", "last_error", "rejected", "external_id", "model", "output", "input_tokens",
            "output_tokens", "cost", "created_at", "updated_at")
    _insert(new, "jobs", [{**{k: f["job"][k] for k in kept}, "item_key": str(f["mark"]),
                           "status": "failed" if f["job"]["status"] == "failed" else "done"} for f in found])


def _outputs(old, new, found, versions):
    """The results. input_hash: of what the old release filled the request with; when today's code reads something else
    of the record, the output is out of step."""
    _insert(new, "light_versions", [{"version": LIGHT_VERSION, "first_used": config_tables.now()}])
    for item_type in marks.COLUMN:
        for some in _batches(f for f in found if f["type"] == item_type):
            then, now = _contexts(old, item_type, [f["old"] for f in some]), \
                marks.contexts(new, item_type, [f["item"] for f in some])
            rows = []
            for f in some:
                d, r = versions[f["analysis"], f["version"]], f["result"]
                made_from = marks.input_hash(d, item_type, then[f["old"]])
                rows.append({"id": r["id"], "mark_id": f["mark"], "version": r["version"], "light_version": LIGHT_VERSION,
                             "input_hash": made_from, "job_id": r["job_id"], "model": r["model"], "output": r["output"],
                             "out_of_step": int(made_from != marks.input_hash(d, item_type, now[f["item"]])),
                             "created_at": r["created_at"]})
            _insert(new, "outputs", rows)
            _insert(new, "analysis_fields", [
                dict(zip(("output_id", "record", "position", "field", "n", "value"), (f["result"]["id"], *row)))
                for f in some for row in flatten(json.loads(f["result"]["output"]))])


def _contexts(old, item_type, ids):
    """marks.contexts() as the old release had them: its texts, its brand matches, its site types."""
    out, named = {}, defaultdict(list)
    if item_type == "answer":
        for r in old.execute("SELECT r.id, r.answer_md, r.engine, u.provider, u.run_date, p.text FROM responses r "
                             "JOIN runs u ON u.id = r.run_id JOIN prompts p ON p.id = r.prompt_id "
                             f"WHERE r.id IN ({_in(ids)})", ids):
            out[r["id"]] = {"content": r["answer_md"] or "", "question": r["text"], "engine": r["engine"],
                            "provider": r["provider"], "run_date": r["run_date"]}
    else:
        for r in old.execute("SELECT v.id, v.text_md, v.title, v.published, p.url, p.domain, d.type FROM page_versions v "
                             "JOIN pages p ON p.id = v.page_id LEFT JOIN domains d ON d.domain = p.domain "
                             f"WHERE v.id IN ({_in(ids)})", ids):
            out[r["id"]] = {"content": marks.cut(r["text_md"] or ""), "url": r["url"], "title": r["title"] or "",
                            "published": r["published"] or "no date", "domain": r["domain"],
                            "domain_type": r["type"] or "unclassified"}
    table, column = ("mentions", "response_id") if item_type == "answer" else ("page_mentions", "version_id")
    for r in old.execute(f"SELECT m.{column} AS item, b.name FROM {table} m JOIN brands b ON b.id = m.brand_id "
                         f"WHERE m.{column} IN ({_in(ids)}) ORDER BY m.{column}, m.first_pos", ids):
        named[r["item"]].append(r["name"])
    return {i: {**ctx, "brands_found": ", ".join(named[i]) or "none", "brands_found_list": named[i]}
            for i, ctx in out.items()}


def ask_for_missing(new):
    """One open request per analysis for the records that need it and have neither a result nor a failed job: nothing is
    analysed until someone says yes to it."""
    for name, version in new.execute("SELECT name, version FROM current_analyses ORDER BY name").fetchall():
        due = [d for d in redo_requests.llm_due(new, name, version, redo_requests.scope()) if d["mark_id"] is None]
        if not due:
            continue
        request = new.execute("INSERT INTO redo_requests (kind, analysis, version, editor, requested_at) "
                              "VALUES ('llm',?,?,?,?) RETURNING id", (name, version, EDITOR, config_tables.now())).fetchone()[0]
        for item_type, column in marks.COLUMN.items():
            _insert(new, "marks", [{"analysis": name, column: d["item"], "needed": 1, "wanted_version": version,
                                    "request_id": request, "waits": 1, "collection_id": d["collection_id"]}
                                   for d in due if d["item_type"] == item_type])


def build(old, new, notes):
    """The whole new database, in an empty one."""
    configuration(old, new, notes)
    collected(old, new)
    false_matches(old, new, notes)
    read_again(new, notes)
    analyses(old, new)
    llm_results(old, new, notes)
    ask_for_missing(new)
    new.commit()


def write(new, con):
    """Copy the new database into the app's, in the transaction the caller commits."""
    for table in db.TABLES:
        cols = [c[0] for c in new.execute(f"SELECT * FROM {table} LIMIT 0").description]
        _take(new, con, table, f"SELECT {', '.join(cols)} FROM {table}")
        if db.is_postgres() and "id" in cols:   # new rows go on after these ids
            con.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), COALESCE(MAX(id), 0) + 1, false) "
                        f"FROM {table}")
    if db.is_postgres():
        con.execute("ANALYZE")
    else:
        con.execute("INSERT INTO answers_fts (answer_md, answer_id) SELECT answer_md, id FROM answers WHERE answer_md <> ''")


# ---- Checking it -----------------------------------------------------------------------------------------------------

# What must be the same on both sides: (what, a query on the export, one on the loaded database); a row's first column is
# its key. Texts and stored files are compared by their hash, made where they are.
SAME = [
    ("prompts", *["SELECT id, number, group_code, group_name, text, external_id, active, intent, weight, created_at "
                  "FROM prompts"] * 2),
    ("brands", *["SELECT id, name, kind, patterns FROM brands"] * 2),
    ("domain labels", "SELECT domain, type, brand_id(brand), source, note FROM domain_labels",
     "SELECT domain, type, brand_id, source, note FROM domain_labels"),
    ("settings, but the schedule and the switch", *["SELECT key, value FROM settings WHERE key NOT IN "
                                                    "('scheduler', 'schedule')"] * 2),
    ("notes on the charts", *["SELECT id, date, engine, text FROM annotations"] * 2),
    ("change log entries", *["SELECT id, at, editor, table_name, key, old, new FROM config_changes"] * 2),
    ("versions of analyses", "SELECT name || ' ' || version, config, prompt, schema, created_at, is_current FROM analyses",
     "SELECT a.name || ' ' || a.version, a.config, a.prompt, a.schema, a.created_at, CASE WHEN c.version IS NULL THEN 0 "
     "ELSE 1 END FROM analyses a LEFT JOIN current_analyses c ON c.name = a.name AND c.version = a.version"),
    ("analyses switched on for a prompt", *["SELECT prompt_id || ' ' || analysis FROM prompt_analyses"] * 2),
    ("collections, and when they started", "SELECT id, provider, iso(started_at) FROM runs",
     "SELECT id, provider, started_at FROM collections"),
    ("replies", "SELECT id, run_id, prompt_id, engine, location, sample_no, attempts, request_id, submitted_at, cost, "
                "cost_unit FROM responses", "SELECT id, collection_id, prompt_id, engine, location, sample_no, attempts, "
                                            "request_id, submitted_at, cost, cost_unit FROM replies"),
    ("how each reply ended, and when it came", f"SELECT id, {OUTCOME} FROM responses",
     "SELECT id, CASE WHEN status IN ('read', 'unreadable') THEN 'received' ELSE status END, "
     "CASE WHEN status <> 'unreadable' THEN error END, received_at FROM replies"),
    ("raw replies, byte for byte", "SELECT id, md5(raw_json) FROM responses WHERE raw_json IS NOT NULL",
     "SELECT id, md5(raw_json) FROM replies WHERE raw_json IS NOT NULL"),
    ("pages, and when they were fetched", PAGES,
     "SELECT id, url_key, url, domain, status, route, http_status, next_fetch, attempts, last_error, current_text_id, "
     "alias_of, last_fetched, checked_at FROM pages"),
    ("page texts", *["SELECT id, page_id, fetched_at, content_hash, final_url, title, description, site_name, lang, "
                     "published, modified, word_count, md5(text_md), md5(links), meta_types, route, location, "
                     f"extractor_version FROM {t}" for t in ("page_versions", "page_texts")]),
    ("stored pages, byte for byte", *[f"SELECT id, md5(html_gz) FROM {t} WHERE html_gz IS NOT NULL"
                                      for t in ("page_versions", "page_texts")]),
    ("domains with a route or a block", *["SELECT domain, route, blocked_count FROM domains WHERE route IS NOT NULL "
                                          "OR blocked_count > 0"] * 2),
    ("LLM results, each on its record", "SELECT r.id, r.analysis, r.version, r.response_id, r.version_id, r.job_id, "
     "r.model, md5(r.output), r.created_at, j.cost, j.input_tokens, j.output_tokens FROM analysis_results r "
     "LEFT JOIN jobs j ON j.id = r.job_id",
     "SELECT o.id, m.analysis, o.version, a.reply_id, m.text_id, o.job_id, o.model, md5(o.output), o.created_at, j.cost, "
     "j.input_tokens, j.output_tokens FROM outputs o JOIN marks m ON m.id = o.mark_id JOIN jobs j ON j.id = o.job_id "
     "AND j.item_key = CAST(m.id AS TEXT) LEFT JOIN answers a ON a.id = m.answer_id"),
    ("fields of the LLM results", *[f"SELECT {i} || ' ' || record || ' ' || position || ' ' || field || ' ' || n, value "
                                    "FROM analysis_fields" for i in ("result_id", "output_id")]),
]
PER_VERSION = ("SELECT r.analysis || ' ' || r.version || ', ' || r.item_type || 's', COUNT(*) FROM analysis_results r "
               "GROUP BY 1", "SELECT m.analysis || ' ' || o.version || CASE WHEN m.answer_id IS NULL THEN ', pages' "
                             "ELSE ', answers' END, COUNT(*) FROM outputs o JOIN marks m ON m.id = o.mark_id GROUP BY 1")
OLD_LIST = """
    SELECT DISTINCT p.id FROM sources s JOIN pages a ON a.id = s.page_id JOIN pages p ON p.id = COALESCE(a.alias_of, a.id)
    JOIN responses r ON r.id = s.response_id JOIN runs u ON u.id = r.run_id
    WHERE s.role = 'cited' AND u.run_date >= ? AND p.alias_of IS NULL AND (p.status IS NULL OR p.next_fetch IS NOT NULL)"""


# The citations whose text isn't the one _texts_of_citations() describes.
OTHER_TEXT = """
    SELECT s.id FROM sources s JOIN pages p ON p.id = s.page_id JOIN answers a ON a.id = s.answer_id
    JOIN replies r ON r.id = a.reply_id JOIN collections c ON c.id = r.collection_id
    LEFT JOIN source_light l ON l.source_id = s.id
    WHERE l.source_id IS NULL OR l.text_id IS DISTINCT FROM COALESCE(
        (SELECT t.id FROM page_texts t WHERE t.page_id = COALESCE(p.alias_of, p.id)
         AND t.fetched_at >= COALESCE(r.received_at, c.started_at) ORDER BY t.fetched_at, t.id LIMIT 1),
        (SELECT t.id FROM page_texts t WHERE t.page_id = COALESCE(p.alias_of, p.id)
         ORDER BY t.fetched_at DESC, t.id DESC LIMIT 1))
    ORDER BY s.id"""


def _rows(con, sql):
    return {r[0]: tuple(r)[1:] for r in con.execute(sql)}


def _content(con, table, columns):
    """(the number of rows, a hash of them all in any order). Long texts and files are hashed where they are."""
    n = total = 0
    values = ", ".join(f"md5({c})" if kind == "BLOB" else f"CASE WHEN length({c}) > 32 THEN md5({c}) ELSE {c} END"
                       if kind == "TEXT" else c for c, kind in columns)
    for r in con.execute(f"SELECT {values} FROM {table}"):
        n, total = n + 1, total + int(_md5(repr(tuple(r))), 16) & ALL_ONES
    return n, total


def not_as_written(new, con):
    """The tables of the loaded database that don't hold, row by row, what was put together for them; and the number of
    rows on each side."""
    differ, written, loaded = [], 0, 0
    for table in db.TABLES:
        columns = [(c["name"], c["type"]) for c in new.execute(f"PRAGMA table_info({table})")]
        was, is_ = _content(new, table, columns), _content(con, table, columns)
        written, loaded = written + was[0], loaded + is_[0]
        differ += [table] * (was != is_)
    return differ, written, loaded


def off_the_rhythm(old, con):
    """What the schedule would open at another time than the old release: a provider with a collection has nothing due
    from the last slot until SLACK before the next, which is then due."""
    every, slot = _rhythm(old)
    if not slot:
        return []
    second, following = timedelta(seconds=1), slot + every
    at, wrong = lambda when: schedule.iso(when) if when else "nothing", []
    for now, due in ((slot + second, None), (following - schedule.SLACK - second, None), (following, following)):
        for provider, turn in schedule.turns(con, _runs(old), now).items():
            if turn.due != due:
                wrong.append(f"at {at(now)}, due for {provider}: {at(turn.due)}, but {at(due)} in the old release")
    return wrong


def check(old, new, con, notes):
    """Compare the loaded database, as it reads, with the export, and with what was put together from it: prints what each
    holds, and returns what is wrong."""
    wrong = []
    print(f"\n{'':52}{'in the export':>15}{'loaded':>10}")

    def line(what, was, is_, ok):
        print(f"{what:52}{was:15,}{is_:10,}" + ("" if ok else "   <- differs"))
        if not ok:
            wrong.append(f"{what}: {was:,} in the export, {is_:,} loaded as they were")

    def compare(what, was, is_, more=False):
        same = sum(is_.get(k) == v for k, v in was.items())
        line(what, len(was), same, same == len(was) and (more or len(is_) == len(was)))
    for what, sql, today in SAME:
        compare(what, _rows(old, sql), _rows(con, today))
    # Today's parsers may find a redirect more, and read a reply that the old release couldn't.
    compare("redirects", _rows(old, "SELECT id, response_id, url, target, attempts, cost FROM source_redirects"),
            _rows(con, "SELECT id, reply_id, url, target, attempts, cost FROM reply_redirects"), more=True)
    compare("replies read, with an answer or without", _rows(
        old, "SELECT id, CASE status WHEN 'done' THEN 1 ELSE 0 END FROM responses WHERE status IN ('done', 'no_answer')"),
        _rows(con, "SELECT reply_id, has_answer FROM current_answers"), more=True)
    then, now = (_rows(c, sql) for c, sql in zip((old, con), PER_VERSION))
    for what in sorted(then.keys() | now.keys()):
        n, loaded = then.get(what, (0,))[0], now.get(what, (0,))[0]
        line(f"  results of {what}", n, loaded, n == loaded)
    for what, sql, today, left in (
            ("LLM jobs that failed, without a result", f"SELECT COUNT(*) FROM jobs WHERE {FAILED}",
             "SELECT COUNT(*) FROM jobs j WHERE task <> 'fetch_page' AND status = 'failed' AND NOT EXISTS (SELECT 1 FROM "
             "outputs o WHERE o.job_id = j.id)", notes.jobs_left),
            ("confirmed false matches", "SELECT COUNT(*) FROM confirmed_false_matches",
             "SELECT COUNT(*) FROM false_matches", notes.matches_left)):
        n, loaded = old.execute(sql).fetchone()[0], con.execute(today).fetchone()[0]
        line(what + (f" ({left} left there)" if left else ""), n, loaded, n - left == loaded)

    failed = "SELECT id, task, version, attempts, last_error, rejected, model, cost, input_tokens, output_tokens, " \
             "created_at, updated_at FROM jobs WHERE status = 'failed'"
    was, is_ = _rows(old, failed), _rows(con, failed)
    compare("failed jobs, with their errors", {k: v for k, v in was.items() if k in is_ or v[0] == "fetch_page"}, is_)
    compare("collections that ended, and when", _rows(old, "SELECT id, finished_at FROM runs WHERE finished_at IS NOT "
                                                           "NULL"), _rows(con, "SELECT id, ended_at FROM collections"),
            more=True)
    differ, written, loaded = not_as_written(new, con)
    print(f"{'rows of all tables, as they were put together':52}{written:15,}{loaded:10,}"
          + (f"   <- differs: {', '.join(differ)}" if differ else ""))
    wrong += [f"the table {t} doesn't hold what was written to it" for t in differ]
    if cited := [r[0] for r in con.execute(OTHER_TEXT)]:
        wrong.append(f"{len(cited)} citations have another text than the first after their answer, else the last before: "
                     f"{cited[:20]}")

    # Nothing may start by itself.
    wrong += off_the_rhythm(old, con)
    if n := con.execute("SELECT COUNT(*) FROM collections WHERE ended_at IS NULL").fetchone()[0]:
        wrong.append(f"{n} collections are under way")
    if config_tables.scheduler_enabled(con):
        wrong.append("the pipeline isn't paused")
    if n := con.execute("SELECT COUNT(*) FROM mark_states WHERE state IN ('due', 'under way')").fetchone()[0]:
        wrong.append(f"{n} LLM analyses are due")
    if n := con.execute("SELECT COUNT(*) FROM jobs WHERE status NOT IN ('done', 'failed')").fetchone()[0]:
        wrong.append(f"{n} jobs are open")
    if n := con.execute("SELECT COUNT(*) FROM replies WHERE status IN ('queued', 'pending', 'received')").fetchone()[0] + \
            con.execute("SELECT COUNT(*) FROM reply_redirects WHERE status = 'pending'").fetchone()[0]:
        wrong.append(f"{n} replies or redirects are still to be asked for")
    if pages := light.without_text(con):
        wrong.append(f"{len(pages)} pages have a text that one of their citations lacks: {pages[:20]}")
    listed = {r[0] for r in old.execute(OLD_LIST, (config.SCRAPER["since"],))}
    due = [r["id"] for r in fetch_page.scrape_list(con)]
    if new := sorted(set(due) - listed):
        wrong.append(f"{len(new)} pages would be fetched that weren't due in the old database: {new[:20]}")
    print(f"\nPages to fetch at the next tick: {len(due)}, all due in the old database." if not new else "")
    return [f"{len(notes.lost)} LLM results are lost: " + " ".join(notes.lost)] * bool(notes.lost) + wrong


# What today's code may read otherwise, by reply or page text: (what, the export's, the loaded database's).
READ = [
    ("answers with another text (replies)", "SELECT id, md5(answer_md) FROM responses WHERE status = 'done'",
     "SELECT reply_id, md5(answer_md) FROM current_answers WHERE has_answer = 1"),
    ("answers with other sources (replies)",
     "SELECT s.response_id, s.page_id || ' ' || COALESCE(s.role, '') FROM sources s JOIN responses r ON r.id = s.response_id "
     "WHERE r.status IN ('done', 'no_answer')",
     "SELECT a.reply_id, s.page_id || ' ' || COALESCE(s.role, '') FROM sources s JOIN current_answers a "
     "ON a.answer_id = s.answer_id"),
    ("answers naming other brands (replies)",
     "SELECT m.response_id, m.brand_id FROM mentions m JOIN responses r ON r.id = m.response_id WHERE r.status = 'done'",
     "SELECT a.reply_id, m.brand_id FROM mentions m JOIN current_answers a ON a.answer_id = m.answer_id"),
    ("page texts naming other brands (texts)", "SELECT version_id, brand_id FROM page_mentions",
     "SELECT text_id, brand_id FROM page_mentions"),
]
# The LLM results in the old release's figures: of an answer, or of the current text of a page that an answer cites.
COUNTED = """
    SELECT a.id FROM analysis_results a JOIN responses r ON r.id = a.response_id WHERE a.status = 'ok' AND r.status = 'done'
    UNION SELECT a.id FROM analysis_results a WHERE a.status = 'ok' AND a.version_id IN (
        SELECT t.current_version_id FROM sources s JOIN responses r ON r.id = s.response_id JOIN pages p ON p.id = s.page_id
        JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) WHERE s.role = 'cited' AND r.status = 'done')"""


def _lists(con, sql):
    """{key: the set of its values}."""
    out = defaultdict(set)
    for key, value in con.execute(sql):
        out[key].add(value)
    return out


def tell(old, con, notes):
    """What to know about the loaded database, beside the counts."""
    print("Read otherwise by today's code than by the old release:")
    for what, sql, today in READ:
        was, now = _lists(old, sql), _lists(con, today)
        differ = sorted(i for i in was.keys() | now.keys() if was.get(i) != now.get(i))
        print(f"  {what}: {len(differ)}{f' ({differ[:20]})' if differ else ''}.")
    for r in con.execute("SELECT collection_id, COUNT(*) AS n FROM replies WHERE error = ? GROUP BY 1 ORDER BY 1",
                         (UNFINISHED,)):
        print(f"Replies of collection {r['collection_id']} still queued or pending in the export, loaded as failed: "
              f"{r['n']}.")
    step = [r[0] for r in con.execute("SELECT id FROM outputs WHERE out_of_step = 1 ORDER BY id")]
    print(f"LLM results out of step with what today's code reads: {len(step)}{f' (results {step[:20]})' if step else ''}.")
    counted, kept = {r[0] for r in old.execute(COUNTED)}, defaultdict(list)
    for r in con.execute("SELECT m.analysis, CASE WHEN m.answer_id IS NULL THEN 'page texts' ELSE 'answers' END AS what, "
                         "o.id FROM marks m JOIN outputs o ON o.mark_id = m.id WHERE m.needed = 0 ORDER BY 1, 2, 3"):
        kept[r["analysis"], r["what"]].append(r["id"])
    for (analysis, what), ids in kept.items():
        gone = [i for i in ids if i in counted]
        print(f"Results kept, and in no figure: {len(ids)} {what} of {analysis} (not cited any more, or without the brands "
              f"it is about). The old release counted {len(gone)} of them in its figures"
              f"{f' (results {gone[:20]})' if gone else ''}.")
    for r in redo_requests.open_requests(con):
        kinds = Counter()
        for (_, _, item_type), n in redo_requests.waiting(con, r["id"]).items():
            kinds["answers" if item_type == "answer" else "page texts"] += n
        print(f"Request {r['id']} waits for an OK: {r['about']}, " + " and ".join(f"{n} {k}" for k, n in kinds.items())
              + f", {redo_requests.money(r['cost'], r['roughly'])}.")
    for text in notes.named:
        print(text)
    every, slot = schedule.rhythm(con)
    for r in con.execute("SELECT * FROM collections WHERE due_at <> started_at ORDER BY id"):
        print(f"Collection {r['id']} ({r['provider']}) stands for {r['due_at']}; it started {r['started_at']}.")
    print(f"The pipeline is paused. Collections: every {schedule.text(every)}, counted from "
          f"{slot and schedule.iso(slot)}.")


def load(zip_path):
    """Load it, or end with a message and an error, having changed nothing."""
    con = db.connect()
    refuse_rows(con)
    con.close()
    with tempfile.TemporaryDirectory() as tmp:
        old, notes = open_export(zip_path, tmp), Notes()
        print("Reading the export …", flush=True)
        new = db.connect(Path(tmp) / "new.db")
        build(old, new, notes)
        con = db.connect()
        try:
            refuse_rows(con)
            print(f"Writing to {db.location()} …", flush=True)
            write(new, con)
            for c in (new, con) if not db.is_postgres() else (new,):
                c.create_function("md5", 1, _md5, deterministic=True)
            wrong = check(old, new, con, notes)
            tell(old, con, notes)
            if wrong:
                raise SystemExit("NOT LOADED: the database is left empty.\n- " + "\n- ".join(wrong))
            con.commit()
            print(f"Loaded into {db.location()}.")
        finally:
            con.rollback()
            for c in (con, new, old):
                c.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zip")
    load(ap.parse_args().zip)


if __name__ == "__main__":
    main()
