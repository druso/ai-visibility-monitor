"""Fetch the pages AI answers cite, extract their main text, and keep each distinct version.

Queue task `fetch_page` (jobqueue.py, worked by tick.py): one job per page and due date. The scrape list is the
`pages` cited (not only listed) by answers from runs on or after SCRAPER["since"],
minus aliases; a page is due when new, when a failed or blocked fetch's retry is due, when an earlier run had no
Oxylabs requests left for it, or when made due by hand (refetch(): scraper.py --refetch / --refetch-page;
retry_skipped(): --retry-skipped). A fetched page is done: nothing refetches it on a schedule (each refetch of a
dynamic page would make a new version and a new LLM analysis of near-identical text). Each claimed group is fetched in
parallel (SCRAPER["workers"]), then stored.

A video or thread its site's method reads (scraping/sites.py) goes to that method, once whatever the number of its
addresses that are due (one_read()). Any other page: skip rules (social hosts, PDFs and other files) -> robots.txt
(SCRAPER["obey_robots"]) -> routes in order `direct` (requests, SSRF-checked on every redirect hop, pinned to the
checked IP, a delay per host) -> `oxylabs` (Web Scraper API, when direct is blocked) -> `oxylabs_js` (rendered, when
the text is too thin). A domain where direct was blocked twice starts at the route that worked (`domains.route`).
Extraction: trafilatura (main text as Markdown, tables kept) plus metadata, outbound links, a content hash and brand
mentions. Fetch errors are recorded on the page and retried by the sweep (SCRAPER["retry_after_days"]); they never
raise.

By hand: src/scraper.py. Fetching and extraction of one page: scraping/.
"""
import gzip
import json
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests

import config
from storage import alerts, db
import jobqueue
from analysis import light, quotes
from common import urls
from connectors import oxylabs
from scraping.fetch import REFUSED, Context, cfg, fetch_page, skip_reason
from scraping import extract, sites
from common.brands import load_brands


TASK = "fetch_page"


VERSION = "2"   # bump after fixing a scraper bug: jobs the bug failed are then queued again (see sweep())


def now(offset_days=0):
    return (datetime.now(timezone.utc) + timedelta(days=offset_days)).isoformat(timespec="seconds")


REFETCH_OFF = "page_refetch_off"   # scheduler_state row: the scheduled refetch dates were cleared


def clear_refetch_dates(con):
    """Once per database: drop the refetch dates the former scheduled refetch set on fetched pages.
    Returns the number of pages."""
    if con.execute("SELECT 1 FROM scheduler_state WHERE task = ?", (REFETCH_OFF,)).fetchone():
        return 0
    n = con.execute("UPDATE pages SET next_fetch = NULL WHERE status = 'ok' AND next_fetch IS NOT NULL").rowcount
    con.execute("INSERT INTO scheduler_state (task, last_started) VALUES (?, ?) ON CONFLICT (task) DO NOTHING",
                (REFETCH_OFF, now()))
    con.commit()
    if n:
        print(f"[{TASK}] Scheduled refetch is off: {n} fetched pages no longer due again.")
    return n


def refetch(con, page_ids=None):
    """Make fetched pages due now, by hand: the given ids, or every fetched page. An alias is asked for at its own
    address (leave_target()); an address of a video or thread counts as the page that holds its text. A new version, if
    the text changed, becomes the current one and is analysed like any new version. The caller commits. Returns the
    number of pages made due."""
    clear_refetch_dates(con)
    if page_ids is None:
        return con.execute("UPDATE pages SET next_fetch = ? WHERE status = 'ok'", (now(),)).rowcount
    pages = con.execute(f"SELECT * FROM pages WHERE id IN ({','.join('?' * len(page_ids)) or 'NULL'})",
                        list(page_ids)).fetchall()
    n, ids = 0, set()
    for p in pages:
        if p["alias_of"] and not sites.find(p["url"], sites.METHODS.values()):   # on or off: a method made it an alias
            n += leave_target(con, p)
        else:
            ids.add(p["alias_of"] or p["id"])
    return n + sum(con.execute("UPDATE pages SET next_fetch = ? WHERE id = ? AND status = 'ok'", (now(), i)).rowcount
                   for i in ids)


