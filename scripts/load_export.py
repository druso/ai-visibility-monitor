"""Load an export made by an earlier release into the app's empty database: its prompts, collections, raw replies and
resolved redirects, with their ids, then everything read from the replies with today's parsers. Pages, their texts and
the LLM results stay behind. Calls nothing outside the database.

    python scripts/load_export.py geo_export.zip

The database is the one the app uses: DATABASE_URL, or geo.db in the data folder. An export this release made goes
through `python src/export.py restore` instead.
"""
import argparse
import gzip
import sqlite3
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from collection import reading, replies  # noqa: E402
from extraction import store  # noqa: E402
from storage import db  # noqa: E402

# A reply that came back is read again; one that didn't has failed. By the table a release kept its replies in.
CAME = {"responses": "raw_json IS NOT NULL AND (status IN ('done', 'no_answer') OR error LIKE 'parse:%')",
        "replies": "raw_json IS NOT NULL AND status IN ('received', 'read', 'unreadable')"}
RENAMED = {"run_id": "collection_id", "response_id": "reply_id"}


def _view(src, name, table, changed):
    """A view of an old table under today's name: every column (renamed if RENAMED), those in `changed` ({name: SQL})
    computed."""
    cols = [c[0] for c in src.execute(f"SELECT * FROM {table} LIMIT 0").description]
    same = [f"{c} AS {RENAMED.get(c, c)}" for c in cols if c not in changed]
    same += [f"{sql} AS {c}" for c, sql in changed.items()]
    src.execute(f"CREATE TEMP VIEW {name} AS SELECT {', '.join(same)} FROM main.{table}")


def _as_today(src):
    """Today's tables as views of the old ones (db.copy() takes the columns both sides have). Returns their names."""
    has = {r[0] for r in src.execute("SELECT name FROM main.sqlite_master WHERE type = 'table'")}
    table = "replies" if "replies" in has else "responses"
    changed = {"status": f"CASE WHEN {CAME[table]} THEN 'received' ELSE 'failed' END",
               "error": f"CASE WHEN {CAME[table]} THEN NULL WHEN status IN ('queued', 'pending') "
                        "THEN 'unfinished in the export' ELSE COALESCE(error, 'no reply in the export') END"}
    if table == "replies":
        _view(src, "replies", "replies", {**changed, "answer_id": "NULL"})   # its answers stay behind
        if "reply_redirects" in has:
            _view(src, "reply_redirects", "reply_redirects", {"request_id": "NULL"})   # the requests too
    else:
        _view(src, "collections", "runs", {"kind": "'scheduled'", "due_at": "started_at", "ended_at": "finished_at"})
        _view(src, "replies", "responses",
              {**changed, "received_at": "CASE WHEN raw_json IS NOT NULL THEN completed_at END"})
        if "source_redirects" in has:
            _view(src, "reply_redirects", "source_redirects", {})
    return ["prompts", "collections", "replies"] + ["reply_redirects"] * bool({"reply_redirects",
                                                                               "source_redirects"} & has)


def _gzipped(raw):
    """raw_json as stored today: gzip of the JSON (an old export may hold it as plain text or bytes)."""
    if raw is None or isinstance(raw, bytes) and raw[:2] == b"\x1f\x8b":
        return raw
    return gzip.compress(raw if isinstance(raw, bytes) else raw.encode())


def load(zip_path):
    """Returns the counts: rows copied per table, then the replies by what reading them gave."""
    with zipfile.ZipFile(zip_path) as z, tempfile.TemporaryDirectory() as tmp:
        if "geo.db" not in z.namelist():
            raise SystemExit(f"{zip_path} has no geo.db; is it an export from this tool?")
        z.extract("geo.db", tmp)
        src = sqlite3.connect(Path(tmp) / "geo.db")   # not db.connect(): it refuses the old tables
        if not db.made_by_an_earlier_release(src):
            raise SystemExit(f"{zip_path} has today's tables: load it with `python src/export.py restore`.")
        con = db.connect()
        counts = db.copy(src, con, tables=_as_today(src), convert={("replies", "raw_json"): _gzipped})
        src.close()
    db.seed(con)
    store.write_coverage(con)
    counts.update(reading.read_received(con))
    replies.end(con)   # those the export left unfinished
    con.commit()
    con.close()
    return counts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zip")
    counts = load(ap.parse_args().zip)
    print(f"Loaded into {db.location()}: " + ", ".join(f"{k} {v}" for k, v in counts.items()) + ".")


if __name__ == "__main__":
    main()
