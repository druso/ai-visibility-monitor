"""scripts/load_export.py: an export of the last release with the former tables, written here by hand, loaded into an
empty database: what each old row becomes, that nothing paid starts by itself, and what is refused. Run with:
.venv/bin/pytest"""
import gzip
import hashlib
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest

import config
import jobqueue
import tasks  # noqa: F401
from common.urls import url_key
from conftest import DATABASES, database
from storage import config_tables, db, redo_requests, schedule
from test_extract import A, B, BASE, PANEL, gemini

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import load_export  # noqa: E402

GOTO = "https://www.google.com/goto?url="
MOVED, VISIT = "https://ellerton.example/visit", "https://www.ellerton.example/visit-us"   # MOVED redirects to VISIT


def ai_mode(link):
    return {"results": [{"json": {"response_text": "Orchard Hall is open.", "links": [], "citations": [
        {"text": "Orchard Hall is open.", "urls": [GOTO + link]}]}}]}


SERP = {"results": [{"json": {"results": {"organic": [{"pos": 1, "url": "https://b.eu/guide", "title": "Guide"}]}}}]}
TEXT = gemini(BASE)["results"][0]["json"]["markdown_text"]
HASH = hashlib.md5(TEXT.encode()).hexdigest()[:16]   # of an answer, in the key of its job


def zipped(value):
    """As stored: its bytes must not change."""
    return gzip.compress(value.encode() if isinstance(value, str) else json.dumps(value).encode(), mtime=7)


OLD_SCHEMA = """
CREATE TABLE prompts (id INTEGER PRIMARY KEY, number INTEGER UNIQUE, group_code TEXT, group_name TEXT,
    text TEXT NOT NULL UNIQUE, external_id TEXT, branded INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, intent TEXT,
    weight REAL NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE brands (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, patterns TEXT NOT NULL);
CREATE TABLE domain_labels (domain TEXT PRIMARY KEY, type TEXT NOT NULL, brand TEXT, source TEXT, note TEXT);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE annotations (id INTEGER PRIMARY KEY, date TEXT NOT NULL, engine TEXT, text TEXT NOT NULL);
CREATE TABLE config_changes (id INTEGER PRIMARY KEY, at TEXT NOT NULL, editor TEXT NOT NULL, table_name TEXT NOT NULL,
    key TEXT NOT NULL, old TEXT, new TEXT);
CREATE TABLE runs (id INTEGER PRIMARY KEY, run_date TEXT NOT NULL, provider TEXT NOT NULL DEFAULT 'oxylabs',
    started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL DEFAULT 'running');
CREATE TABLE responses (id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, prompt_id INTEGER NOT NULL,
    engine TEXT NOT NULL, location TEXT NOT NULL DEFAULT 'US', sample_no INTEGER NOT NULL DEFAULT 1, request_id TEXT,
    status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1, submitted_at TEXT, completed_at TEXT, error TEXT,
    model TEXT, answer_md TEXT, answer_text TEXT, raw_json BLOB, cost REAL, cost_unit TEXT);
CREATE TABLE source_redirects (id INTEGER PRIMARY KEY, response_id INTEGER NOT NULL, url TEXT NOT NULL, target TEXT,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
    cost REAL NOT NULL DEFAULT 0, checked_at TEXT);
CREATE TABLE pages (id INTEGER PRIMARY KEY, url_key TEXT NOT NULL UNIQUE, url TEXT NOT NULL, domain TEXT NOT NULL,
    first_seen TEXT NOT NULL, status TEXT, route TEXT, http_status INTEGER, last_fetched TEXT, next_fetch TEXT,
    attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, current_version_id INTEGER, alias_of INTEGER);
CREATE TABLE page_versions (id INTEGER PRIMARY KEY, page_id INTEGER NOT NULL, fetched_at TEXT NOT NULL,
    content_hash TEXT NOT NULL, final_url TEXT, title TEXT, description TEXT, site_name TEXT, lang TEXT, published TEXT,
    modified TEXT, word_count INTEGER NOT NULL, text_md TEXT, links TEXT, meta_types TEXT, html_gz BLOB,
    route TEXT NOT NULL, location TEXT, cost REAL NOT NULL DEFAULT 0, extractor_version TEXT);
CREATE TABLE domains (domain TEXT PRIMARY KEY, type TEXT, brand_id INTEGER, type_source TEXT, route TEXT,
    blocked_count INTEGER NOT NULL DEFAULT 0, last_ok TEXT);
CREATE TABLE sources (id INTEGER PRIMARY KEY, response_id INTEGER NOT NULL, page_id INTEGER NOT NULL, role TEXT,
    marked INTEGER, linked INTEGER, rank INTEGER NOT NULL DEFAULT 1);
CREATE TABLE mentions (response_id INTEGER NOT NULL, brand_id INTEGER NOT NULL, first_pos INTEGER NOT NULL);
CREATE TABLE page_mentions (version_id INTEGER NOT NULL, brand_id INTEGER NOT NULL, first_pos INTEGER NOT NULL);
CREATE TABLE jobs (id INTEGER PRIMARY KEY, task TEXT NOT NULL, item_key TEXT NOT NULL, version TEXT NOT NULL,
    status TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 0, run_after TEXT, attempts INTEGER NOT NULL DEFAULT 1,
    last_error TEXT, rejected TEXT, locked_until TEXT, external_id TEXT, model TEXT, output TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0, output_tokens INTEGER NOT NULL DEFAULT 0, cost REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '2026-11-03 09:00:00', updated_at TEXT NOT NULL DEFAULT '2026-11-03 09:05:00');
CREATE TABLE analyses (name TEXT NOT NULL, version TEXT NOT NULL, is_current INTEGER NOT NULL DEFAULT 0,
    config TEXT NOT NULL, prompt TEXT NOT NULL, schema TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE prompt_analyses (prompt_id INTEGER NOT NULL, analysis TEXT NOT NULL, since TEXT NOT NULL);
CREATE TABLE analysis_results (id INTEGER PRIMARY KEY, analysis TEXT NOT NULL, version TEXT NOT NULL,
    item_type TEXT NOT NULL, response_id INTEGER, version_id INTEGER, job_id INTEGER NOT NULL, model TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok', output TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT '2026-11-03 09:05:00');
CREATE TABLE analysis_fields (result_id INTEGER NOT NULL, record TEXT NOT NULL, position INTEGER NOT NULL,
    field TEXT NOT NULL, n INTEGER NOT NULL, value TEXT, number REAL);
CREATE TABLE confirmed_false_matches (item_type TEXT NOT NULL, item_id INTEGER NOT NULL, brand TEXT NOT NULL,
    editor TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE scheduler_state (task TEXT PRIMARY KEY, last_started TEXT NOT NULL, version TEXT);
"""