def leave_target(con, page):
    """Make an alias a page of its own again, due now, with the text it had itself, if any: what was derived from its
    target's goes. One that no answer cites stays an alias, since nothing would fetch it. Returns whether it left."""
    if not con.execute("SELECT 1 FROM sources s JOIN responses r ON r.id = s.response_id JOIN runs u ON u.id = r.run_id "
                       "WHERE s.page_id = ? AND s.role = 'cited' AND u.run_date >= ? LIMIT 1",
                       (page["id"], cfg()["since"])).fetchone():
        return False
    con.execute("UPDATE pages SET alias_of = NULL, status = ?, next_fetch = ? WHERE id = ?",
                ("ok" if page["current_version_id"] else None, now(), page["id"]))
    con.execute("DELETE FROM quote_checks WHERE quote_id IN (SELECT q.id FROM quotes q JOIN sources s "
                "ON s.id = q.source_id WHERE s.page_id = ?) AND version_id IN (SELECT id FROM page_versions "
                "WHERE page_id = ?)", (page["id"], page["alias_of"]))
    quotes.check_quotes(con, [page["id"]])
    light.page(con, page["id"])
    return True


def page_for(con, url):
    """The pages row for a URL (by url_key), created if new: a redirect or canonical target."""
    key = urls.url_key(url)
    row = con.execute("SELECT * FROM pages WHERE url_key = ?", (key,)).fetchone()
    if row:
        return row
    return con.execute("INSERT INTO pages (url_key, url, domain, first_seen) VALUES (?,?,?,?) RETURNING *",
                       (key, urls.clean_url(url), urls.domain(url), now()[:10])).fetchone()


LANG_SEGMENT = re.compile(r"^/([a-z]{2}(?:[-_][a-z]{2})?)(?:/|$)", re.I)


def alias_target(page, out):
    """The URL this page really is, when a redirect or a same-domain canonical link points elsewhere. A canonical
    on another domain, or one that switches the language segment of the path (/en/ -> /it/, as sites that pick a
    language by the visitor's location do), isn't trusted."""
    ex, fetched = out["extracted"], out["final_url"] or page["url"]
    for u in (ex.get("canonical"), out["final_url"]):
        try:
            if not (u and u.startswith("http") and urls.url_key(u) != page["url_key"]):
                continue
            if u == ex.get("canonical"):
                a, b = (LANG_SEGMENT.match(urlsplit(x).path) for x in (u, fetched))
                if urls.domain(u) != urls.domain(fetched) or (a and b and a.group(1).lower() != b.group(1).lower()):
                    continue
        except ValueError:   # a URL url_key() can't read (a bad port): not trusted
            continue
        return u
    return None


