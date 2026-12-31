"""The configuration as files: take it out of the database, see where the two differ, and bring files in. The database
holds the configuration; its files are only read into what a database doesn't have yet, and here (docs/configuration.md,
"Files and database").

    python src/configuration.py export --to <folder>          # every file of the configuration, as the database has it
    python src/configuration.py compare                       # what the files have that the database lacks or has
                                                              # otherwise, and what only it has; writes nothing
    python src/configuration.py import --editor "Data team"             # that list, then add what is new
    python src/configuration.py import --editor "Data team" --changed   # and take the files' version where they differ
    python src/configuration.py compare prompts labels --from <folder>  # some kinds only, of another folder

Kinds: brands (brands.json), prompts (prompts.csv), labels (domain_types.csv), analyses (analyses/<name>/, their test
cases too), tracking (tracking.yaml), dashboards (dashboards/<key>.yaml). Every file is checked before anything is written, an import is written as a whole
or not at all, and each change goes through the checks and the change log of the Configuration page. What only the
database has stays.
"""
import argparse
import contextlib
from pathlib import Path

import config
from dashboards import boards
from figures import saved
from storage import config_exchange, config_tables, db, logs
from storage.config_exchange import CHANGED, NEW, ONLY_HERE


def export(con, folder, kinds):
    written = config_exchange.files(con, kinds)
    for name, text in written.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
    print(f"Wrote {len(written)} files to {folder} ({db.location()}).")


def show(found):
    """The list of a comparison."""
    for r in found.rows:
        print(f"  {r.state:<8} {config_exchange.describe(r)}" if r.state != ONLY_HERE else
              f"  {r.state}: {config_exchange.describe(r)}")
    for name in found.missing:
        print(f"  no {name}: not compared")


def counts(found):
    n = {s: sum(r.state == s for r in found.rows) for s in (NEW, CHANGED, ONLY_HERE)}
    return f"{n[NEW]} new, {n[CHANGED]} differ, {n[ONLY_HERE]} only in the database"


def breaks(before, after):
    """The modules of the dashboards that name something gone, `after` and not `before` (saved.affected())."""
    if new := [m for m in after if m not in before]:
        print("Modules of the dashboards that then name what the configuration doesn't have:")
        for m in new:
            print(f"  {m['dashboard']}, module {m['module']} ({m['title']}): {m['gone']}")


def compare(con, folder, kinds):
    found = config_exchange.compare(con, folder, kinds, boards.problems)
    show(found)
    breaks(saved.affected(con), saved.affected(con, [r for r in found.rows if r.state != ONLY_HERE]))
    print(f"{counts(found)} ({db.location()}). Nothing written.")


def bring_in(con, folder, kinds, editor, changed):
    before = saved.affected(con)
    found, rows, effects = config_exchange.bring_in(con, editor, folder, kinds, changed, boards.problems)
    show(found)
    left = sum(r.state == CHANGED for r in found.rows) if not changed else 0
    only = sum(r.state == ONLY_HERE for r in found.rows)
    print(f"Added {sum(r.state == NEW for r in rows)}, changed {sum(r.state == CHANGED for r in rows)}"
          + (f"; {left} differ, changed only with --changed" if left else "")
          + (f"; {only} only in the database, left alone" if only else "") + f" ({db.location()}).")
    for line in effects:
        print(line)
    breaks(before, saved.affected(con))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    cmds = {name: sub.add_parser(name, help=text) for name, text in (
        ("export", "write the database's configuration as files"),
        ("compare", "list where the files and the database differ; writes nothing"),
        ("import", "add what the files have and the database lacks"))}
    for p in cmds.values():
        p.add_argument("kinds", nargs="*", metavar="kind", help=f"{', '.join(config_exchange.KINDS)} (default: all)")
    cmds["export"].add_argument("--to", type=Path, required=True, metavar="FOLDER", help="its files are overwritten")
    for name in ("compare", "import"):
        cmds[name].add_argument("--from", dest="folder", type=Path, default=config.CONFIG_DIR, metavar="FOLDER",
                                help="default: the configuration folder")
    cmds["import"].add_argument("--editor", required=True, help="who makes the change, for the change log")
    cmds["import"].add_argument("--changed", action="store_true",
                                help="also take the files' version of what the database has otherwise")
    args = ap.parse_args()
    if unknown := [k for k in args.kinds if k not in config_exchange.KINDS]:
        ap.error(f"no kind {unknown[0]!r} (known: {', '.join(config_exchange.KINDS)})")
    if args.cmd != "export" and not args.folder.is_dir():
        ap.error(f"no folder {args.folder}")
    if args.cmd == "import" and not args.editor.strip():
        ap.error("--editor needs a name")
    kinds = args.kinds or config_exchange.KINDS
    # Only an import writes: its output is kept in the database (storage/logs.py), and it brings the schema up to date.
    with logs.capture("configuration") if args.cmd == "import" else contextlib.nullcontext():
        con = db.connect() if args.cmd == "import" else db.connect_readonly()
        try:
            if args.cmd == "export":
                export(con, args.to, kinds)
            elif args.cmd == "compare":
                compare(con, args.folder, kinds)
            else:
                db.seed(con)
                bring_in(con, args.folder, kinds, args.editor, args.changed)
        except config_tables.ConfigError as e:
            raise SystemExit(f"Nothing {'changed' if args.cmd == 'import' else 'compared'}:\n{e}") from None
        finally:
            con.close()


if __name__ == "__main__":
    main()