def put(con, table, **row):
    con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


HALL, ROSEWOOD, ASHBY = 3, 5, 6   # brands
CFG = {"applies_to": ["answer", "page"], "trigger": {"brands": ["Orchard Hall"]}, "models": {"sync": ["gpt-4.1-mini"]},
       "message": {"answer": "{{question}} {{content}} {{brands_found}}",
                   "page": "{{url}} {{domain_type}} {{content}} {{brands_found}}"}}


def reply(con, id_, run, engine, status, raw=None, at=None, text=None, **more):
    put(con, "responses", id=id_, run_id=run, prompt_id=7, engine=engine, status=status, completed_at=at, answer_md=text,
        raw_json=raw and zipped(raw), **{"cost": 0.5, "cost_unit": "USD", **more})
    if text and "Orchard Hall" in text:
        put(con, "mentions", response_id=id_, brand_id=HALL, first_pos=1)
    if text and "Rosewood" in text:
        put(con, "mentions", response_id=id_, brand_id=ROSEWOOD, first_pos=2)


def page(con, id_, url, domain, **more):
    put(con, "pages", id=id_, url_key=url_key(url), url=url, domain=domain, first_seen="2026-11-02", **more)


def page_text(con, id_, page_id, at, words, **more):
    text = f"# Gardens {id_}\n\nOrchard Hall is one of them. " + "A path goes on. " * 20 + words
    put(con, "page_versions", id=id_, page_id=page_id, fetched_at=at, word_count=len(text.split()), text_md=text,
        content_hash=hashlib.sha256(text.encode()).hexdigest(), html_gz=zipped(f"<p>{words}</p>"), route="direct",
        extractor_version="1", title="Gardens", **more)
    put(con, "page_mentions", version_id=id_, brand_id=HALL, first_pos=1)


def result(con, id_, version, response_id=None, version_id=None, page_id=None, status="done", **more):
    """A result, its job (100 more) and its fields."""
    item_type = "answer" if response_id else "page"
    put(con, "jobs", id=id_ + 100, task=f"analyse_{item_type}", item_key=f"hall:{response_id or page_id}:"
        f"{version_id or 'h'}", version=version, status=status, model="gpt-4.1-mini", input_tokens=900, output_tokens=80,
        cost=0.0125, external_id="batch-1")
    put(con, "analysis_results", id=id_, analysis="hall", version=version, item_type=item_type, response_id=response_id,
        version_id=version_id, job_id=id_ + 100, model="gpt-4.1-mini",
        output=json.dumps({"tone": "warm", "risks": [{"risk": "price", "quote": "dear – é"}], "score": 2}), **more)
    for record, position, field, value in (("", 0, "tone", "warm"), ("risks", 1, "risk", "price"),
                                           ("risks", 1, "quote", "dear – é"), ("", 0, "score", "2")):
        put(con, "analysis_fields", result_id=id_, record=record, position=position, field=field, n=0, value=value)


def failed(con, id_, task, key, version, error="the reply was cut"):
    put(con, "jobs", id=id_, task=task, item_key=key, version=version, status="failed", attempts=3, last_error=error,
        rejected="{", model="gpt-4.1-mini", cost=0.01)


def write_export(folder, change=lambda con: None):
    """The zip. Runs 1 and 3 are weekly, 3 started late for its slot; 2 was started by hand. `change` edits its
    database."""
    path = folder / "old" / "geo.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    configuration(con)
    replies(con)
    pages(con)
    analysed(con)
    change(con)
    con.commit()
    con.close()
    zpath = folder / "export.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.write(path, "geo.db")
    return zpath


def configuration(con):
    put(con, "prompts", id=7, number=1, group_code="A", group_name="Gardens", text="What is the best garden?", branded=0,
        intent="informational", weight=2.5, created_at="2026-11-01 08:00:00")
    put(con, "prompts", id=8, number=2, text="Is Orchard Hall open?", branded=1, active=0)
    for id_, name, kind in ((HALL, "Orchard Hall", "own"), (ROSEWOOD, "Rosewood Gardens", "competitor"),
                            (ASHBY, "Ashby Botanic Park", "competitor")):
        put(con, "brands", id=id_, name=name, kind=kind, patterns=json.dumps([name.lower()]))
    was = {"name": "Ashby Park", "kind": "competitor", "patterns": ["ashby park"]}
    put(con, "config_changes", id=4, at="2026-11-05T10:00:00+00:00", editor="someone", table_name="brands",
        key="Ashby Botanic Park", old=json.dumps(was), new=json.dumps({**was, "name": "Ashby Botanic Park"}))
    put(con, "domain_labels", domain="orchardhall.example", type="official", brand="Orchard Hall", source="app", note="n")
    put(con, "domain_labels", domain="nobody.example", type="reseller", brand="Nobody")
    put(con, "domain_labels", domain="a.eu", type="editorial")
    for key, value in (("actions", {"min_answers": 3}), ("schedule", {"collect_every_days": 7}),
                       ("scheduler", {"enabled": True}), ("main_analysis", "hall")):
        put(con, "settings", key=key, value=json.dumps(value))
    put(con, "annotations", id=2, date="2026-11-04", engine="gemini", text="A new model")
    put(con, "scheduler_state", task="collect", last_started="2026-11-09T17:45:00+00:00")
    # v3 was made last, and v2 is the current one again.
    for version, current, at in (("v1", 0, "2026-11-01 08:00:00"), ("v2", 1, "2026-11-02 08:00:00"),
                                 ("v3", 0, "2026-11-04 08:00:00")):
        put(con, "analyses", name="hall", version=version, is_current=current, config=json.dumps(CFG), created_at=at,
            prompt=f"Read it as {version}.", schema="{}")
    put(con, "prompt_analyses", prompt_id=7, analysis="hall", since="2026-11-01")