def store(con, page, out):
    """Write one fetch's outcome: page state, a new version if the content is new, its brand mentions, and what
    the domain taught us. The caller commits."""
    ts = now()
    status, domain = out["status"], page["domain"]
    if status == "ok":
        target = page
        if (alias_url := alias_target(page, out)):
            target = page_for(con, alias_url)
            if target["alias_of"]:
                target = con.execute("SELECT * FROM pages WHERE id = ?", (target["alias_of"],)).fetchone()
            if target["id"] == page["id"]:
                target = page
            else:
                con.execute("UPDATE pages SET status = 'alias', alias_of = ?, route = ?, http_status = ?, "
                            "last_fetched = ?, next_fetch = NULL, attempts = 0, last_error = NULL WHERE id = ?",
                            (target["id"], out["route"], out["http_status"], ts, page["id"]))
                con.execute("UPDATE pages SET alias_of = ? WHERE alias_of = ?", (target["id"], page["id"]))
                if target["current_version_id"]:
                    # The page it points to is already fetched: done. Another version of a dynamic page fetched
                    # minutes later would only queue a second analysis of near-identical text.
                    quotes.check_quotes(con, [target["id"]])
                    light.page(con, target["id"])
                    return
        ex = out["extracted"]
        row = con.execute("SELECT id FROM page_versions WHERE page_id = ? AND content_hash = ?",
                          (target["id"], ex["content_hash"])).fetchone()
        if row:
            version_id = row["id"]
        else:
            version_id = con.execute(
                "INSERT INTO page_versions (page_id, fetched_at, content_hash, final_url, title, description, "
                "site_name, lang, published, modified, word_count, text_md, links, meta_types, html_gz, route, "
                "location, cost, extractor_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
                (target["id"], ts, ex["content_hash"], out["final_url"], ex["title"], ex["description"],
                 ex["site_name"], ex["lang"], ex["published"], ex["modified"], ex["word_count"], ex["text_md"],
                 json.dumps(ex["links"], ensure_ascii=False), json.dumps(ex.get("meta_types") or []),
                 gzip.compress(out["body"]), out["route"], out["location"], out["cost"],
                 extract.VERSION)).fetchone()[0]
            add_mentions(con, version_id, ex["mentions"])
        # The raw page is kept for the current version only.
        con.execute("UPDATE page_versions SET html_gz = NULL WHERE page_id = ? AND id != ? AND html_gz IS NOT NULL",
                    (target["id"], version_id))
        con.execute("UPDATE pages SET status = 'ok', route = ?, http_status = ?, last_fetched = ?, next_fetch = NULL, "
                    "attempts = 0, last_error = NULL, current_version_id = ? WHERE id = ?",
                    (out["route"], out["http_status"], ts, version_id, target["id"]))
        quotes.check_quotes(con, [target["id"]])
        light.page(con, target["id"])   # its facts, and those of pages that are aliases of it (this one included)
        if out["tried"][:1] == ["direct"] and out["route"] != "direct":
            learn_route(con, domain, out["route"])
        con.execute("INSERT INTO domains (domain, last_ok) VALUES (?, ?) "
                    "ON CONFLICT (domain) DO UPDATE SET last_ok = excluded.last_ok", (domain, ts))
    elif status in ("blocked", "failed"):
        attempts = page["attempts"] + 1
        delays = cfg()["retry_after_days"]
        con.execute("UPDATE pages SET status = ?, route = ?, http_status = ?, last_fetched = ?, next_fetch = ?, "
                    "attempts = ?, last_error = ? WHERE id = ?",
                    (status, out["route"], out["http_status"], ts,
                     now(delays[attempts - 1]) if attempts <= len(delays) else None, attempts,
                     (out["error"] or "")[:1000], page["id"]))
    elif status == "deferred":
        # A route it needs had no room: due for the next run, its status kept (NULL: never fetched), without using an
        # attempt. In a minute, so never under this job's own key.
        con.execute("UPDATE pages SET next_fetch = ?, last_error = ? WHERE id = ?",
                    (now(1 / 1440), out["error"], page["id"]))
    else:   # gone, skipped:*: final
        con.execute("UPDATE pages SET status = ?, route = ?, http_status = ?, last_fetched = ?, next_fetch = NULL, "
                    "last_error = ? WHERE id = ?",
                    (status, out["route"], out["http_status"], ts, out["error"], page["id"]))


def add_mentions(con, version_id, found):
    """A page version's brand mentions (common.brands.brand_mentions() of its text)."""
    con.executemany(
        "INSERT INTO page_mentions (version_id, brand_id, first_pos, first_char, mention_count, snippet) "
        "VALUES (?,?,?,?,?,?)",
        [(version_id, h["brand_id"], h["first_pos"], h["first_char"], h["count"], h["snippet"]) for h in found])


STALE = "html_gz IS NOT NULL AND (extractor_version IS NULL OR extractor_version != ?)"


def reextract_due(con):
    """Whether a stored page version was read by older extraction rules (scraping/extract.py VERSION)."""
    return con.execute(f"SELECT 1 FROM page_versions WHERE {STALE} LIMIT 1", (extract.VERSION,)).fetchone() is not None


