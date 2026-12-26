"""export.py replay: an export of any age (here the schema before versioned extraction) loads into an empty database and is extracted
with today's parsers. Run with:  .venv/bin/pytest"""
import gzip
import json
import sqlite3
import zipfile

import pytest

import builders
import config
from storage import db, export as storage_export
import export
from test_extract import BASE, gemini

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


@pytest.fixture
def old_export(tmp_path):
    """A zip of an old export: the schema from before versioned extraction (a `citations` table), raw_json
    as plain JSON text."""
    path = tmp_path / "old" / "geo.db"
    path.parent.mkdir()
    con = sqlite3.connect(path)
    con.executescript(OLD_SCHEMA)
    con.execute("INSERT INTO prompts (id, number, text, branded) VALUES (7, 1, 'What is the best garden?', 0)")
    con.execute("INSERT INTO runs (id, run_date, provider, started_at, status) "
                "VALUES (3, '2026-10-22', 'oxylabs', '2026-10-22T00:00:00', 'done')")
    con.execute("INSERT INTO responses (id, run_id, prompt_id, engine, location, request_id, status, raw_json) "
                "VALUES (11, 3, 7, 'gemini', 'US', 'job-1', 'done', ?)", (json.dumps(gemini(BASE)),))
    con.execute("INSERT INTO responses (id, run_id, prompt_id, engine, location, request_id, status, error) "
                "VALUES (12, 3, 7, 'chatgpt', 'US', 'job-2', 'failed', 'HTTP 500')")
    con.execute("INSERT INTO citations VALUES (11, 'citation', 1, 'https://b.eu/guide', 'b.eu', 'Guide')")
    con.commit()
    con.close()
    zpath = tmp_path / "export.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.write(path, "geo.db")
    return zpath


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", "")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "new" / "geo.db")
    return config.DB_PATH


def test_replay_extracts_old_export(old_export, target):
    counts = export.replay(old_export)
    assert counts == {"prompts": 1, "runs": 1, "responses": 2}
    con = db.connect()
    r = {x["id"]: x for x in con.execute("SELECT id, run_id, prompt_id, request_id, status, extractor_version "
                                         "FROM responses")}
    assert r[11]["run_id"] == 3 and r[11]["prompt_id"] == 7      # ids kept
    assert r[11]["status"] == "done" and r[11]["extractor_version"]
    assert r[12]["status"] == "failed"
    n = con.execute("SELECT role, COUNT(*) FROM sources WHERE response_id = 11 GROUP BY 1").fetchall()
    assert dict(map(tuple, n)) == {"cited": 2, "listed": 1}       # A (2 URL variants) and B; the panel page
    assert con.execute("SELECT COUNT(*) FROM mentions WHERE response_id = 11").fetchone()[0] >= 1


def test_replay_refuses_a_database_with_data(old_export, target):
    export.replay(old_export)
    with pytest.raises(SystemExit):
        export.replay(old_export)


def test_restore_refuses_an_older_export_before_touching_the_database(old_export, target, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    con = db.connect()
    db.seed(con)
    con.commit()
    con.close()
    before = target.read_bytes()
    with pytest.raises(SystemExit, match="Nothing was changed.*replay"):
        export.restore(old_export)
    assert target.read_bytes() == before
    assert not (tmp_path / "data").exists()


def test_restore_replaces_the_database_and_keeps_the_former_one(target, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    con = db.connect()
    db.seed(con)
    builders.answer(con, builders.run(con), 1, "gemini", raw_json=gzip.compress(json.dumps(gemini(BASE)).encode()))
    con.commit()
    con.close()
    zpath = tmp_path / "current.zip"
    zpath.write_bytes(storage_export.build_export())
    con = db.connect()
    con.execute("DELETE FROM responses")
    con.commit()
    con.close()
    export.restore(zpath)
    con = db.connect()
    assert con.execute("SELECT COUNT(*) FROM responses WHERE status = 'done'").fetchone()[0] == 1
    con.close()
    (kept,) = (tmp_path / "data" / "archive").iterdir()
    assert sqlite3.connect(kept).execute("SELECT COUNT(*) FROM responses").fetchone()[0] == 0
