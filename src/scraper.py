"""Fetch the pages AI answers cite, extract their main text, and keep each distinct version.

Queue task `fetch_page` (jobqueue.py, worked by tick.py): one job per page and due date. The scrape list is the
`pages` cited (not only listed) by answers collected on or after SCRAPER["since"],
minus aliases; a page is due when new, when made due by hand (--refetch, --refetch-page, --retry-skipped), when a
failed or blocked fetch's retry is due, when an earlier run had no Oxylabs requests left for it, or when a new
collection cites it and its text is as old as SCRAPER["refetch_days"] and ["refetch_domains"] say (by default never).
Each claimed group is fetched in parallel (SCRAPER["workers"]), then stored.

A video or thread its site's method reads (scraping/sites.py) goes to that method, once whatever the number of its
addresses. Any other page: skip rules (social hosts, PDFs and other files) -> robots.txt (SCRAPER["obey_robots"]) ->
routes in order `direct` (requests, SSRF-checked on every redirect hop, pinned to the checked IP, a delay per host) ->
`oxylabs` (Web Scraper API, when direct is blocked) -> `oxylabs_js` (rendered, when the text is too thin). A domain
where direct was blocked twice starts at the route that worked (`domains.route`). Extraction: trafilatura (main text
as Markdown, tables kept) plus metadata, outbound links and a content hash. Fetch errors are recorded
on the page and retried by the sweep (SCRAPER["retry_after_days"]); they never raise.

    python src/scraper.py --list                # the scrape list, with skip reasons, before anything is fetched
    python src/scraper.py --list --csv out.csv
    python src/scraper.py --dry-run             # how many pages are due
    python src/scraper.py --limit 200 --direct-only   # fetch now, without Oxylabs
    python src/scraper.py --url <url>           # fetch and extract one URL; prints the result, writes nothing
    python src/scraper.py --refetch             # make every fetched page due now and fetch
    python src/scraper.py --refetch-page 740 --refetch-page <url>   # refetch these pages (ids or URLs) now;
                                                # an alias: its own address, not the page it points to
    python src/scraper.py --retry-skipped --dry-run   # skipped pages a site method now reads: count and cost
    python src/scraper.py --retry-skipped       # make them due now and fetch
    python src/scraper.py --versions 740        # a page's versions and how each differs from the one before

A new version becomes the page's current one and is analysed by the LLM analyses like any new version; --versions
compares them.
    python src/scraper.py --status
"""
import argparse
import csv
import json
import sys
from collections import Counter


from storage import db, logs, spend
import jobqueue
from scraping.fetch import Context, cfg, fetch_page
from common import urls
from common.brands import brand_mentions, load_brands
from scraping import diff, sites
from tasks.fetch_page import TASK, fetched_again, oxylabs_allowance, refetch, register, retry_skipped, scrape_list


# ---- CLI ---------------------------------------------------------------------------------------------------------

def print_list(con, csv_path=None):
    rows = scrape_list(con, due_only=False)
    if csv_path:
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["page_id", "url", "domain", "answers", "engines", "last_used", "status", "skip", "due"])
            for r in rows:
                w.writerow([r["id"], r["url"], r["domain"], r["answers"], " ".join(r["engines"]), r["last_used"],
                            r["status"] or "", r["skip"] or "", r["due"]])
        print(f"Wrote {len(rows)} pages to {csv_path}.")
    skips = Counter(r["skip"] for r in rows if r["skip"])
    domains = Counter(r["domain"] for r in rows if not r["skip"])
    print(f"Scrape list: {len(rows)} pages on {len({r['domain'] for r in rows})} domains "
          f"(cited since {cfg()['since']}); {sum(r['due'] for r in rows)} due now.")
    print("Removed by skip rules: " + (", ".join(f"{k} {v}" for k, v in skips.most_common()) or "none")
          + f"; {len(rows) - sum(skips.values())} to fetch.")
    print("Top domains to fetch: " + ", ".join(f"{d} {n}" for d, n in domains.most_common(15)))
    ctx = Context(con, *oxylabs_allowance())
    starts = Counter(r["hit"].method.route if r["hit"] else ctx.route_for(r["domain"]) for r in rows if not r["skip"])
    print("Starting route: " + ", ".join(f"{k} {v}" for k, v in starts.most_common()))