def reextract(con, everything=False, dry_run=False, seconds=None, batch=50):
    """Read the stored page of the versions that older extraction rules read (all of them with everything) again, a
    site method's reply with that method, on or off, and any other as HTML, in place: the page didn't change, only the
    reading of it, so the version keeps its id, date, route and cost, and gets the new text, word count, hash, metadata,
    links, brand mentions, quote checks and page facts. Only versions with their stored page (each page's current one)
    can be read again; older versions keep their text. A new text equal to another version of the same page (its hash
    taken) keeps the old text, stamped as read. Makes no request. Commits after every `batch` versions, so the
    stamp (extractor_version) keeps what is done; with seconds, stops once they are up (the tick:
    TICK["pages_reextract_s"]) and a later call carries on. With dry_run, reads everything and rolls it all back.
    Returns counts ("left": versions not reached)."""
    brands = load_brands(con)
    where = "html_gz IS NOT NULL" if everything else STALE
    ids = [r[0] for r in con.execute(f"SELECT id FROM page_versions WHERE {where} ORDER BY id",
                                     () if everything else (extract.VERSION,))]
    counts = Counter()
    min_words = cfg()["min_words"]
    until = time.monotonic() + seconds if seconds is not None and not dry_run else None
    for n, vid in enumerate(ids):
        if n and n % batch == 0 and not dry_run:
            con.commit()
            if until and time.monotonic() > until:
                counts["left"] = len(ids) - n
                break
        v = con.execute("SELECT v.id, v.page_id, v.route, v.final_url, v.content_hash, v.word_count, v.html_gz, p.url "
                        "FROM page_versions v JOIN pages p ON p.id = v.page_id WHERE v.id = ?", (vid,)).fetchone()
        try:
            body, method = gzip.decompress(v["html_gz"]), sites.by_route(v["route"])
            ex = sites.read(method, body, brands) if method else extract.extract(body, v["final_url"] or v["url"],
                                                                                 brands)
        except Exception as e:   # one bad stored page must not stop the rebuild
            print(f"[{TASK}] page version {vid}: extraction failed ({type(e).__name__}: {e}); left as it was.")
            counts["failed"] += 1
            continue
        counts["read"] += 1
        if ex["content_hash"] == v["content_hash"]:
            con.execute("UPDATE page_versions SET extractor_version = ? WHERE id = ?", (extract.VERSION, vid))
            continue
        if con.execute("SELECT 1 FROM page_versions WHERE page_id = ? AND content_hash = ? AND id != ?",
                       (v["page_id"], ex["content_hash"], vid)).fetchone():
            con.execute("UPDATE page_versions SET extractor_version = ? WHERE id = ?", (extract.VERSION, vid))
            counts["kept (text of an older version)"] += 1
            continue
        counts["changed"] += 1
        if v["word_count"] < min_words <= ex["word_count"]:
            counts["no longer thin"] += 1
        elif ex["word_count"] < min_words <= v["word_count"]:
            counts["now thin"] += 1
        if con.execute("SELECT 1 FROM analysis_results WHERE version_id = ?", (vid,)).fetchone():
            counts["changed with an LLM analysis of the old text"] += 1
        con.execute("UPDATE page_versions SET content_hash = ?, title = ?, description = ?, site_name = ?, lang = ?, "
                    "published = ?, modified = ?, word_count = ?, text_md = ?, links = ?, meta_types = ?, "
                    "extractor_version = ? WHERE id = ?",
                    (ex["content_hash"], ex["title"], ex["description"], ex["site_name"], ex["lang"],
                     ex["published"], ex["modified"], ex["word_count"], ex["text_md"],
                     json.dumps(ex["links"], ensure_ascii=False), json.dumps(ex.get("meta_types") or []),
                     extract.VERSION, vid))
        con.execute("DELETE FROM page_mentions WHERE version_id = ?", (vid,))
        add_mentions(con, vid, ex["mentions"])
        con.execute("DELETE FROM quote_checks WHERE version_id = ?", (vid,))
        quotes.check_quotes(con, [v["page_id"]])
        light.page(con, v["page_id"])
    (con.rollback if dry_run else con.commit)()
    return dict(counts)


def learn_route(con, domain, route):
    """Direct was blocked and an Oxylabs route worked: after the second time, the domain starts there."""
    con.execute("INSERT INTO domains (domain, blocked_count) VALUES (?, 1) "
                "ON CONFLICT (domain) DO UPDATE SET blocked_count = domains.blocked_count + 1", (domain,))
    con.execute("UPDATE domains SET route = ? WHERE domain = ? AND blocked_count >= 2 AND route IS NULL",
                (route, domain))


