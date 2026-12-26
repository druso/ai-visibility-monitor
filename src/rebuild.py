"""Rebuild what is derived from the stored answers and pages: the analyses (analysis/), and the pages that changed
extraction rules make stale (scraping/, from what is stored of them). Makes no API calls. The tick does the same by
itself when a deploy changes a rule (collection/derived.py); this is the manual way.

    python src/rebuild.py                     # read stale pages again, rebuild answer and page mentions,
                                              # prompts.branded and the light analyses (analysis.apply_config()),
                                              # check new quotes, record the code version, load the analyses

Reading the stored replies again is done only by hand, never by the tick: each gives a new answer beside the earlier
one, which stays and no longer counts, and the LLM analyses then read the new ones, which costs.

    python src/rebuild.py extract --dry-run   # what the current parsers would change in the replies others have read
    python src/rebuild.py extract             # read those again, and the unreadable ones
    python src/rebuild.py extract --all       # read every stored reply again

One part of it:

    python src/rebuild.py pages --dry-run     # what newer page-extraction rules would change in the stored pages
    python src/rebuild.py pages [--all]       # read the stored pages again (all: even those already current)
    python src/rebuild.py mentions            # answer and page mentions, and the brands of products, ads and places
    python src/rebuild.py quotes              # check page quotes against the fetched page texts
    python src/rebuild.py light               # rebuild the light analyses (after changing a rule)
    python src/rebuild.py domains             # classify domains only
    python src/rebuild.py domains --unclassified 50   # the most cited unclassified domains: what to label next
    python src/rebuild.py analyses            # load analyses/<name>/ into the database (new versions), create views
"""
import argparse

from analysis import domains, light, mentions, quotes
from collection import derived, reading, replies
from extraction.store import remap_pages, write_coverage
from storage import db, logs
from llm import definitions
from tasks import analyse, fetch_page


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    ex = sub.add_parser("extract", help="read again the replies another parser version read")
    ex.add_argument("--all", action="store_true", help="every stored reply, whatever its version")
    ex.add_argument("--dry-run", action="store_true", help="count what would change, write nothing")
    pg = sub.add_parser("pages", help="read the stored pages again with the current extraction rules")
    pg.add_argument("--all", action="store_true", help="every stored page, whatever its extraction version")
    pg.add_argument("--dry-run", action="store_true", help="count what would change, write nothing")
    sub.add_parser("mentions", help="rebuild answer and page mentions, and the brands of products, ads and places")
    sub.add_parser("quotes", help="check page quotes against the fetched page texts")
    sub.add_parser("analyses", help="load the LLM analysis definitions (analyses/<name>/) and their views")
    sub.add_parser("light", help="rebuild the light analyses (after changing a rule)")
    dm = sub.add_parser("domains", help="classify domains only")
    dm.add_argument("--unclassified", type=int, nargs="?", const=50, metavar="N",
                    help="list the N most cited unclassified domains (default 50)")
    args = ap.parse_args()
    con = db.connect()
    db.seed(con)
    write_coverage(con)
    if args.cmd is None:
        counts = derived.rebuild(con)
        print("Rebuilt: " + ", ".join(f"{k} {v}" for k, v in counts.items()) + f" ({db.location()}).")
    if args.cmd in (None, "pages"):
        counts = fetch_page.reextract(con, everything=getattr(args, "all", False),
                                      dry_run=getattr(args, "dry_run", False))
        print(("Pages, would re-extract: " if getattr(args, "dry_run", False) else "Pages re-extracted: ")
              + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do") + f" ({db.location()})")
    if args.cmd == "extract":
        counts = remap_pages(con)
        counts.update(reading.read_again(con, args.all, args.dry_run))   # a dry run rolls the remap back too
        if not args.dry_run:
            replies.end(con)
            quotes.check_quotes(con)
            con.commit()
        print(("Stored replies, would be: " if args.dry_run else "Stored replies: ")
              + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do") + f" ({db.location()})")
        if counts["not read"]:
            raise SystemExit("Some met an error (tracebacks above) and keep the answer they had: run it again.")
    if args.cmd == "mentions":
        n, v, o = mentions.mentions(con), mentions.page_mentions(con), mentions.object_brands(con)
        con.commit()
        print(f"Brand mentions rebuilt for {n} answers and {v} page texts; brands matched in {o} products, "
              "ads and places.")
    if args.cmd == "quotes":
        print(f"Quote checks added: {quotes.check_quotes(con)}.")
        con.commit()
    if args.cmd in (None, "analyses"):
        try:
            loaded = analyse.sync_definitions(con)
            print("Analyses: " + (", ".join(f"{n} {s}" for n, s in loaded.items()) or "none") + ".")
        except definitions.DefinitionError as e:
            con.rollback()
            if args.cmd:
                raise SystemExit(f"Bad analysis: {e}")
            print(f"Bad analysis, definitions not loaded (the previous ones stay in use): {e}")
    if args.cmd == "light":
        counts = light.rebuild(con)
        print("Light analyses rebuilt: " + ", ".join(f"{k} {v}" for k, v in counts.items()) + f" ({light.version(con)}).")
    if args.cmd == "domains":
        n = domains.sync(con)
        con.commit()
        counts = con.execute("SELECT type, COUNT(*) FROM domains GROUP BY type ORDER BY 2 DESC").fetchall()
        print(f"Domains classified: {n} (" + ", ".join(f"{t} {c}" for t, c in counts) + ").")
        if getattr(args, "unclassified", None):
            print("Most cited unclassified domains (answers, pages):")
            for r in domains.unclassified(con, args.unclassified):
                print(f"  {r['domain']:40} {r['answers']:5} {r['pages']:5}")


if __name__ == "__main__":
    with logs.capture("rebuild"):   # the whole output, kept in the database (storage/logs.py)
        main()