def print_status(con):
    for r in con.execute("SELECT COALESCE(status, 'not fetched') s, COUNT(*) n FROM pages GROUP BY 1 ORDER BY 2 DESC"):
        print(f"  {r['s']}: {r['n']}")
    v = con.execute("SELECT COUNT(*) n, COUNT(DISTINCT page_id) p, "
                    "SUM(CASE WHEN word_count >= ? THEN 1 ELSE 0 END) usable FROM page_texts "
                    "WHERE replaced_by IS NULL", (cfg()["min_words"],)).fetchone()
    print(f"  {v['n']} versions of {v['p']} pages, {v['usable'] or 0} with ≥{cfg()['min_words']} words; "
          f"Oxylabs spend ${spend.jobs_this_month(con, llm=False):.3f} this month")
    for r in con.execute("SELECT route, COUNT(*) n FROM pages WHERE status = 'ok' GROUP BY 1"):
        print(f"  fetched via {r['route']}: {r['n']}")


def print_skipped(counts, dry_run):
    print(f"Skipped pages a site method reads, {'would be ' if dry_run else ''}due again: "
          + ("; ".join(f"{route}: {c['pages']} pages, {c['reads']} distinct reads, up to {c['requests']} requests, "
                       f"about ${c['cost']:.3f}" for route, c in sorted(counts.items())) or "none") + ".")
    print(f"Site methods on: {', '.join(m.route for m in sites.active()) or 'none'} (SCRAPER[\"site_methods\"], with an "
          f"Oxylabs key); at most {cfg()['max_oxylabs_per_run']} requests a run, the rest at the next.")


def page_ids(con, refs):
    """Page ids from ids or URLs (by url_key). Exits on one it can't find."""
    ids = []
    for ref in refs:
        row = con.execute("SELECT id FROM pages WHERE id = ?", (int(ref),)).fetchone() if ref.isdigit() else \
            con.execute("SELECT id FROM pages WHERE url_key = ?", (urls.url_key(ref),)).fetchone()
        if not row:
            sys.exit(f"No page {ref!r}.")
        ids.append(row["id"])
    return ids


def print_versions(con, ref):
    pid = page_ids(con, [ref])[0]
    page = con.execute("SELECT COALESCE(alias_of, id) AS id FROM pages WHERE id = ?", (pid,)).fetchone()
    p = con.execute("SELECT id, url, status, current_text_id FROM pages WHERE id = ?", (page["id"],)).fetchone()
    print(f"Page {p['id']} {p['url']} ({p['status']})")
    vs = con.execute("SELECT id, fetched_at, route, word_count, text_md FROM page_texts WHERE page_id = ? "
                     "AND replaced_by IS NULL ORDER BY id", (p["id"],)).fetchall()
    prev = None
    for v in vs:
        brands = [r[0] for r in con.execute("SELECT b.name FROM page_mentions m JOIN brands b ON b.id = m.brand_id "
                                            "WHERE m.text_id = ? ORDER BY m.first_pos", (v["id"],))]
        analysed = [r[0] for r in con.execute("SELECT analysis FROM mark_outputs WHERE text_id = ? ORDER BY 1",
                                              (v["id"],))]
        print(f"\nVersion {v['id']}{' (current)' if v['id'] == p['current_text_id'] else ''}: {v['fetched_at']}, "
              f"{v['route']}, {v['word_count']} words; brands {brands or 'none'}; analysed by {analysed or 'none'}")
        if prev:
            d = diff.compare(prev["text"], v["text_md"])
            print(f"  vs version {prev['id']}: similarity {d['similarity']}, +{d['added']} / -{d['removed']} lines"
                  + ("; brands changed" if brands != prev["brands"] else ""))
            for line in d["lines"]:
                print("    " + line[:160])
        prev = {"id": v["id"], "text": v["text_md"], "brands": brands}


