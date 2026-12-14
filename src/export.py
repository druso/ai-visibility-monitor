"""Export the hosted data and restore it locally, and copy the SQLite history into Postgres.

The export is a zip with a SQLite snapshot of the database (raw responses included) and every log file, whether the
app runs on SQLite or on Postgres (DATABASE_URL). On Postgres it is best effort: a tick writing during the copy can
fail it. It is not a backup (there is none).

    python src/export.py export geo_export.zip   # on the host, e.g. docker compose exec web python src/export.py export data/export.zip
    python src/export.py restore geo_export.zip  # locally: replaces data/geo.db (old one archived), merges logs, re-analyses
    python src/export.py to-postgres             # copy data/geo.db (or --from <file>) into the empty DATABASE_URL database
    python src/export.py replay geo_export.zip   # an export of any age: its raw answers into an empty database, extracted

The dashboard's Pipeline page offers only the logs and batches as a download. restore works on the local SQLite file only:
run it with DATABASE_URL unset (or empty), then use to-postgres to load the result into a fresh Postgres database.
restore needs an export with today's schema; replay reads any export (only prompts, runs and raw responses), to test
new code on old data. Run it with a scratch GEO_DATA_DIR (e.g. GEO_DATA_DIR=/tmp/replay DATABASE_URL= ...).
"""
import argparse
from pathlib import Path

import analysis
import config
from extraction import store
from storage import db, export


def restore(zip_path):
    """Restore an export locally (storage.export.restore_file), then re-extract every answer and rebuild the analyses."""
    n_logs = export.restore_file(zip_path)
    # Re-extract with the local parsers and re-match the local BRANDS, in case they differ from the host's.
    con = db.connect()
    db.seed(con)
    counts = store.extract_all(con, force=True)
    n = counts["changed"] + counts["unchanged"]
    analysis.rebuild(con)
    runs = con.execute("SELECT MIN(run_date), MAX(run_date), COUNT(*) FROM runs").fetchone()
    print(f"Restored {n} responses from {runs[2]} runs ({runs[0]} to {runs[1]}) and {n_logs} log files.")


def replay(zip_path):
    """Load the raw answers of an export of any age into the app's empty database (SQLite or Postgres) and extract
    them with today's parsers: prompts, runs and responses only, the columns both schemas have, request_id cleared
    so they don't count in storage.spend.spent(). For testing new code on old data: use a scratch GEO_DATA_DIR (or an
    empty test Postgres), never production."""
    dst, counts = export.replay_load(zip_path)
    db.seed(dst)
    ext = store.extract_all(dst, force=True)
    analysis.rebuild(dst)
    runs = dst.execute("SELECT MIN(run_date), MAX(run_date) FROM runs").fetchone()
    print(f"Replayed {counts['responses']} responses from {counts['runs']} runs ({runs[0]} to {runs[1]}) into "
          f"{db.location()}: {ext['changed'] + ext['unchanged']} extracted.")
    dst.close()
    return counts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("export").add_argument("zip")
    sub.add_parser("restore").add_argument("zip")
    sub.add_parser("replay").add_argument("zip")
    sub.add_parser("to-postgres").add_argument("--from", dest="src", default=config.DB_PATH,
                                               help="SQLite file to copy (default: %(default)s)")
    args = ap.parse_args()
    if args.cmd == "export":
        Path(args.zip).write_bytes(export.build_export())
        print(f"Wrote {args.zip}")
    elif args.cmd == "restore":
        restore(args.zip)
    elif args.cmd == "replay":
        replay(args.zip)
    else:
        export.to_postgres(args.src)


if __name__ == "__main__":
    main()
