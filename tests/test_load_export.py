"""scripts/load_export.py: an export of an earlier release, written here by hand, loaded into an empty database: what each
old row becomes, and what is refused. Run with:  .venv/bin/pytest"""
import gzip
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest

import config
from conftest import DATABASES, database
from storage import db
from test_extract import BASE, gemini

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))
import load_export  # noqa: E402

GOTO = "https://www.google.com/goto?url="
AI_MODE = {"results": [{"json": {"response_text": "Orchard Hall is open.", "links": [], "citations": [
    {"text": "Orchard Hall is open.", "urls": [GOTO + "a"]}]}}]}
SERP = {"results": [{"json": {"results": {"organic": [{"pos": 1, "url": "https://b.eu/guide", "title": "Guide"}]}}}]}

# The oldest schema an export can have, with a `citations` table and no attempts or costs.
OLD_SCHEMA = """
CREATE TABLE prompts (id INTEGER PRIMARY KEY, number INTEGER UNIQUE, group_code TEXT, group_name TEXT,
    text TEXT NOT NULL UNIQUE, external_id TEXT, branded INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE runs (id INTEGER PRIMARY KEY, run_date TEXT NOT NULL, provider TEXT NOT NULL DEFAULT 'oxylabs',
    started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL DEFAULT 'running',
    n_jobs INTEGER NOT NULL DEFAULT 0, n_failed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE responses (id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, prompt_id INTEGER NOT NULL,
    engine TEXT NOT NULL, location TEXT NOT NULL, sample_no INTEGER NOT NULL DEFAULT 1, request_id TEXT,
    status TEXT NOT NULL DEFAULT 'queued', submitted_at TEXT, completed_at TEXT, error TEXT, model TEXT,
    answer_md TEXT, answer_text TEXT, raw_json BLOB);
CREATE TABLE citations (response_id INTEGER NOT NULL, source_type TEXT NOT NULL, rank INTEGER NOT NULL,
    url TEXT NOT NULL, domain TEXT NOT NULL, title TEXT, PRIMARY KEY (response_id, source_type, rank));
"""
# What later releases added.
REDIRECTS = """
ALTER TABLE responses ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1;
ALTER TABLE responses ADD COLUMN cost REAL;
ALTER TABLE responses ADD COLUMN cost_unit TEXT;
CREATE TABLE source_redirects (id INTEGER PRIMARY KEY, response_id INTEGER NOT NULL, url TEXT NOT NULL, target TEXT,
    status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
    cost REAL NOT NULL DEFAULT 0, checked_at TEXT, UNIQUE (response_id, url));
"""
GZIPPED = gzip.compress(json.dumps(SERP).encode(), mtime=7)   # as stored: its bytes must not change


def write_export(tmp_path, later=False):
    """The zip: prompt 7, run 3 and its responses, 11 to 16; with `later`, a resolved redirect too."""
    path = tmp_path / "old" / "geo.db"
    path.parent.mkdir()
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA + (REDIRECTS if later else ""))
    con.execute("INSERT INTO prompts (id, number, text, branded) VALUES (7, 1, 'What is the best garden?', 0)")
    con.execute("INSERT INTO runs (id, run_date, provider, started_at, finished_at, status) VALUES "
                "(3, '2026-10-22', 'oxylabs', '2026-10-22T06:00:00+00:00', '2026-10-22T07:00:00+00:00', 'partial')")
    con.executemany(
        "INSERT INTO responses (id, run_id, prompt_id, engine, location, sample_no, status, error, completed_at, raw_json) "
        "VALUES (?, 3, 7, ?, 'US', ?, ?, ?, '2026-10-22T06:30:00+00:00', ?)", [
            (11, "gemini", 1, "done", None, json.dumps(gemini(BASE))),              # plain text
            (12, "chatgpt", 1, "failed", "HTTP 500", None),
            (13, "google_ai_overview", 1, "no_answer", None, GZIPPED),
            (14, "gemini", 2, "failed", "parse: KeyError: 'x'", json.dumps(gemini(BASE)).encode()),   # plain bytes
            (15, "chatgpt", 2, "pending", None, None),
            (16, "google_ai_mode", 1, "done", None, json.dumps(AI_MODE))])
    con.execute("INSERT INTO citations VALUES (11, 'citation', 1, 'https://b.eu/guide', 'b.eu', 'Guide')")
    if later:
        con.execute("UPDATE responses SET cost = 0.5, cost_unit = 'USD', attempts = 2 WHERE id = 16")
        con.execute("INSERT INTO source_redirects (id, response_id, url, target, status) VALUES "
                    "(5, 16, ?, 'https://ellerton.example/visit', 'resolved')", (GOTO + "a",))
    con.commit()
    con.close()
    zpath = tmp_path / "export.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.write(path, "geo.db")
    return zpath


@pytest.fixture
def old_export(tmp_path):
    return write_export(tmp_path)


@pytest.fixture(params=DATABASES)
def target(request, tmp_path, monkeypatch):
    """The app's empty database, where load_export.py connects."""
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "new" / "geo.db")
    with database(request.param, config.DB_PATH) as con:
        yield con


