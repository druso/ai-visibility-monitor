"""Export the hosted data and restore it locally, and copy the SQLite history into Postgres.

The export is a zip with a SQLite snapshot of the database (raw replies included) and every log file, whether the
app runs on SQLite or on Postgres (DATABASE_URL). On Postgres it is best effort: a tick writing during the copy can
fail it. It is not a backup (there is none).

    python src/export.py export geo_export.zip   # on the host, e.g. docker compose exec web python src/export.py export data/export.zip
    python src/export.py restore geo_export.zip  # locally: replaces data/geo.db (old one archived), merges logs
    python src/export.py to-postgres             # copy data/geo.db (or --from <file>) into the empty DATABASE_URL database

The settings app's Pipeline page offers only the logs and batches as a download. restore works on the local SQLite file only:
run it with DATABASE_URL unset (or empty), then use to-postgres to load the result into a fresh Postgres database.
restore needs an export with today's schema; one of release 0.11 is loaded into an empty database by release v0.12.0
(docs/deployment.md, "Logs and backups").
"""
import argparse
from pathlib import Path

import config
from extraction import store
from storage import db, export


def restore(zip_path):
    """Restore an export locally (storage.export.restore_file). Its answers and their light analysis stay as they are
    (`redo.py extraction` reads the replies again, `redo.py light` makes the light analysis again)."""
    n_logs = export.restore_file(zip_path)
    con = db.connect()
    db.seed(con)
    store.write_coverage(con)
    first, last, n = con.execute("SELECT MIN(due_at), MAX(due_at), COUNT(*) FROM collections").fetchone()
    answers = con.execute("SELECT COUNT(*) FROM current_answers").fetchone()[0]
    print(f"Restored {answers} answers from {n} collections" + (f" ({first[:10]} to {last[:10]})" if n else "")
          + f" and {n_logs} log files.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("export").add_argument("zip")
    sub.add_parser("restore").add_argument("zip")
    sub.add_parser("to-postgres").add_argument("--from", dest="src", default=config.DB_PATH,
                                               help="SQLite file to copy (default: %(default)s)")
    args = ap.parse_args()
    if args.cmd == "export":
        Path(args.zip).write_bytes(export.build_export())
        print(f"Wrote {args.zip}")
    elif args.cmd == "restore":
        restore(args.zip)
    else:
        export.to_postgres(args.src)


if __name__ == "__main__":
    main()