FIRST, SECOND, THIRD = "2026-11-02T18:00:00+00:00", "2026-11-05T09:10:00+00:00", "2026-11-09T18:05:00+00:00"


def replies(con):
    put(con, "runs", id=1, run_date="2026-11-02", started_at="2026-11-02T17:45:10+00:00",
        finished_at="2026-11-02T19:00:00+00:00")
    put(con, "runs", id=2, run_date="2026-11-05", started_at="2026-11-05T09:00:00+00:00",
        finished_at="2026-11-05T09:30:00+00:00")
    put(con, "runs", id=3, run_date="2026-11-09", started_at="2026-11-09T17:58:00+00:00")
    raw = gemini(BASE)
    reply(con, 11, 1, "gemini", "done", raw, FIRST, TEXT, request_id="r-11", submitted_at="2026-11-02T17:46:00+00:00")
    reply(con, 12, 1, "chatgpt", "failed", error="HTTP 500", cost=0, attempts=3)
    reply(con, 13, 1, "google_ai_overview", "no_answer", SERP, FIRST)
    reply(con, 14, 1, "gemini", "failed", raw, FIRST, error="parse: KeyError: 'x'", sample_no=2)   # read today
    reply(con, 16, 1, "google_ai_mode", "done", ai_mode("a"), FIRST, "Orchard Hall was open.")   # read otherwise today
    reply(con, 15, 2, "chatgpt", "pending")
    reply(con, 20, 2, "chatgpt", "queued", sample_no=2, attempts=0, cost=None, cost_unit=None)
    reply(con, 17, 3, "google_ai_mode", "done", ai_mode("b"), THIRD, "Orchard Hall is open.")
    reply(con, 18, 3, "gemini", "done", raw, THIRD, TEXT)
    reply(con, 19, 3, "gemini", "done", raw, THIRD, TEXT, sample_no=2)
    put(con, "source_redirects", id=5, response_id=16, url=GOTO + "a", target=MOVED, status="resolved", attempts=1,
        cost=0.001, checked_at=FIRST)
    put(con, "source_redirects", id=6, response_id=17, url=GOTO + "b", attempts=2)


def pages(con):
    fetched = "2026-11-02T18:30:00+00:00"
    # Two texts: the first fetched after the answers of run 1, the second after that and before those of run 3.
    page(con, 41, A.split("?")[0], "a.eu", status="ok", route="direct", http_status=200, current_version_id=62,
         last_fetched="2026-11-20T08:00:00+00:00")
    page_text(con, 61, 41, fetched, "Roses.")
    page_text(con, 62, 41, "2026-11-03T08:00:00+00:00", "Tulips.", published="2026-10-01")
    page(con, 42, B, "b.eu", status="blocked", last_fetched=fetched, next_fetch="2026-11-10T00:00:00+00:00", attempts=2,
         last_error="HTTP 403")
    page(con, 43, PANEL, "panel.eu", status="failed", current_version_id=63, attempts=1, last_error="timeout",
         last_fetched="2026-11-08T08:00:00+00:00", next_fetch="2026-12-01T00:00:00+00:00")   # only listed
    page_text(con, 63, 43, fetched, "Lilies.")
    page(con, 44, MOVED, "ellerton.example", status="alias", alias_of=45, last_fetched=fetched)
    page(con, 45, VISIT, "ellerton.example", status="ok", current_version_id=65)
    page_text(con, 64, 45, fetched, "Ferns.")
    page_text(con, 65, 45, "2026-11-04T08:00:00+00:00", "Mosses.")
    put(con, "domains", domain="a.eu", type="editorial")
    put(con, "domains", domain="b.eu", route="oxylabs", blocked_count=2)
    source = 0
    for reply_id in (11, 14, 18, 19):
        for page_id, role in ((41, "cited"), (42, "cited"), (43, "listed")):
            put(con, "sources", id=(source := source + 1), response_id=reply_id, page_id=page_id, role=role)
    put(con, "sources", id=source + 1, response_id=16, page_id=44, role="cited")
    put(con, "confirmed_false_matches", item_type="answer", item_id=18, brand="Orchard Hall", editor="someone",
        at="2026-11-10T08:00:00+00:00")
    put(con, "confirmed_false_matches", item_type="page", item_id=63, brand="Ashby Park", editor="someone",
        at="2026-11-10T08:00:00+00:00")   # by the name it had
    put(con, "confirmed_false_matches", item_type="page", item_id=63, brand="Nobody", editor="someone",
        at="2026-11-10T09:00:00+00:00")


def analysed(con):
    result(con, 71, "v2", response_id=11)
    result(con, 72, "v1", version_id=61, page_id=41)      # of an earlier version
    result(con, 73, "v2", version_id=63, page_id=43)      # nothing cites it any more
    result(con, 74, "v2", response_id=18, status="queued")   # its only brand is a confirmed false match
    result(con, 75, "v2", response_id=16)                 # made from another text than is read today
    failed(con, 181, "analyse_page", "hall:41:62", "v2")
    failed(con, 182, "analyse_page", "hall:41:62", "v1")
    failed(con, 183, "analyse_page", "hall:41:62", "v3")
    failed(con, 184, "analyse_answer", f"hall:11:{HASH}", "v1")   # it has a result
    failed(con, 187, "analyse_answer", "hall:19:of another text", "v2")
    failed(con, 185, "fetch_page", "42:2026-11-10T00:00:00+00:00", "2", "MemoryError")
    put(con, "jobs", id=186, task="analyse_answer", item_key=f"hall:19:{HASH}", version="v2", status="queued")


@pytest.fixture
def old_export(tmp_path):
    return write_export(tmp_path)


@pytest.fixture(params=DATABASES)
def target(request, tmp_path, monkeypatch):
    """The app's empty database, where load_export.py connects."""
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "new" / "geo.db")
    with database(request.param, config.DB_PATH) as con:
        con.commit()
        yield con


@pytest.fixture
def loaded(old_export, target):
    load_export.load(old_export)
    return target


def rows(con, sql, *params):
    return [tuple(r) for r in con.execute(sql, params)]