def scrape_list(con, due_only=True):
    """Pages on the scrape list: cited (not only listed), themselves or through an alias, in answers from runs since
    SCRAPER["since"], not aliases. With due_only, only those to fetch now. Each row has its site method's Hit (or
    None), its skip reason (or None), the answers and engines using it, and its job key (page id and due date)."""
    rows = con.execute(
        "SELECT p.id, p.url, p.url_key, p.domain, p.status, p.next_fetch, p.last_fetched, "
        "COUNT(DISTINCT s.response_id) AS answers, MAX(u.run_date) AS last_used "
        "FROM sources s JOIN pages a ON a.id = s.page_id JOIN pages p ON p.id = COALESCE(a.alias_of, a.id) "
        "JOIN responses r ON r.id = s.response_id JOIN runs u ON u.id = r.run_id "
        "WHERE s.role = 'cited' AND u.run_date >= ? AND p.alias_of IS NULL "
        "GROUP BY p.id, p.url, p.url_key, p.domain, p.status, p.next_fetch, p.last_fetched ORDER BY p.id",
        (cfg()["since"],)).fetchall()
    engines = defaultdict(set)
    for r in con.execute("SELECT DISTINCT COALESCE(p.alias_of, p.id) AS page_id, r.engine FROM sources s "
                         "JOIN pages p ON p.id = s.page_id JOIN responses r ON r.id = s.response_id "
                         "WHERE s.role = 'cited'"):
        engines[r["page_id"]].add(r["engine"])
    t, methods = now(), sites.active()
    out = []
    for r in rows:
        status = r["status"]
        if status is None:   # with a date: put off by an earlier run, or an alias to ask for itself (refetch())
            due, key = not r["next_fetch"] or r["next_fetch"] <= t, f"{r['id']}:{r['next_fetch'] or 'new'}"
        elif status in ("ok", "failed", "blocked") or status.startswith("skipped:"):
            # ok, skipped: made due by hand; failed, blocked: a retry
            due, key = bool(r["next_fetch"] and r["next_fetch"] <= t), f"{r['id']}:{r['next_fetch']}"
        else:
            due, key = False, None
        if due or not due_only:
            hit = sites.find(r["url"], methods)
            out.append({**dict(r), "hit": hit, "skip": None if hit else skip_reason(r["url"]),
                        "engines": sorted(engines[r["id"]]), "due": due, "key": key})
    return out


def scatter(rows):
    """Round-robin by domain, so parallel workers hit different sites."""
    by = defaultdict(list)
    for r in rows:
        by[r["domain"]].append(r)
    out, queues = [], sorted(by.values(), key=len, reverse=True)
    while queues:
        out += [q.pop(0) for q in queues]
        queues = [q for q in queues if q]
    return out


def sweep(con, version, reanalyse):
    """Due pages without a job of this scraper version. Only this version's jobs count, so a job failed by a bug
    is queued again once VERSION is bumped with the fix."""
    clear_refetch_dates(con)
    queued = {r["item_key"] for r in con.execute(
        "SELECT item_key FROM jobs WHERE task = ? AND version = ? AND status != 'skipped'", (TASK, version))}
    return [r["key"] for r in scatter(scrape_list(con)) if r["key"] not in queued]


def oxylabs_allowance():
    """The key, and how many Oxylabs page fetches this run may make."""
    return (config.secret(oxylabs.KEY), cfg()["max_oxylabs_per_run"]) if oxylabs.authorize() else (None, 0)


def setup(direct_only=False):
    return {"direct_only": direct_only}


def main_page(con, hit):
    """The page that holds a video's or thread's text (the one with its clean address, or the page that one is an alias
    of), or None if there is none yet."""
    return con.execute("SELECT t.* FROM pages p JOIN pages t ON t.id = COALESCE(p.alias_of, p.id) WHERE p.url_key = ?",
                       (urls.url_key(hit.address),)).fetchone()


def one_read(con, pages, ids, ctx):
    """A video or thread is read once in a run, whatever the number of its addresses among the pages: (read_as, done).
    read_as: per page id, the page whose fetch gives its outcome (itself, unless it shares another's). done: the
    outcomes known without a fetch: of what has its text already (store() makes the page its alias; None for the page
    that holds the text, when it came through another address since its job was queued), and of what this run asked for
    in vain (ctx.unread)."""
    read_as, done, first = {i: i for i in ids}, {}, {}
    for i in ids:
        if not (hit := sites.find(pages[i]["url"], ctx.sites)):
            continue
        main = main_page(con, hit)
        if main and main["id"] == i and main["status"] == "ok" and not main["next_fetch"]:   # set: refetched by hand
            done[i] = None
        elif main and main["id"] != i and main["current_version_id"]:
            done[i] = {"page_id": i, "status": "ok", "route": None, "http_status": None, "error": None, "cost": 0.0,
                       "final_url": main["url_key"], "extracted": {}, "body": None, "tried": [], "location": None}
        elif hit.address in ctx.unread:
            done[i] = {**ctx.unread[hit.address], "page_id": i, "cost": 0.0}
        else:
            read_as[i] = first.setdefault(hit.address, i)
    return read_as, done


