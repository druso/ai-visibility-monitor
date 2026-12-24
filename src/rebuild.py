"""Rebuild what is derived from the stored raw replies: re-extract the answers a changed parser makes stale
(extraction/) and the pages changed extraction rules make stale (scraping/extract.py, from their stored HTML), then
rebuild the analyses (analysis/). Makes no API calls. The tick does the same by itself when a
deploy changes a parser or rule (collection/derived.py); this is the manual way.

    python src/rebuild.py                     # re-extract stale answers and pages, rebuild answer and page mentions,
                                              # prompts.branded and the light analyses (analysis.apply_config()),
                                              # check new quotes, record the code version, load the analyses
    python src/rebuild.py extract --dry-run   # what a parser change (a bumped parser VERSION) would change
    python src/rebuild.py extract --all       # re-extract every answer
    python src/rebuild.py pages --dry-run     # what newer page-extraction rules would change in the stored pages
    python src/rebuild.py pages [--all]       # read the stored HTML of pages again (all: even those already current)
    python src/rebuild.py mentions            # answer and page mentions, and the brands of products, ads and places
    python src/rebuild.py quotes              # check page quotes against the fetched page versions
    python src/rebuild.py light               # rebuild the light analyses (after changing a rule)
    python src/rebuild.py domains             # classify domains only
    python src/rebuild.py domains --unclassified 50   # the most cited unclassified domains: what to label next
    python src/rebuild.py analyses            # load analyses/<name>/ into the database (new versions), create views
"""
import argparse

from analysis import domains, light, mentions, quotes
from collection import derived
from extraction.store import extract_all, remap_pages
from storage import db, logs
from llm import definitions
from tasks import analyse, fetch_page


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    ex = sub.add_parser("extract", help="re-extract answers written by an older extractor version")
    ex.add_argument("--all", action="store_true", help="every answer, whatever its version")
    ex.add_argument("--dry-run", action="store_true", help="count what would change, write nothing")
    pg = sub.add_parser("pages", help="read the stored HTML of pages again with the current extraction rules")
    pg.add_argument("--all", action="store_true", help="every stored page, whatever its extraction version")
    pg.add_argument("--dry-run", action="store_true", help="count what would change, write nothing")
    sub.add_parser("mentions", help="rebuild answer and page mentions, and the brands of products, ads and places")
    sub.add_parser("quotes", help="check page quotes against the fetched page versions")
    sub.add_parser("analyses", help="load the LLM analysis definitions (analyses/<name>/) and their views")
    sub.add_parser("light", help="rebuild the light analyses (after changing a rule)")
    dm = sub.add_parser("domains", help="classify domains only")
    dm.add_argument("--unclassified", type=int, nargs="?", const=50, metavar="N",
                    help="list the N most cited unclassified domains (default 50)")
    args = ap.parse_args()
    con = db.connect()
    db.seed(con)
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
        counts.update(extract_all(con, force=args.all, dry_run=args.dry_run))   # a dry run rolls the remap back too
        print(("Would re-extract: " if args.dry_run else "Re-extracted: ")
              + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do") + f" ({db.location()})")
    if args.cmd == "mentions":
        n, v, o = mentions.mentions(con), mentions.page_mentions(con), mentions.object_brands(con)
        con.commit()
        print(f"Brand mentions rebuilt for {n} answers and {v} page versions; brands matched in {o} products, "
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
