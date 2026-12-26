"""Apply the configuration's domain labels to a database that has labels already. The first start fills an empty table
from domain_types.csv; after that the file is only read by this command. It adds the domains the database has no label
for and, with --changed, gives those labelled otherwise the file's type, brand and note. Each goes through the check and
the change log of the Configuration page. Labels the file doesn't have are left alone. They apply to new answers;
`rebuild.py light` applies them to the past ones.

    python src/labels.py --dry-run                    # what the file would add and change; writes no label
    python src/labels.py --editor "Data team"         # add the new ones
    python src/labels.py --editor "Data team" --changed          # and change the others
    python src/labels.py --file other.csv --dry-run   # another file of the same format
"""
import argparse
from pathlib import Path

from storage import config_tables, db, logs


def describe(label):
    return " ".join(str(label[k]) for k in ("type", "brand") if label[k]) + (f" ({label['note']})" if label["note"]
                                                                             else "")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", type=Path, help="the labels file (default: the configuration's domain_types.csv)")
    ap.add_argument("--editor", help="who makes the change, for the change log")
    ap.add_argument("--changed", action="store_true", help="also change labels the database has otherwise")
    ap.add_argument("--dry-run", action="store_true", help="list what would change, write no label")
    args = ap.parse_args()
    if not args.dry_run and not (args.editor or "").strip():
        ap.error("--editor is needed for the change log (or --dry-run)")
    if args.file and not args.file.exists():
        ap.error(f"no file {args.file}")
    con = db.connect()
    db.seed(con)
    try:
        new, changed, only_here = config_tables.label_changes(con, args.file)
    except ValueError as e:
        raise SystemExit(f"Nothing changed: {e}")
    for r in new:
        print(f"  new      {r['domain']}: {describe(r)}")
    for r in changed:
        print(f"  {'changed' if args.changed else 'differs'}  {r['domain']}: {describe(r['before'])} -> {describe(r)}")
    rows = new + (changed if args.changed else [])
    if not args.dry_run:
        for r in rows:
            config_tables.save_label(con, args.editor, r["domain"], r["type"], r["brand"], r["note"], r["source"])
    print(f"{'Would add' if args.dry_run else 'Added'} {len(new)}, "
          f"{'would change' if args.dry_run else 'changed'} {len(changed) if args.changed else 0}"
          + (f"; {len(changed)} differ, changed only with --changed" if changed and not args.changed else "")
          + f"; {len(only_here)} only in the database, left alone ({db.location()}).")
    con.close()


if __name__ == "__main__":
    with logs.capture("labels"):   # the whole output, kept in the database (storage/logs.py)
        main()