def test_every_old_row_becomes_what_it_is_today(tmp_path, target):
    counts = load_export.load(write_export(tmp_path, later=True))
    assert counts == {"prompts": 1, "collections": 1, "replies": 6, "reply_redirects": 1, "read": 4}
    (c,) = target.execute("SELECT id, provider, kind, due_at, started_at, ended_at FROM collections").fetchall()
    assert tuple(c) == (3, "oxylabs", "scheduled", "2026-10-22T06:00:00+00:00", "2026-10-22T06:00:00+00:00",
                        "2026-10-22T07:00:00+00:00")
    rows = {r["id"]: r for r in target.execute("SELECT * FROM replies")}
    assert {i: (r["status"], r["error"]) for i, r in rows.items()} == {
        11: ("read", None), 12: ("failed", "HTTP 500"), 13: ("read", None), 14: ("read", None),
        15: ("failed", "unfinished in the export"), 16: ("read", None)}
    assert {(r["collection_id"], r["prompt_id"]) for r in rows.values()} == {(3, 7)}
    assert rows[11]["received_at"] == "2026-10-22T06:30:00+00:00" and rows[12]["received_at"] is None
    assert (rows[16]["cost"], rows[16]["cost_unit"], rows[16]["attempts"]) == (0.5, "USD", 2)
    assert bytes(rows[13]["raw_json"]) == GZIPPED
    for i in (11, 14):   # stored as today
        assert json.loads(gzip.decompress(rows[i]["raw_json"])) == gemini(BASE)
    answers = {r["reply_id"]: r for r in target.execute("SELECT * FROM current_answers")}
    assert {i: r["has_answer"] for i, r in answers.items()} == {11: 1, 13: 0, 14: 1, 16: 1}
    pages = target.execute("SELECT url FROM sources WHERE answer_id = ?", (answers[16]["answer_id"],)).fetchall()
    assert [p[0] for p in pages] == ["https://ellerton.example/visit"]
    assert target.execute("SELECT COUNT(*) FROM mentions WHERE answer_id = ?",
                          (answers[11]["answer_id"],)).fetchone()[0]
    # New rows go on after the ones loaded.
    assert target.execute("INSERT INTO collections (provider, due_at, kind, started_at) VALUES ('oxylabs', 'x', 'manual', "
                          "'x') RETURNING id").fetchone()[0] == 4


def test_a_reply_whose_redirects_the_export_lacks_waits_for_them(old_export, target):
    counts = load_export.load(old_export)
    assert (counts["read"], counts["waiting"]) == (3, 1) and "reply_redirects" not in counts
    assert tuple(target.execute("SELECT reply_id, status FROM reply_redirects").fetchone()) == (16, "pending")


def test_an_export_of_the_release_before(tmp_path, target):
    """Its replies are in `replies` already, and `confirmed_false_matches` says it is not today's."""
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE prompts (id INTEGER PRIMARY KEY, number INTEGER, text TEXT NOT NULL UNIQUE, branded INTEGER NOT NULL);
        CREATE TABLE collections (id INTEGER PRIMARY KEY, provider TEXT NOT NULL, due_at TEXT NOT NULL, kind TEXT NOT NULL,
            started_at TEXT NOT NULL, ended_at TEXT);
        CREATE TABLE replies (id INTEGER PRIMARY KEY, collection_id INTEGER NOT NULL, prompt_id INTEGER NOT NULL,
            engine TEXT NOT NULL, location TEXT NOT NULL, sample_no INTEGER NOT NULL DEFAULT 1, status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 1, error TEXT, answer_id INTEGER, raw_json BLOB);
        CREATE TABLE confirmed_false_matches (item_type TEXT, item_id INTEGER, brand TEXT, editor TEXT, at TEXT);
        INSERT INTO prompts VALUES (7, 1, 'What is the best garden?', 0);
        INSERT INTO collections VALUES (3, 'oxylabs', '2026-12-01', 'scheduled', '2026-12-01', '2026-12-01');
        INSERT INTO confirmed_false_matches VALUES ('answer', 90, 'X', 'someone', '2026-12-02');
    """)
    con.executemany("INSERT INTO replies (id, collection_id, prompt_id, engine, location, status, error, answer_id, "
                    "raw_json) VALUES (?, 3, 7, ?, 'US', ?, ?, ?, ?)", [
                        (11, "gemini", "read", None, 90, gzip.compress(json.dumps(gemini(BASE)).encode())),
                        (12, "chatgpt", "failed", "HTTP 500", None, None)])
    con.commit()
    con.close()
    with zipfile.ZipFile(tmp_path / "old.zip", "w") as z:
        z.write(path, "geo.db")
    assert load_export.load(tmp_path / "old.zip") == {"prompts": 1, "collections": 1, "replies": 2, "read": 1}
    assert {r["id"]: r["status"] for r in target.execute("SELECT id, status FROM replies")} == {11: "read", 12: "failed"}
    assert target.execute("SELECT COUNT(*) FROM answer_light").fetchone()[0] == 1


def test_only_an_older_export_and_only_into_an_empty_database(old_export, target, tmp_path):
    load_export.load(old_export)
    with pytest.raises(SystemExit, match="already has rows"):
        load_export.load(old_export)
    today = tmp_path / "today.zip"
    con = db.connect(tmp_path / "today.db")
    con.close()
    with zipfile.ZipFile(today, "w") as z:
        z.write(tmp_path / "today.db", "geo.db")
    with pytest.raises(SystemExit, match="export.py restore"):
        load_export.load(today)
