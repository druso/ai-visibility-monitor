"""schema.sql (SQLite) and schema_pg.sql (Postgres) define the same tables, columns and views.
Run with:  DATABASE_URL= .venv/bin/pytest"""
import re
from pathlib import Path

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