def test_the_configuration_is_as_it_was_and_the_pipeline_paused(loaded):
    assert rows(loaded, "SELECT id, number, text, active, intent, weight FROM prompts ORDER BY id") == [
        (7, 1, "What is the best garden?", 1, "informational", 2.5), (8, 2, "Is Orchard Hall open?", 0, None, 1)]
    assert rows(loaded, "SELECT id, name, deleted_at FROM brands ORDER BY id") == [
        (HALL, "Orchard Hall", None), (ROSEWOOD, "Rosewood Gardens", None), (ASHBY, "Ashby Botanic Park", None)]
    assert rows(loaded, "SELECT domain, type, brand_id, source, note FROM domain_labels ORDER BY domain") == [
        ("a.eu", "editorial", None, None, None), ("nobody.example", "reseller", None, None, None),
        ("orchardhall.example", "official", HALL, "app", "n")]
    assert rows(loaded, "SELECT id, date, engine, text FROM annotations") == [(2, "2026-11-04", "gemini", "A new model")]
    assert rows(loaded, "SELECT id, editor, key FROM config_changes") == [(4, "someone", "Ashby Botanic Park")]
    assert config_tables.setting(loaded, "actions") == {"min_answers": 3}
    assert config_tables.setting(loaded, "main_analysis") == "hall"
    assert not config_tables.scheduler_enabled(loaded)
    assert rows(loaded, "SELECT version, current_since FROM analyses ORDER BY version") == [
        ("v1", "2026-11-01T08:00:00.000000+00:00"), ("v2", "2026-11-04T08:00:00.000001+00:00"),
        ("v3", "2026-11-04T08:00:00.000000+00:00")]
    assert rows(loaded, "SELECT version FROM current_analyses") == [("v2",)]
    assert rows(loaded, "SELECT prompt_id, analysis FROM prompt_analyses") == [(7, "hall")]
    assert rows(loaded, "SELECT task FROM scheduler_state") == [("urls",)]


def test_the_collections_keep_their_rhythm(loaded):
    assert rows(loaded, "SELECT id, provider, kind, due_at, started_at FROM collections ORDER BY id") == [
        (1, "oxylabs", "scheduled", "2026-11-02T17:45:10+00:00", "2026-11-02T17:45:10+00:00"),
        (2, "oxylabs", "manual", "2026-11-05T09:00:00+00:00", "2026-11-05T09:00:00+00:00"),
        (3, "oxylabs", "scheduled", "2026-11-09T17:45:00+00:00", "2026-11-09T17:58:00+00:00")]
    assert [r[0] is not None for r in loaded.execute("SELECT ended_at FROM collections ORDER BY id")] == [True] * 3
    assert loaded.execute("SELECT ended_at FROM collections WHERE id = 1").fetchone()[0] == "2026-11-02T19:00:00+00:00"
    last = schedule.last_slots(loaded)["oxylabs"]
    assert schedule.iso(schedule.turn(schedule.rhythm(loaded), last, last).next) == "2026-11-16T17:45:00+00:00"


@pytest.mark.parametrize("change, every, start, kinds", [
    ("DELETE FROM settings WHERE key = 'schedule'", "7 days", "2026-11-09T17:45:00+00:00",
     ["scheduled", "manual", "scheduled"]),
    ("UPDATE settings SET value = '{\"collect_every_days\": 1}' WHERE key = 'schedule'", "1 day",
     "2026-11-09T17:45:00+00:00", ["scheduled"] * 3),
    ("DELETE FROM scheduler_state", "7 days", None, ["manual"] * 3)])
def test_the_schedule_in_its_new_form(tmp_path, target, change, every, start, kinds):
    load_export.load(write_export(tmp_path, lambda con: con.execute(change)))
    assert config_tables.setting(target, "schedule") == {"every": every, "start": start}
    assert [r[0] for r in target.execute("SELECT kind FROM collections ORDER BY id")] == kinds


def runs(con, slot, *runs_, every=7):
    """These runs instead: (id, provider, run_date, started_at), all ended; and the last slot."""
    con.execute("DELETE FROM runs WHERE id > 3")
    con.execute("UPDATE scheduler_state SET last_started = ?", (slot,))
    con.execute("UPDATE settings SET value = ? WHERE key = 'schedule'", (json.dumps({"collect_every_days": every}),))
    for id_, provider, day, at in runs_:
        con.execute("DELETE FROM runs WHERE id = ?", (id_,))
        put(con, "runs", id=id_, provider=provider, run_date=day, started_at=at, finished_at=at)


SLOT, MIDNIGHT = "2026-11-09T17:45:00+00:00", "2026-11-09T00:05:00+00:00"


@pytest.mark.parametrize("slot, every, those, expected", [
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-09", "2026-11-09T17:42:00+00:00")], {3: SLOT}, id="early"),
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-09", "2026-11-09T17:35:00+00:00")], {3: SLOT}, id="as early as can be"),
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-09", "2026-11-09T17:58:00+00:00")], {3: SLOT}, id="late"),
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-11", "2026-11-11T08:00:00+00:00")], {3: SLOT}, id="days late"),
    # Started by hand that morning: the tick found it, started none, and the slot was used.
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-09", "2026-11-09T09:00:00+00:00")], {3: SLOT}, id="by hand"),
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-09", "2026-11-09T09:00:00+00:00"),
                           (4, "oxylabs", "2026-11-11", "2026-11-11T10:00:00+00:00")], {3: SLOT, 4: None},
                 id="by hand, and another by hand later"),
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-09", "2026-11-09T17:42:00+00:00"),
                           (4, "oxylabs", "2026-11-09", "2026-11-09T20:00:00+00:00")], {3: SLOT, 4: None},
                 id="early, and another by hand that day"),
    pytest.param(SLOT, 1, [(3, "oxylabs", "2026-11-09", "2026-11-09T17:42:00+00:00"),
                           (4, "oxylabs", "2026-11-10", "2026-11-10T09:00:00+00:00")], {3: SLOT, 4: None},
                 id="every day, and by hand the next"),
    pytest.param(MIDNIGHT, 7, [(3, "oxylabs", "2026-11-08", "2026-11-08T23:56:00+00:00")], {3: MIDNIGHT}, id="midnight"),
    pytest.param(MIDNIGHT, 7, [(3, "oxylabs", "2026-11-08", "2026-11-08T10:00:00+00:00")], {3: MIDNIGHT},
                 id="midnight, by hand the day before"),
    pytest.param(MIDNIGHT, 7, [(3, "oxylabs", "2026-11-08", "2026-11-08T10:00:00+00:00"),
                               (4, "oxylabs", "2026-11-09", "2026-11-09T00:06:00+00:00")], {3: None, 4: MIDNIGHT},
                 id="midnight, and by hand the day before"),
    pytest.param(SLOT, 7, [(3, "oxylabs", "2026-11-09", "2026-11-09T09:00:00+00:00"),
                           (4, "brightdata", "2026-11-09", "2026-11-09T17:42:00+00:00")], {3: SLOT, 4: SLOT},
                 id="each provider its own")])