def retry_skipped(con, dry_run=False):
    """Make the skipped pages of the scrape list that a site method now reads due again, by hand. The caller commits.
    With dry_run, only counts them. Returns {route: {pages, reads (distinct videos or threads not read yet), requests
    (at most), cost (USD, estimated)}}."""
    counts, reads = {}, set()
    for r in scrape_list(con, due_only=False):
        if not (r["hit"] and (r["status"] or "").startswith("skipped:")):
            continue
        m = r["hit"].method
        c = counts.setdefault(m.route, {"pages": 0, "reads": 0, "requests": 0, "cost": 0.0})
        c["pages"] += 1
        main = main_page(con, r["hit"])
        if r["hit"].address not in reads and not (main and main["current_version_id"]):
            reads.add(r["hit"].address)
            c["reads"] += 1
            c["requests"] += m.requests
            c["cost"] += m.requests * config.PROVIDER_PRICES["oxylabs"]["page"]
        if not dry_run:
            con.execute("UPDATE pages SET next_fetch = ? WHERE id = ?", (now(), r["id"]))
    return counts


def submit(con, ctx_args, jobs):
    """Fetch a claimed group in parallel, store each page and complete its job at once."""
    key, allowance = (None, 0) if ctx_args.get("direct_only") else oxylabs_allowance()
    ctx = ctx_args.get("ctx") or Context(con, key, allowance)
    ctx_args["ctx"] = ctx   # one context per run: robots.txt cache, Oxylabs allowance
    ids = [int(j["item_key"].split(":")[0]) for j in jobs]
    pages = {r["id"]: r for r in con.execute(
        f"SELECT * FROM pages WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()}
    read_as, done = one_read(con, pages, ids, ctx)
    con.commit()   # no transaction during the fetches

    def fetch_one(i):   # one page that raises (a bug, odd headers) must not take its claim down
        try:
            return fetch_page(pages[i], ctx)
        except Exception as e:
            return e
    to_fetch = [i for i, j in read_as.items() if i == j and i not in done]   # once a page, whatever its jobs
    with ThreadPoolExecutor(cfg()["workers"]) as pool:
        done.update(zip(to_fetch, pool.map(fetch_one, to_fetch)))
    ctx.unread |= {out["final_url"]: out for out in (done[i] for i in to_fetch) if isinstance(out, dict)
                   and sites.by_route(out["route"]) and out["status"] in ("gone", "blocked", "failed")}
    outcomes, paid = [], set()
    for i in ids:   # one read, paid once
        out = done[read_as[i]]
        if isinstance(out, dict) and read_as[i] in paid:
            out = {**out, "page_id": i, "cost": 0.0}
        paid.add(read_as[i])
        outcomes.append(out)
    counts = Counter()
    for job, out in zip(jobs, outcomes):
        if isinstance(out, Exception):
            jobqueue.item_failed(con, job, "fetch", out)
            counts["error"] += 1
            continue
        if out is None:
            jobqueue.complete(con, job, json.dumps({"status": "ok", "route": None}))
            counts["already read"] += 1
            continue
        jobqueue.add_usage(con, job["id"], cost=out["cost"])   # spent, even if storing fails
        if ctx.oxylabs.rejected and out["status"] != "ok" and (out["error"] or "").startswith(REFUSED):
            continue   # left running: released by the Stop below without using an attempt
        try:
            with db.savepoint(con):
                store(con, pages[int(job["item_key"].split(":")[0])], out)
                jobqueue.complete(con, job, json.dumps({"status": out["status"], "route": out["route"]}))
        except Exception as e:
            jobqueue.item_failed(con, job, "store", e)
            counts["error"] += 1
            continue
        counts[out["status"].split(":")[0]] += 1
    con.commit()
    print(f"[{TASK}] {len(jobs)} pages: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if e := ctx.oxylabs.rejected:
        alerts.key_rejected(con, "oxylabs", e)
        raise jobqueue.Stop(f"{REFUSED}: {e.reason} ({e}); " + ("its work waits until the plan renews or is raised"
                                                                 if e.reason == "quota used up" else "check oxylab_key"))
    if any(o["status"] == "ok" and (o["route"] or "").startswith("oxylabs") for o in outcomes if isinstance(o, dict)):
        alerts.key_ok(con, "oxylabs")


def register(direct_only=False):
    jobqueue.register(TASK, version=lambda con: VERSION, sweep=sweep, errors=(requests.RequestException,),
                      setup=lambda: setup(direct_only), submit=submit, poll=lambda con, ctx, ext, jobs: Counter())


register()
