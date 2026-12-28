"""export.py restore: an export replaces the local database, the former one kept; one of an earlier release is refused.
Run with:  .venv/bin/pytest"""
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


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", "")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "new" / "geo.db")
    return config.DB_PATH


def test_restore_refuses_an_older_export_before_touching_the_database(target, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    old = sqlite3.connect(tmp_path / "geo.db")
    old.execute("CREATE TABLE responses (id INTEGER PRIMARY KEY)")   # a table every earlier release had
    old.close()
    old_export = tmp_path / "old.zip"
    with zipfile.ZipFile(old_export, "w") as z:
        z.write(tmp_path / "geo.db", "geo.db")
    con = db.connect()
    db.seed(con)
    con.commit()
    con.close()
    before = target.read_bytes()
    with pytest.raises(SystemExit, match="Nothing was changed.*scripts/load_export.py"):
        export.restore(old_export)
    assert target.read_bytes() == before
    assert not (tmp_path / "data").exists()


def test_restore_replaces_the_database_and_keeps_the_former_one(target, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    con = db.connect()
    db.seed(con)
    answer = builders.answer(con, builders.collection(con), 1, "gemini", "The Orchard Hall is lovely.",
                             raw_json=gzip.compress(json.dumps(gemini(BASE)).encode()))
    con.commit()
    con.close()
    zpath = tmp_path / "current.zip"
    zpath.write_bytes(storage_export.build_export())
    con = db.connect()
    con.execute("UPDATE replies SET answer_id = NULL")
    con.execute("DELETE FROM replies")
    con.commit()
    con.close()
    export.restore(zpath)
    con = db.connect()
    assert [r[0] for r in con.execute("SELECT id FROM answers")] == [answer]   # as it was: nothing is read again
    con.close()
    (kept,) = (tmp_path / "data" / "archive").iterdir()
    assert sqlite3.connect(kept).execute("SELECT COUNT(*) FROM replies").fetchone()[0] == 0