def test_the_run_that_used_the_last_slot_stands_for_it(tmp_path, target, slot, every, those, expected):
    load_export.load(write_export(tmp_path, lambda con: runs(con, slot, *those, every=every)))
    now = {r["id"]: (r["kind"], r["due_at"]) for r in target.execute("SELECT * FROM collections WHERE id > 2")}
    started = {id_: at for id_, _, _, at in those}
    assert now == {i: ("scheduled", at) if at else ("manual", started[i]) for i, at in expected.items()}
    last, following = schedule.datetime.fromisoformat(slot), schedule.datetime.fromisoformat(slot) + every * schedule.DAY
    for provider in {p for _, p, _, _ in those}:
        due = [schedule.turns(target, [provider], at)[provider].due for at in (
            last + schedule.SLACK, following - 2 * schedule.SLACK, following)]
        assert due == [None, None, following]


def test_an_earlier_collection_just_before_midnight_is_of_the_next_day(tmp_path, target):
    load_export.load(write_export(tmp_path, lambda con: runs(
        con, MIDNIGHT, (1, "oxylabs", "2026-11-01", "2026-11-01T23:56:00+00:00"),
        (3, "oxylabs", "2026-11-08", "2026-11-08T23:56:00+00:00"))))
    assert rows(target, "SELECT id, kind, due_at FROM collections WHERE id < 3 ORDER BY id") == [
        (1, "scheduled", "2026-11-01T23:56:00+00:00"), (2, "manual", "2026-11-05T09:00:00+00:00")]


def test_the_replies_are_kept_and_read_again(loaded):
    states = {r["id"]: (r["status"], r["error"]) for r in loaded.execute("SELECT * FROM replies")}
    assert states == {**{i: ("read", None) for i in (11, 13, 14, 16, 17, 18, 19)}, 12: ("failed", "HTTP 500"),
                      15: ("failed", "unfinished in the export"), 20: ("failed", "unfinished in the export")}
    row = loaded.execute("SELECT * FROM replies WHERE id = 11").fetchone()
    assert bytes(row["raw_json"]) == zipped(gemini(BASE))
    assert [row[k] for k in ("collection_id", "prompt_id", "engine", "request_id", "submitted_at", "received_at", "cost",
                             "cost_unit", "attempts")] == [
        1, 7, "gemini", "r-11", "2026-11-02T17:46:00+00:00", FIRST, 0.5, "USD", 1]
    assert rows(loaded, "SELECT reply_id, has_answer FROM current_answers ORDER BY reply_id") == [
        (11, 1), (13, 0), (14, 1), (16, 1), (17, 1), (18, 1), (19, 1)]
    assert loaded.execute("SELECT COUNT(*) FROM answer_light").fetchone()[0] == 7
    assert loaded.execute("SELECT COUNT(*) FROM coverage").fetchone()[0]
    if not db.is_postgres():
        assert loaded.execute("SELECT COUNT(*) FROM answers_fts WHERE answers_fts MATCH 'rosewood'").fetchone()[0] == 4


def test_the_redirects_keep_their_targets_and_none_is_looked_up(loaded):
    assert rows(loaded, "SELECT id, reply_id, url, target, status, attempts, error, cost FROM reply_redirects "
                        "ORDER BY id") == [
        (5, 16, GOTO + "a", MOVED, "resolved", 1, None, 0.001),
        (6, 17, GOTO + "b", None, "given_up", 2, "unfinished in the export", 0)]
    cited = "SELECT s.page_id FROM sources s JOIN current_answers a ON a.answer_id = s.answer_id WHERE a.reply_id = ?"
    assert rows(loaded, cited, 16) == [(44,)] and rows(loaded, cited, 17) == []


def test_a_redirect_the_old_release_never_saw_is_given_up_too(tmp_path, target, capsys):
    load_export.load(write_export(tmp_path, lambda con: con.execute(
        "UPDATE responses SET raw_json = ? WHERE id = 17", (zipped(ai_mode("c")),))))
    assert rows(target, "SELECT url, status FROM reply_redirects WHERE reply_id = 17 ORDER BY id") == [
        (GOTO + "b", "given_up"), (GOTO + "c", "given_up")]
    assert "Reply 17 is read without 1 links" in capsys.readouterr().out


def test_the_pages_keep_their_texts_and_their_state(loaded):
    late, again = "2026-11-02T18:30:00+00:00", "2026-11-04T08:00:00+00:00"
    assert rows(loaded, "SELECT id, status, last_fetched, checked_at, next_fetch, attempts, last_error, current_text_id, "
                        "alias_of FROM pages ORDER BY id") == [
        (41, "ok", "2026-11-20T08:00:00+00:00", "2026-11-20T08:00:00+00:00", None, 0, None, 62, None),
        (42, "blocked", late, None, "2026-11-10T00:00:00+00:00", 2, "HTTP 403", None, None),
        (43, "failed", "2026-11-08T08:00:00+00:00", late, "2026-12-01T00:00:00+00:00", 1, "timeout", 63, None),
        (44, "alias", late, None, None, 0, None, None, 45), (45, "ok", again, again, None, 0, None, 65, None)]
    texts = {r["id"]: r for r in loaded.execute("SELECT * FROM page_texts")}
    assert texts.keys() == {61, 62, 63, 64, 65}
    assert bytes(texts[62]["html_gz"]) == zipped("<p>Tulips.</p>") and texts[62]["text_md"].endswith("Tulips.")
    assert (texts[62]["page_id"], texts[62]["published"], texts[62]["fetched_at"], texts[62]["extractor_version"]) == (
        41, "2026-10-01", "2026-11-03T08:00:00+00:00", "1")
    assert rows(loaded, "SELECT domain, route, blocked_count FROM domains") == [("b.eu", "oxylabs", 2)]


