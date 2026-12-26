"""Make again, by hand, what is derived from what is stored: nothing here runs by itself, and past records keep what
they were read with until it does. Makes no API calls.

Reading the stored replies again gives each a new answer beside the earlier one, which stays and no longer counts; the
LLM analyses then read the new ones, which costs.

    python src/rebuild.py extract --dry-run   # what the current parsers would change in the replies others have read
    python src/rebuild.py extract             # read those again, and the unreadable ones
    python src/rebuild.py extract --all       # read every stored reply again

    python src/rebuild.py light               # the light analysis of every answer and page text, with today's rules,
                                              # brands and labels (analysis/light.py)
    python src/rebuild.py pages --dry-run     # what newer page-extraction rules would change in the stored pages
    python src/rebuild.py pages [--all]       # read the stored pages again (all: even those already current)
    python src/rebuild.py quotes              # check the page quotes not checked yet
    python src/rebuild.py analyses            # load analyses/<name>/ into the database (new versions), create views
"""
import argparse

from analysis import light, quotes
from collection import reading, replies
from extraction.store import write_coverage
from storage import db, logs
from llm import definitions
from tasks import analyse, fetch_page


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ex = sub.add_parser("extract", help="read again the replies another parser version read")
    ex.add_argument("--all", action="store_true", help="every stored reply, whatever its version")
    ex.add_argument("--dry-run", action="store_true", help="count what would change, write nothing")
    sub.add_parser("light", help="make the light analysis of every record again, with today's rules and configuration")
    pg = sub.add_parser("pages", help="read the stored pages again with the current extraction rules")
    pg.add_argument("--all", action="store_true", help="every stored page, whatever its extraction version")
    pg.add_argument("--dry-run", action="store_true", help="count what would change, write nothing")
    sub.add_parser("quotes", help="check the page quotes not checked yet")
    sub.add_parser("analyses", help="load the LLM analysis definitions (analyses/<name>/) and their views")
    args = ap.parse_args()
    con = db.connect()
    db.seed(con)
    write_coverage(con)
    if args.cmd == "extract":
        counts = reading.remap(con)
        counts.update(reading.read_again(con, args.all, args.dry_run))   # a dry run rolls the remap back too
        if not args.dry_run:
            replies.end(con)
            con.commit()
        print(("Stored replies, would be: " if args.dry_run else "Stored replies: ")
              + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do") + f" ({db.location()})")
        if counts["not read"]:
            raise SystemExit("Some met an error (tracebacks above) and keep the answer they had: run it again.")
    if args.cmd == "light":
        counts = light.rebuild(con)
        print("Light analysis made again: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do")
              + f" ({db.location()}).")
    if args.cmd == "pages":
        counts = fetch_page.reextract(con, everything=args.all, dry_run=args.dry_run)
        print(("Pages, would re-extract: " if args.dry_run else "Pages re-extracted: ")
              + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do") + f" ({db.location()})")
    if args.cmd == "quotes":
        print(f"Quote checks added: {quotes.check_quotes(con)}.")
        con.commit()
    if args.cmd == "analyses":
        try:
            loaded = analyse.sync_definitions(con)
            print("Analyses: " + (", ".join(f"{n} {s}" for n, s in loaded.items()) or "none") + ".")
        except definitions.DefinitionError as e:
            con.rollback()
            raise SystemExit(f"Bad analysis: {e}")


if __name__ == "__main__":
    with logs.capture("rebuild"):   # the whole output, kept in the database (storage/logs.py)
        main()
