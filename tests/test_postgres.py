"""What only Postgres does (production's database): the schema applied again on a database that has it, next to a held
table and by several processes at once, claims that skip each other's locked rows, the tick's advisory lock, and copying
a database both ways (export.py export and to-postgres). Needs TEST_DATABASE_URL (docs/testing.md); skipped without it,
but for the guard's test.
The rest of the Postgres coverage is the DATABASES-parametrised fixtures of the other test files."""
import io
import secrets
import sqlite3
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import metrics_db
import psycopg
import pytest

import jobqueue
import mcpserver
from mcpserver import editor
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
    con.execute("DELETE FROM schema_version")   # as before a release that changes the schema
    con.commit()
    con.close()
    db._schema_done.discard(pg_url)   # as a new process would
    con = db.connect()
    assert counts(con) == before and before["prompts"] > 0
    con.close()


@needs_postgres
def test_two_claims_never_take_the_same_job(pg_url, monkeypatch):
    """FOR UPDATE SKIP LOCKED: a claim skips the rows another open claim holds, instead of waiting or taking them."""
    monkeypatch.setitem(jobqueue.TASKS, "pg_test", {"version": lambda con: "v", "wanted": None, "later": "1 = 0"})
    a, b = db.connect(), db.connect()
    jobqueue.enqueue(a, "pg_test", [("1", "v"), ("2", "v"), ("3", "v")])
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
    assert expected["false_matches"] == 1
    export.to_postgres(tmp_path / "src.db")
    con = db.connect()
    assert counts(con) == expected
    new = con.execute("INSERT INTO prompts (text) VALUES ('a new one') RETURNING id").fetchone()[0]
    assert new > con.execute("SELECT MAX(id) FROM prompts WHERE text != 'a new one'").fetchone()[0]   # sequences moved
    con.rollback()
    con.close()
    with zipfile.ZipFile(io.BytesIO(export.build_export())) as z:
        z.extract("geo.db", tmp_path / "out")
    snap = sqlite3.connect(tmp_path / "out" / "geo.db")
    assert counts(snap) == expected
    assert snap.execute("SELECT COUNT(*) FROM answers_fts").fetchone()[0] == expected["answers"] - 1   # one without a text
    snap.close()


def test_the_guard_refuses_a_remote_database(monkeypatch):
    import conftest
    monkeypatch.setattr(conftest, "TEST_DATABASE_URL", "postgresql://u:p@db.example.com:5432/geo_test")
    with pytest.raises(pytest.UsageError):
        conftest._checked_url()
    monkeypatch.setattr(conftest, "TEST_DATABASE_URL", "postgresql://u:p@localhost:5432/geo")
    with pytest.raises(pytest.UsageError):
        conftest._checked_url()


@needs_postgres
def test_a_start_needing_the_schema_gives_up_on_a_held_table(pg_url, monkeypatch):
    """Another session in a transaction holds a table: the start tries, then ends with a reason, leaving nothing half
    done and no connection open. It works once the other has finished."""
    monkeypatch.setattr(db, "LOCK_TIMEOUT_S", 0.1)
    monkeypatch.setattr(db, "LOCK_TRIES", 2)
    a = db.connect()
    a.execute("DELETE FROM schema_version")
    a.execute("DROP TABLE false_matches")   # what an apply would create before it meets the held view
    a.commit()
    a.execute("SELECT * FROM source_details").fetchall()   # and stays in its transaction
    end = threading.Timer(10, a.rollback)   # a start that waits without a limit fails the test, not hangs it
    end.start()
    db._schema_done.discard(pg_url)
    opened, connect = [], psycopg.connect
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kw: opened.append(connect(*args, **kw)) or opened[-1])
    with pytest.raises(db.SchemaBusy, match="Nothing was changed") as busy:
        db.connect()
    end.cancel()
    assert isinstance(busy.value.__cause__, psycopg.errors.LockNotAvailable)
    assert db.schema_version(a) == 0 and not db.has_table(a, "false_matches")
    assert len(opened) == 1 and opened[0].closed
    a.commit()
    db.connect().close()
    assert db.schema_version(a) == db.SCHEMA_VERSION and db.has_table(a, "false_matches")
    a.close()