def test_a_citation_has_the_first_text_fetched_after_its_answer_else_the_last_before(loaded):
    assert rows(loaded, "SELECT a.reply_id, s.page_id, l.text_id FROM source_light l JOIN sources s ON s.id = l.source_id "
                        "JOIN current_answers a ON a.answer_id = s.answer_id WHERE s.page_id <> 43 ORDER BY 1, 2") == [
        (11, 41, 61), (11, 42, None), (14, 41, 61), (14, 42, None), (16, 44, 64),   # of 45, which 44 is an address of
        (18, 41, 62), (18, 42, None), (19, 41, 62), (19, 42, None)]
    assert loaded.execute("SELECT COUNT(*) FROM source_light WHERE page_type = 'unknown' AND text_id IS NOT NULL"
                          ).fetchone()[0] == 0


def test_confirmed_false_matches_stay_out_of_the_record(loaded, capsys):
    assert rows(loaded, "SELECT reply_id, text_id, brand_id, editor, at FROM false_matches ORDER BY at, text_id") in (
        [(18, None, HALL, "someone", "2026-11-10T08:00:00+00:00"), (None, 63, ASHBY, "someone",
                                                                    "2026-11-10T08:00:00+00:00")],
        [(None, 63, ASHBY, "someone", "2026-11-10T08:00:00+00:00"), (18, None, HALL, "someone",
                                                                     "2026-11-10T08:00:00+00:00")])
    named = "SELECT m.brand_id FROM mentions m JOIN current_answers a ON a.answer_id = m.answer_id WHERE a.reply_id = ?"
    assert rows(loaded, named, 18) == [(ROSEWOOD,)] and len(rows(loaded, named, 19)) == 2


def marks_of(con):
    """{(reply or None, text or None): the mark and what it has}."""
    return {(r["reply_id"], r["text_id"]): r for r in con.execute(
        "SELECT m.*, a.reply_id, s.state, s.reason, o.id AS result, o.out_of_step FROM marks m "
        "JOIN mark_states s ON s.mark_id = m.id LEFT JOIN answers a ON a.id = m.answer_id "
        "LEFT JOIN outputs o ON o.mark_id = m.id")}


def test_each_result_is_on_its_record_in_the_version_it_has(loaded):
    marks = marks_of(loaded)
    assert {k: (m["result"], m["wanted_version"], m["needed"], m["out_of_step"], m["collection_id"], m["state"])
            for k, m in marks.items() if m["result"]} == {
        (11, None): (71, "v2", 1, 0, 1, "done"),
        (None, 61): (72, "v1", 1, 0, 1, "done"),
        (None, 63): (73, "v2", 0, 0, 0, "not needed"),
        (18, None): (74, "v2", 0, 1, 3, "not needed"),
        (16, None): (75, "v2", 1, 1, 1, "done")}
    o = loaded.execute("SELECT o.*, j.item_key, j.version AS job_version, j.status, j.cost, j.input_tokens, "
                       "j.external_id, j.created_at AS queued FROM outputs o JOIN jobs j ON j.id = o.job_id "
                       "WHERE o.id = 72").fetchone()
    assert [o[k] for k in ("version", "job_version", "light_version", "job_id", "model", "created_at", "status", "cost",
                           "input_tokens", "external_id", "queued")] == [
        "v1", "v1", "before the run model", 172, "gpt-4.1-mini", "2026-11-03 09:05:00", "done", 0.0125, 900, "batch-1",
        "2026-11-03 09:00:00"]
    assert o["item_key"] == str(marks[None, 61]["id"])
    assert rows(loaded, "SELECT status FROM jobs WHERE id = 174") == [("done",)]   # it was queued, and has its result
    assert rows(loaded, "SELECT rules, config FROM light_versions WHERE version = 'before the run model'") == [(None, None)]
    assert sorted(rows(loaded, "SELECT record, position, field, n, value FROM analysis_fields WHERE output_id = 71")) == [
        ("", 0, "score", 0, "2"), ("", 0, "tone", 0, "warm"), ("risks", 1, "quote", 0, "dear – é"),
        ("risks", 1, "risk", 0, "price")]


def test_a_failed_job_without_a_result_marks_its_record_failed(old_export, target, capsys):
    load_export.load(old_export)
    m = marks_of(target)[None, 62]
    assert (m["state"], m["reason"], m["wanted_version"], m["needed"], m["collection_id"], m["waits"]) == (
        "failed", "the reply was cut", "v2", 1, 3, 0)
    assert rows(target, "SELECT id, task, status, attempts, cost FROM jobs WHERE status = 'failed' ORDER BY id") == [
        (181, "analyse_page", "failed", 3, 0.01), (185, "fetch_page", "failed", 3, 0.01)]
    out = capsys.readouterr().out
    assert "Failed LLM job 182 (hall v1, page 62) stays in the export: its record has a later one." in out
    assert "Failed LLM job 183 (hall v3, page 62) stays in the export: its record has a later one." in out
    assert "Failed LLM job 184 (hall v1, answer 11) stays in the export: its record has a result of another version." in out
    assert "Failed LLM job 187 (hall v2, answer 19) stays in the export: the text it was about isn't there any more." in out


def test_what_was_never_analysed_waits_for_an_ok(loaded, monkeypatch):
    monkeypatch.setitem(config.LLM_PRICES, "gpt-4.1-mini", {"input": 1, "output": 1})
    (r,) = redo_requests.open_requests(loaded)
    assert (r["waits"], r["state"], r["cost"]) == (4, "waiting for OK", pytest.approx(4 * 0.0125))
    waiting = {k: (m["request_id"], m["waits"], m["wanted_version"], m["needed"], m["collection_id"])
               for k, m in marks_of(loaded).items() if m["state"] == "waiting for OK"}
    assert waiting == {(14, None): (r["id"], 1, "v2", 1, 1), (17, None): (r["id"], 1, "v2", 1, 3),
                       (19, None): (r["id"], 1, "v2", 1, 3), (None, 64): (r["id"], 1, "v2", 1, 1)}
    row = loaded.execute("SELECT * FROM redo_requests").fetchone()
    assert (row["kind"], row["analysis"], row["version"], row["editor"], row["step"], row["approved_at"]) == (
        "llm", "hall", "v2", "load_export", None, None)
    loaded.commit()
    assert redo_requests.approve(loaded, "someone", r["id"]) == 4
    assert jobqueue.sweep(loaded, "analyse_answer", dry_run=True) == 3


