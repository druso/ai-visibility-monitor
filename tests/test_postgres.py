"""What only Postgres does (production's database): the schema applied again on a database that has it, claims that
skip each other's locked rows, the tick's advisory lock, and copying a database both ways (export.py export and
to-postgres). Needs TEST_DATABASE_URL (docs/testing.md); skipped without it, but for the guard's test.
The rest of the Postgres coverage is the DATABASES-parametrised fixtures of test_collection, test_analyse and test_metrics."""
import io
import sqlite3
import zipfile

import metrics_db
import pytest

import jobqueue
from conftest import needs_postgres, postgres
from storage import db, export
from storage.lock import tick_lock


@pytest.fixture
def pg_url():
    with postgres() as url:
        yield url


def counts(con):
    return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in db.TABLES}


@needs_postgres
def test_the_schema_applies_again_on_a_database_that_has_it(pg_url):
    con = db.connect()
    db.seed(con)
    before = counts(con)
    con.close()
    db._schema_done.discard(pg_url)   # as a new process would
    con = db.connect()
    assert counts(con) == before and before["prompts"] > 0
    con.close()


@needs_postgres
def test_two_claims_never_take_the_same_job(pg_url, monkeypatch):
    """FOR UPDATE SKIP LOCKED: a claim skips the rows another open claim holds, instead of waiting or taking them."""
    monkeypatch.setitem(jobqueue.TASKS, "pg_test", {"version": lambda con: "v"})
    a, b = db.connect(), db.connect()
    jobqueue.enqueue(a, "pg_test", ["1", "2", "3"], "v")
    a.commit()
    held = a.execute("SELECT id FROM jobs WHERE item_key = '1' FOR UPDATE").fetchone()[0]   # a claim in progress
    b.execute("SET lock_timeout = '2s'")   # waiting on the lock would fail the test, not hang it
    got = [r["item_key"] for r in jobqueue.claim(b, "pg_test", "v", 3)]
    assert got == ["2", "3"]
    a.rollback()
    assert [r["id"] for r in jobqueue.claim(a, "pg_test", "v", 3)] == [held]
    a.close()
    b.close()


@needs_postgres
def test_the_tick_lock_is_held_by_one_session(pg_url):
    with tick_lock() as first:
        assert first
        with tick_lock() as second:
            assert not second
    with tick_lock() as again:   # released when the holder's session closed
        assert again


@needs_postgres
def test_a_database_copies_both_ways_whole(pg_url, tmp_path):
    """SQLite → Postgres (export.py to-postgres) → SQLite snapshot (export.py export): every table, every row."""
    src = metrics_db.build(tmp_path / "src.db")
    expected = counts(src)
    src.close()
    assert expected["confirmed_false_matches"] == 1
    export.to_postgres(tmp_path / "src.db")
    con = db.connect()
    assert counts(con) == expected
    new = con.execute("INSERT INTO prompts (text, branded) VALUES ('a new one', 0) RETURNING id").fetchone()[0]
    assert new > con.execute("SELECT MAX(id) FROM prompts WHERE text != 'a new one'").fetchone()[0]   # sequences moved
    con.rollback()
    con.close()
    with zipfile.ZipFile(io.BytesIO(export.build_export())) as z:
        z.extract("geo.db", tmp_path / "out")
    snap = sqlite3.connect(tmp_path / "out" / "geo.db")
    assert counts(snap) == expected
    assert snap.execute("SELECT COUNT(*) FROM answers_fts").fetchone()[0] == expected["responses"] - 2   # 2 empty
    snap.close()


def test_the_guard_refuses_a_remote_database(monkeypatch):
    import conftest
    monkeypatch.setattr(conftest, "TEST_DATABASE_URL", "postgresql://u:p@db.example.com:5432/geo_test")
    with pytest.raises(pytest.UsageError):
        conftest._checked_url()
    monkeypatch.setattr(conftest, "TEST_DATABASE_URL", "postgresql://u:p@localhost:5432/geo")
    with pytest.raises(pytest.UsageError):
        conftest._checked_url()
