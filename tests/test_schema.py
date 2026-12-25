"""schema.sql (SQLite) and schema_pg.sql (Postgres) define the same tables, columns and views, and a start applies
them only to a database with a lower schema version.
Run with:  DATABASE_URL= .venv/bin/pytest"""
import hashlib
import re
from pathlib import Path

import pytest

import config
from conftest import DATABASES, database
from storage import db

SRC = Path(__file__).parent.parent / "src" / "storage"


def parse(path):
    sql = re.sub(r"--[^\n]*", "", path.read_text())
    tables = {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", sql, re.S):
        cols = [line.strip().split()[0] for line in body.split("\n") if line.strip()]
        tables[name] = [c for c in cols if c.upper() not in ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK")]
    views = re.findall(r"CREATE VIEW (\w+) AS", sql)
    return tables, views


def test_both_schemas_have_the_same_tables_columns_and_views():
    lite, lite_views = parse(SRC / "schema.sql")
    pg, pg_views = parse(SRC / "schema_pg.sql")
    pg["responses"].remove("answer_tsv")   # Postgres's search column; SQLite has the answers_fts table instead
    assert set(lite) == set(pg)
    for table in lite:
        assert lite[table] == pg[table], table
    assert lite_views == pg_views == ["source_details"]


def test_the_view_is_the_same_sql_in_both():
    def view(path):
        return " ".join(path.read_text().split("CREATE VIEW source_details AS", 1)[1].split(";", 1)[0].split())
    assert view(SRC / "schema.sql") == view(SRC / "schema_pg.sql")


def test_a_changed_schema_has_a_new_version():
    """A database that has db.SCHEMA_VERSION is not touched at start, so a change to either file without a new number
    would never reach it. Failing here: raise SCHEMA_VERSION, then put the new hash next to it."""
    sql = "".join(re.sub(r"--[^\n]*", "", (SRC / f).read_text()) for f in ("schema.sql", "schema_pg.sql"))
    assert (db.SCHEMA_VERSION, hashlib.sha256(" ".join(sql.split()).encode()).hexdigest()[:12]) == (4, "7ab727708d8c")


def test_a_copy_takes_every_table_but_those_a_database_gets_at_its_start():
    assert set(db.TABLES) == set(parse(SRC / "schema.sql")[0]) - {"schema_version", "domain_types"}


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        yield c


def test_a_current_database_is_only_read(con, monkeypatch):
    monkeypatch.setattr(db, "_apply_sqlite", lambda c: pytest.fail("applied"))
    monkeypatch.setattr(db, "_apply_postgres", lambda c: pytest.fail("applied"))
    db.ensure_schema(con, "test")
    assert db.schema_version(con) == db.SCHEMA_VERSION


def test_a_database_from_before_versions_gets_the_schema(con):
    con.execute("DROP TABLE schema_version")
    con.execute("DROP VIEW source_details")
    con.commit()
    db.ensure_schema(con, "test")
    assert db.schema_version(con) == db.SCHEMA_VERSION
    con.execute("SELECT * FROM source_details").fetchall()


def test_a_database_of_the_schema_before_gets_the_declared_types_with_the_view(con):
    con.execute("DROP VIEW source_details")
    con.execute("DROP TABLE domain_types")
    con.execute("UPDATE schema_version SET version = 3")
    con.commit()
    db.ensure_schema(con, "test")
    assert db.schema_version(con) == db.SCHEMA_VERSION
    assert {r["type"]: {"group": r["type_group"], "role": r["role"]}
            for r in con.execute("SELECT * FROM domain_types")} == config.DOMAIN_TYPES
    con.execute("SELECT domain_role, owner FROM source_details").fetchall()


def test_an_older_image_leaves_a_newer_database_alone(con, capsys):
    con.execute("UPDATE schema_version SET version = ?", (db.SCHEMA_VERSION + 1,))
    con.execute("DROP VIEW source_details")   # stands for what the newer schema changed
    con.commit()
    db.ensure_schema(con, "test")
    assert "newer than this code" in capsys.readouterr().out
    assert db.schema_version(con) == db.SCHEMA_VERSION + 1
    assert not db._has_table(con, "source_details")


def test_a_database_with_the_old_citations_table_is_refused(con):
    con.execute("DROP TABLE schema_version")
    con.execute("CREATE TABLE citations (id INTEGER)")
    con.commit()
    with pytest.raises(SystemExit, match="old schema"):
        db.ensure_schema(con, "test")
    assert db.schema_version(con) == 0