@pytest.mark.parametrize("days", [None, 30])
def test_nothing_starts_by_itself(loaded, monkeypatch, days):
    monkeypatch.setitem(config.SCRAPER, "refetch_days", days)
    assert {t: jobqueue.sweep(loaded, t, dry_run=True) for t in ("analyse_answer", "analyse_page")} == {
        "analyse_answer": 0, "analyse_page": 0}
    assert load_export.light.without_text(loaded) == []
    assert [r["id"] for r in load_export.fetch_page.scrape_list(loaded)] == [42]   # as in the old database, ...
    assert jobqueue.sweep(loaded, "fetch_page", dry_run=True) == 0                 # ... where that fetch had crashed


def test_new_rows_go_on_after_the_ones_loaded(loaded):
    for table in db.TABLES:
        cols = [c[0] for c in loaded.execute(f"SELECT * FROM {table} LIMIT 0").description]
        last = loaded.execute(f"SELECT MAX(id) FROM {table}").fetchone()[0] if "id" in cols else None
        if last and db.is_postgres():
            assert loaded.execute(f"SELECT nextval(pg_get_serial_sequence('{table}', 'id'))").fetchone()[0] == last + 1
    assert loaded.execute("INSERT INTO collections (provider, due_at, kind, started_at) VALUES ('oxylabs', 'x', 'manual', "
                          "'x') RETURNING id").fetchone()[0] == (5 if db.is_postgres() else 4)


def test_what_differs_and_what_is_left_out_is_told(old_export, target, capsys):
    load_export.load(old_export)
    out = capsys.readouterr().out
    assert "answers with another text (replies): 2 ([14, 16])." in out
    assert "answers with other sources (replies): " in out
    assert "answers naming other brands (replies): " in out
    assert "page texts naming other brands (texts): 0." in out
    assert "Replies of collection 2 still queued or pending in the export, loaded as failed: 2." in out
    assert "1 answers of hall (not cited any more, or without the brands it is about). The old release counted 1 of them " \
           "in its figures (results [74])." in out
    assert "1 page texts of hall (not cited any more, or without the brands it is about). The old release counted 0 of " \
           "them in its figures." in out
    assert "Collection 3 (oxylabs) stands for 2026-11-09T17:45:00+00:00; it started 2026-11-09T17:58:00+00:00." in out


# ---- Refused, interrupted, or not what the export holds --------------------------------------------------------------

def empty(con):
    con.rollback()
    return not any(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in db.TABLES)


@pytest.mark.parametrize("table", ["prompts", "replies", "marks", "analysis_fields"])
def test_an_interrupted_load_leaves_the_database_empty_and_can_be_run_again(old_export, target, monkeypatch, table):
    take = load_export._take

    def interrupted(old, new, into, sql):
        take(old, new, into, sql)
        if into == table and "SELECT id, run_id" not in sql and new.execute(f"SELECT COUNT(*) FROM {into}").fetchone()[0]:
            raise KeyboardInterrupt
    monkeypatch.setattr(load_export, "_take", interrupted)
    monkeypatch.setattr(load_export, "build", with_the_real(take, load_export.build))
    with pytest.raises(KeyboardInterrupt):
        load_export.load(old_export)
    assert empty(target)
    monkeypatch.setattr(load_export, "_take", take)
    target.commit()
    load_export.load(old_export)
    assert target.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 10


def with_the_real(take, build):
    """build() is not what is interrupted: only what is written to the app's database is."""
    def run(old, new, notes):
        interrupted, load_export._take = load_export._take, take
        try:
            build(old, new, notes)
        finally:
            load_export._take = interrupted
    return run


@pytest.mark.parametrize("change, said", [
    ("UPDATE prompts SET weight = 3 WHERE id = 7", "prompts"),
    ("UPDATE domain_labels SET brand_id = NULL", "domain labels"),
    ("DELETE FROM config_changes", "change log"),
    ("UPDATE analyses SET current_since = '2027' WHERE version = 'v3'", "versions of analyses"),
    ("UPDATE collections SET started_at = '2026-11-03T00:00:00+00:00' WHERE id = 1", "collections, and when they started"),
    ("UPDATE collections SET ended_at = '2026-11-03T00:00:00+00:00' WHERE id = 1", "collections that ended"),
    ("UPDATE collections SET ended_at = NULL WHERE id = 3", "collections are under way"),
    ("UPDATE collections SET due_at = started_at WHERE id = 3", "due for oxylabs: nothing, but 2026-11-16"),
    ("UPDATE collections SET kind = 'manual' WHERE id = 3", "due for oxylabs: 2026-11-09.*, but nothing"),
    ("UPDATE settings SET value = '{\"every\": \"6 days\", \"start\": \"2026-11-09T17:45:00+00:00\"}' "
     "WHERE key = 'schedule'", "due for oxylabs: 2026-11-15.*, but nothing"),
    ("UPDATE settings SET value = '{\"every\": \"8 days\", \"start\": \"2026-11-09T17:45:00+00:00\"}' "
     "WHERE key = 'schedule'", "due for oxylabs: nothing, but 2026-11-16"),
    ("UPDATE replies SET cost = 1 WHERE id = 11", "replies"),
    ("UPDATE replies SET raw_json = (SELECT raw_json FROM replies WHERE id = 13) WHERE id = 11", "raw replies"),
    ("UPDATE replies SET error = 'x' WHERE id = 12", "how each reply ended"),
    ("UPDATE replies SET status = 'failed' WHERE id = 13", "how each reply ended"),
    ("UPDATE replies SET received_at = NULL WHERE id = 11", "how each reply ended"),
    ("UPDATE replies SET answer_id = NULL WHERE id = 19", "replies read"),
    ("UPDATE reply_redirects SET target = NULL", "redirects"),
    ("UPDATE pages SET next_fetch = NULL", "pages, and when"),
    ("UPDATE pages SET last_fetched = checked_at WHERE id = 43", "pages, and when"),
    ("UPDATE pages SET checked_at = last_fetched WHERE id = 43", "pages, and when"),
    ("UPDATE page_texts SET text_md = 'x' WHERE id = 64", "page texts"),
    ("UPDATE page_texts SET html_gz = NULL WHERE id = 61", "stored pages"),
    ("DELETE FROM domains", "domains"),
    ("UPDATE outputs SET output = '{}' WHERE id = 71", "LLM results"),
    ("UPDATE analysis_fields SET value = 'x' WHERE output_id = 71 AND field = 'tone'", "fields of the LLM results"),
    ("UPDATE jobs SET status = 'done' WHERE id = 181", "LLM jobs that failed"),
    ("UPDATE jobs SET last_error = 'x' WHERE id = 181", "failed jobs, with their errors"),
    ("UPDATE jobs SET rejected = NULL WHERE id = 181", "failed jobs, with their errors"),
    ("DELETE FROM jobs WHERE id = 185", "failed jobs, with their errors"),
    ("DELETE FROM false_matches", "confirmed false matches"),
    ("UPDATE settings SET value = '{\"enabled\": true}' WHERE key = 'scheduler'", "isn't paused"),
    ("UPDATE marks SET waits = 0", "LLM analyses are due"),
    ("UPDATE jobs SET status = 'queued' WHERE id = 185", "jobs are open"),
    ("UPDATE reply_redirects SET status = 'pending'", "still to be asked for"),
    ("UPDATE source_light SET text_id = NULL", "a text that one of their citations lacks"),
    ("UPDATE source_light SET text_id = 61 WHERE text_id = 62", "2 citations have another text"),
    ("UPDATE source_light SET text_id = 62 WHERE text_id = 61", "2 citations have another text"),
    ("DELETE FROM source_light WHERE text_id IS NULL", "4 citations have another text"),
    ("UPDATE sources SET role = 'cited'", "weren't due in the old database"),   # page 43 was only listed
    ("UPDATE pages SET next_fetch = '2026-11-01' WHERE id = 45", "weren't due in the old database"),
])
def test_what_the_loaded_database_holds_is_compared_with_the_export(old_export, target, monkeypatch, change, said):
    build = load_export.build
    monkeypatch.setattr(load_export, "build", lambda old, new, notes: (build(old, new, notes), new.execute(change)))
    with pytest.raises(SystemExit, match=f"(?s)NOT LOADED.*{said}"):
        load_export.load(old_export)
    assert empty(target)


