"""The logs zip (Pipeline page), the export zip (a SQLite snapshot plus logs; CLI), restoring one into the local
SQLite file, and copying SQLite into Postgres. File and copy work only."""
import gzip
import io
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import config
from storage import db


def build_export():
    """Zip bytes holding geo.db, the logs and batches (as build_logs_export() writes them) and the local log files
    data/logs/*.log, without the accounts (db.PRIVATE). The database from SQLite via its backup API (safe while a tick
    is writing); from Postgres by copying every table into a new SQLite file, which is best effort: a tick writing
    during the copy can fail it with a foreign-key error. CLI only (export.py export); the Pipeline page offers the logs
    alone."""
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "geo.db"
        if db.is_postgres():
            src, dst = db.connect(), db.connect(snapshot)
            db.copy(src, dst)
            dst.execute("INSERT INTO answers_fts (answer_md, answer_id) "
                        "SELECT answer_md, id FROM answers WHERE answer_md != ''")
            dst.commit()
        else:
            src, dst = sqlite3.connect(config.DB_PATH), sqlite3.connect(snapshot)
            src.backup(dst)
            _drop_private(dst)
        dst.close()
        src.close()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snapshot, "geo.db")
            for log in sorted((config.DATA_DIR / "logs").glob("*.log")):
                z.write(log, f"logs/{log.name}")
            snap = sqlite3.connect(snapshot)
            try:
                _write_logs(z, snap)
            finally:
                snap.close()
    return buf.getvalue()


def _drop_private(con):
    """Take the rows of db.PRIVATE out of a copy of a whole SQLite file, its free pages included."""
    for table in db.PRIVATE:
        if db.has_table(con, table):   # not in a database older than they are
            con.execute(f"DELETE FROM {table}")
    con.commit()
    con.execute("VACUUM")


def build_logs_export():
    """Zip bytes holding every run's log (table `logs`, as logs/runs/<id>_<source>_<start>.log) and every Azure
    batch's request and result lines (table `llm_batches`, as batches/<batch id>.input.jsonl / .output.jsonl),
    read from the app's database. No database copy: the Pipeline page's download (there is no backup)."""
    buf = io.BytesIO()
    con = db.connect()
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            _write_logs(z, con)
    finally:
        con.close()
    return buf.getvalue()


def _write_logs(z, con):
    """Write the logs and batches of connection `con` into zip `z`, one row at a time (a batch's lines can be MBs)."""
    for (i,) in con.execute("SELECT id FROM logs ORDER BY id").fetchall():
        source, started, finished, status, summary, text = con.execute(
            "SELECT source, started_at, finished_at, status, summary, text FROM logs WHERE id = ?", (i,)).fetchone()
        started = str(started)
        stamp = started.replace(":", "").replace("+0000", "Z")[:17]
        head = (f"# {source} run {i}: started {started}, finished {finished or '(not finished)'}, "
                f"status {status}\n# {summary or ''}\n\n")
        z.writestr(f"logs/runs/{i:05d}_{source}_{stamp}.log", head + (text or ""))
    for (batch_id,) in con.execute("SELECT batch_id FROM llm_batches ORDER BY batch_id").fetchall():
        inp, out = con.execute("SELECT input_gz, output_gz FROM llm_batches WHERE batch_id = ?",
                               (batch_id,)).fetchone()
        if inp:
            z.writestr(f"batches/{batch_id}.input.jsonl", gzip.decompress(bytes(inp)))
        if out:
            z.writestr(f"batches/{batch_id}.output.jsonl", gzip.decompress(bytes(out)))


def restore_file(zip_path):
    """Overwrite the local SQLite database with an export's (the current one archived to data/archive/) and copy
    its logs. Returns the number of log files. An export an earlier release made is refused before anything changes.
    The rest is the caller's (export.py restore)."""
    if db.is_postgres():
        raise SystemExit("restore replaces the local SQLite file, but DATABASE_URL is set. Run it with DATABASE_URL= "
                         "(empty), then `python src/export.py to-postgres` to load it into an empty Postgres database.")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    with zipfile.ZipFile(zip_path) as z, tempfile.TemporaryDirectory() as tmp:
        if "geo.db" not in z.namelist():
            raise SystemExit(f"{zip_path} has no geo.db; is it an export from this tool?")
        z.extract("geo.db", tmp)
        src = sqlite3.connect(Path(tmp) / "geo.db")
        if db.made_by_an_earlier_release(src):
            src.close()
            raise SystemExit(f"{zip_path} was made by an earlier release, whose tables this one can't use. Nothing was "
                             "changed. To use its answers, load it into an empty database with "
                             "`python scripts/load_export.py <zip>` of release v0.12.0.")
        if config.DB_PATH.exists():
            archive = config.DATA_DIR / "archive" / f"geo_before_restore_{stamp}.db"
            archive.parent.mkdir(parents=True, exist_ok=True)
            aside = Path(tmp) / "aside.db"   # the archive only ever gets a copy without the accounts
            old, copy = sqlite3.connect(config.DB_PATH), sqlite3.connect(aside)
            old.backup(copy)
            _drop_private(copy)
            old.close()
            copy.close()
            shutil.move(aside, archive)
            print(f"Archived the current database to {archive}")
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(config.DB_PATH)
        src.backup(dst)   # overwrite in place, so a running local dashboard sees the new data
        src.close()
        dst.close()
        logs = [n for n in z.namelist() if n.startswith("logs/") and n.endswith(".log")]
        for name in logs:
            target = config.DATA_DIR / "logs" / Path(name).name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(name))
    return len(logs)


def to_postgres(sqlite_path):
    """Copy a SQLite database into the (empty) Postgres database at DATABASE_URL, keeping ids, and check counts."""
    if not db.is_postgres():
        raise SystemExit("Set DATABASE_URL (in .env or the environment) to the Postgres database to copy into.")
    if not Path(sqlite_path).exists():
        raise SystemExit(f"{sqlite_path} doesn't exist.")
    src, dst = db.connect(sqlite_path), db.connect()
    print(f"Copying {sqlite_path} into {db.location()}...")
    counts = db.copy(src, dst)
    for table, n in counts.items():
        m = dst.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        print(f"  {table}: {n} rows" + ("" if m == n else f"  MISMATCH: {m} in Postgres"))
    src.close()
    dst.close()