def fetch_one_url(con, url, direct_only):
    key, allowance = (None, 0) if direct_only else oxylabs_allowance()
    ctx = Context(con, key, min(allowance, 2))
    con.commit()   # no transaction during the fetch
    out = fetch_page({"id": None, "url": url}, ctx)
    print(f"status={out['status']} route={out['route']} tried={out['tried']} http={out['http_status']} "
          f"cost=${out['cost']:.4f} final_url={out['final_url']}")
    if out["error"]:
        print(f"error: {out['error']}")
    if out["extracted"]:
        ex = out["extracted"]
        print(json.dumps({k: ex[k] for k in ("title", "description", "site_name", "lang", "published", "modified",
                                             "canonical", "word_count")}, indent=1, ensure_ascii=False))
        print(f"{len(ex['links'])} links; brands: {[m['brand'] for m in brand_mentions(ex['text_md'], load_brands(con))]}")
        print("-" * 80 + "\n" + ex["text_md"][:3000])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--list", action="store_true", help="print the scrape list summary and exit")
    ap.add_argument("--csv", help="with --list: also write every page on the list to this CSV")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--url", help="fetch and extract this URL; writes nothing")
    ap.add_argument("--limit", type=int, help="fetch at most this many pages")
    ap.add_argument("--direct-only", action="store_true", help="never use Oxylabs")
    ap.add_argument("--dry-run", action="store_true", help="count the pages due; fetch nothing")
    ap.add_argument("--refetch", action="store_true", help="make every fetched page due now")
    ap.add_argument("--refetch-page", action="append", metavar="ID_OR_URL",
                    help="make this fetched page, or this alias's own address, due now (repeatable); "
                         "then fetch")
    ap.add_argument("--retry-skipped", action="store_true",
                    help="make the skipped pages that a site method now reads due now, and fetch; with --dry-run, only "
                         "count them, their requests and cost")
    ap.add_argument("--versions", metavar="ID_OR_URL", help="print a page's versions and their differences; exit")
    args = ap.parse_args()
    if args.retry_skipped and args.direct_only:
        ap.error("--retry-skipped needs Oxylabs: not with --direct-only")

    con = db.connect()
    db.seed(con)
    if args.list:
        print_list(con, args.csv)
    elif args.status:
        print_status(con)
    elif args.url:
        fetch_one_url(con, args.url, args.direct_only)
    elif args.versions:
        print_versions(con, args.versions)
    elif args.retry_skipped and args.dry_run:
        print_skipped(retry_skipped(con, dry_run=True), dry_run=True)
    else:
        if args.retry_skipped:
            counts = retry_skipped(con)
            con.commit()
            print_skipped(counts, dry_run=False)
        if args.refetch or args.refetch_page:
            n = refetch(con, None if args.refetch else page_ids(con, args.refetch_page))
            con.commit()
            print(f"{n} pages due again.")
        register(direct_only=args.direct_only)
        n = jobqueue.sweep(con, TASK, dry_run=args.dry_run)
        waiting = con.execute("SELECT COUNT(*) FROM jobs WHERE task = ? AND status = 'queued'", (TASK,)).fetchone()[0]
        print(f"[{TASK}] {n} new pages{' would be' if args.dry_run else ''} queued; {waiting} jobs queued.")
        if not args.dry_run:
            counts = jobqueue.work(con, TASK, limit=args.limit)
            again = fetched_again(counts)
            print(f"[{TASK}] " + (", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "nothing to do"))
            if again:
                print(f"[{TASK}] {again}")
            print_status(con)


if __name__ == "__main__":
    with logs.capture("scraper"):   # the whole output, kept in the database (storage/logs.py)
        code = main()
    sys.exit(code)