@pytest.mark.parametrize("change, table", [
    ("UPDATE collections SET kind = 'manual' WHERE id = 1", "collections"),
    ("UPDATE marks SET needed = 1 WHERE needed = 0", "marks"),
    ("UPDATE marks SET collection_id = 2 WHERE text_id = 61", "marks"),
    ("DELETE FROM marks WHERE waits = 1 AND text_id = 64", "marks"),
    ("UPDATE outputs SET out_of_step = 0", "outputs"),
    ("UPDATE outputs SET input_hash = 'x' WHERE id = 71", "outputs"),
    ("UPDATE answers SET answer_md = answer_md || ' ' WHERE reply_id = 11", "answers"),
    ("UPDATE page_mentions SET snippet = NULL WHERE text_id = 61", "page_mentions"),
    ("UPDATE jobs SET cost = 0.013 WHERE id = 171", "jobs")])
def test_every_table_must_hold_what_was_written_to_it(old_export, target, monkeypatch, change, table):
    write = load_export.write
    monkeypatch.setattr(load_export, "write", lambda new, con: (write(new, con), con.execute(change)))
    with pytest.raises(SystemExit, match=f"(?s)NOT LOADED.*the table {table} doesn't hold what was written to it"):
        load_export.load(old_export)
    assert empty(target)


@pytest.mark.parametrize("change, said", [
    ("UPDATE analysis_results SET response_id = 12 WHERE id = 71", r"Result 71 \(hall v2, answer 12\) finds no answer"),
    ("UPDATE analysis_results SET version = 'v9' WHERE id = 72", r"Result 72 \(hall v9, page 61\) finds no definition"),
    ("DELETE FROM jobs WHERE id = 173", "Result 73 .* finds no job")])
def test_a_result_without_its_record_is_named_and_nothing_loaded(tmp_path, target, change, said):
    with pytest.raises(SystemExit, match=f"(?s)NOT LOADED.*{said}"):
        load_export.load(write_export(tmp_path, lambda con: con.execute(change)))
    assert empty(target)


def test_a_reply_nobody_can_read_any_more_is_named(tmp_path, target, capsys):
    with pytest.raises(SystemExit, match="NOT LOADED.*\n- replies read"):
        load_export.load(write_export(tmp_path, lambda con: con.execute(
            "UPDATE responses SET raw_json = ? WHERE id = 19", (zipped({"results": []}),))))
    assert "Reply 19 can't be read" in capsys.readouterr().out and empty(target)


def test_only_into_an_empty_database(old_export, target, capsys):
    load_export.load(old_export)
    with pytest.raises(SystemExit, match="is not empty: it has rows in prompts.*make a new one"):
        load_export.load(old_export)


def test_a_database_that_a_service_filled_meanwhile_is_refused(old_export, target, monkeypatch):
    build = load_export.build

    def meanwhile(old, new, notes):
        build(old, new, notes)
        db.seed(target)
    monkeypatch.setattr(load_export, "build", meanwhile)
    with pytest.raises(SystemExit, match="is not empty"):
        load_export.load(old_export)
    assert target.execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 0


def test_only_an_export_of_the_last_release_with_the_former_tables(tmp_path, target):
    con = db.connect(tmp_path / "today.db")
    con.close()
    with zipfile.ZipFile(tmp_path / "today.zip", "w") as z:
        z.write(tmp_path / "today.db", "geo.db")
    with pytest.raises(SystemExit, match="export.py restore"):
        load_export.load(tmp_path / "today.zip")
    for change in ("DROP TABLE analysis_results", "ALTER TABLE sources DROP COLUMN marked"):
        with pytest.raises(SystemExit, match="wasn't made by release 0.11"):
            load_export.load(write_export(tmp_path, lambda con, change=change: con.execute(change)))
    with zipfile.ZipFile(tmp_path / "logs.zip", "w") as z:
        z.writestr("logs/x.log", "x")
    with pytest.raises(SystemExit, match="has no geo.db"):
        load_export.load(tmp_path / "logs.zip")
    assert empty(target)