@needs_postgres
def test_the_lock_limit_ends_with_the_schema(pg_url):
    """The connection that applied the schema goes on to work, waiting for locks as any other does."""
    con = db.connect()
    con.execute("DELETE FROM schema_version")
    con.commit()
    con.close()
    db._schema_done.discard(pg_url)
    con = db.connect()
    assert db.schema_version(con) == db.SCHEMA_VERSION
    limit, default = con.execute("SELECT setting, reset_val FROM pg_settings WHERE name = 'lock_timeout'").fetchone()
    con.close()
    assert limit == default


@needs_postgres
def test_a_start_on_a_current_database_needs_no_table_lock(pg_url, monkeypatch):
    """The strongest lock another session can hold on a table doesn't stop a start: it reads the version only."""
    a = db.connect()
    a.execute("LOCK TABLE prompts, replies, page_texts, sources IN ACCESS EXCLUSIVE MODE")
    monkeypatch.setattr(db, "_apply_postgres", lambda con: pytest.fail("applied"))
    db._schema_done.discard(pg_url)
    b = db.connect()
    assert not b.in_transaction   # nor does it leave a transaction open
    b.close()
    a.rollback()
    a.close()


@needs_postgres
def test_processes_starting_together_apply_the_schema_once(pg_url, monkeypatch):
    applied, record = [], db._record_version
    monkeypatch.setattr(db, "_record_version", lambda con: applied.append(1) or record(con))
    cons = [db.PgConnection(psycopg.connect(pg_url)) for _ in range(4)]
    try:
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda con: db.ensure_schema(con, "test"), cons))   # raises what any of them raised
        assert applied == [1] and all(db.schema_version(con) == db.SCHEMA_VERSION for con in cons)
    finally:
        for con in cons:
            con.close()


@needs_postgres
def test_a_start_that_waited_for_another_to_apply_the_schema_applies_nothing(pg_url, monkeypatch):
    first, second = (db.PgConnection(psycopg.connect(pg_url)) for _ in range(2))
    try:
        first.execute("SELECT pg_advisory_xact_lock(?)", (db.SCHEMA_LOCK_ID,))
        with ThreadPoolExecutor(1) as pool:
            start = pool.submit(db.ensure_schema, second, "test")
            waiting = "SELECT COUNT(*) FROM pg_stat_activity WHERE pid = ? AND wait_event_type = 'Lock'"
            while not start.done() and not first.execute(waiting, (second.raw.info.backend_pid,)).fetchone()[0]:
                first.execute("SELECT pg_stat_clear_snapshot()")   # else the view stays as it was first read
            # The version's table alone: after a whole schema, Postgres mostly refreshes the waiting session's cache.
            first.execute("CREATE TABLE schema_version (version integer NOT NULL)")
            db._record_version(first)
            monkeypatch.setattr(db, "_record_version", lambda con: pytest.fail("applied again"))
            first.commit()
            start.result(30)
    finally:
        first.close()
        second.close()


@needs_postgres
@pytest.mark.parametrize("module, name", [(mcpserver, "geo_mcp"), (editor, "geo_editor")])
def test_the_roles_keep_the_views_when_the_schema_is_applied(pg_url, tmp_path, monkeypatch, module, name):
    """The view is dropped and recreated: the role still reads it, and doesn't get the version's table. A role belongs
    to the whole server, so this one has a name of its own, in the schema file too."""
    group = f"{name}_test_{secrets.token_hex(6)}"
    (tmp_path / "schema_pg.sql").write_text((db.SRC / "schema_pg.sql").read_text().replace(name, group))
    monkeypatch.setattr(db, "SRC", tmp_path)
    monkeypatch.setattr(module, "GROUP", group)
    monkeypatch.setattr(module, "LOGIN", f"{group}_service", raising=False)
    con = db.connect()
    try:
        con.raw.execute(module.role_sql())
        con.execute("DELETE FROM schema_version")
        con.commit()
        db.ensure_schema(con, "test")
        assert db.schema_version(con) == db.SCHEMA_VERSION
        con.execute(f"SET ROLE {group}")
        for view in ("current_answers", "source_details", "current_analyses", "mark_outputs", "current_outputs", "mark_states"):
            con.execute(f"SELECT * FROM {view}").fetchall()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            con.execute("SELECT * FROM schema_version")
    finally:
        con.rollback()
        con.execute("RESET ROLE")
        con.execute(f"GRANT {group} TO CURRENT_USER")   # only a superuser may do the next without it
        con.execute(f"DROP OWNED BY {group}")   # its grants, which would keep the role
        con.execute(f"DROP ROLE IF EXISTS {group}_service")
        con.execute(f"DROP ROLE {group}")
        con.commit()
        con.close()
