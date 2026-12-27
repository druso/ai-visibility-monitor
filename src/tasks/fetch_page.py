"""Fetch the pages AI answers cite, extract their main text, and keep each distinct version.

Queue task `fetch_page` (jobqueue.py, worked by tick.py): one job per page and due date. The scrape list is the
`pages` cited (not only listed) by answers collected on or after SCRAPER["since"],
minus aliases; a page is due when new, when a failed or blocked fetch's retry is due, when an earlier run had no
Oxylabs requests left for it, when made due by hand (refetch(): scraper.py --refetch / --refetch-page;
retry_skipped(): --retry-skipped), or when a new collection cites a page whose text is as old as
SCRAPER["refetch_days"] and ["refetch_domains"] say (light.awaited()): the citation waits for that fetch, and takes the
text there is whatever comes of it. Such a fetch that fails changes nothing and isn't retried. Each claimed group is
fetched in parallel (SCRAPER["workers"]), then stored.

A video or thread its site's method reads (scraping/sites.py) goes to that method, once whatever the number of its
addresses that are due (one_read()). Any other page: skip rules (social hosts, PDFs and other files) -> robots.txt
(SCRAPER["obey_robots"]) -> routes in order `direct` (requests, SSRF-checked on every redirect hop, pinned to the
checked IP, a delay per host) -> `oxylabs` (Web Scraper API, when direct is blocked) -> `oxylabs_js` (rendered, when
the text is too thin). A domain where direct was blocked twice starts at the route that worked (`domains.route`).
Extraction: trafilatura (main text as Markdown, tables kept) plus metadata, outbound links and a content hash. Fetch
errors are recorded on the page and retried by the sweep (SCRAPER["retry_after_days"]); they never
raise.

By hand: src/scraper.py. Fetching and extraction of one page: scraping/.
"""
import gzip
import json
import re
import traceback
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import requests

import config
from storage import alerts, config_tables, db
import jobqueue
from analysis import light
from common import urls
from connectors import oxylabs
from scraping.fetch import REFUSED, Context, cfg, fetch_page, skip_reason
from scraping import extract, sites


TASK = "fetch_page"


AGAIN_MARK = "again"   # in the key of a job that fetches a page again for a new citation (again_key())
# What such a fetch gave -> its name in the task's counts: the text the page had, another, none, a page that is gone,
# one that a rule forbids now, or an address that has become another page's.
AGAIN = {word: f"again, {word}" for word in ("same", "changed", "failed", "gone", "skipped", "moved")}

VERSION = "2"   # bump after fixing a scraper bug: jobs the bug failed are then queued again (see sweep())


def now(offset_days=0):
    return (datetime.now(timezone.utc) + timedelta(days=offset_days)).isoformat(timespec="seconds")


def refetch(con, page_ids=None):
    """Make fetched pages due now, by hand: the given ids, or every fetched page. An alias is asked for at its own
    address (leave_target()); an address of a video or thread counts as the page that holds its text. A new version, if
    the text changed, becomes the current one and is analysed like any new version. The caller commits. Returns the
    number of pages made due."""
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
    """Make an alias a page of its own again, due now, with the text it had itself, if any: its citations let go of its
    target's (light.let_go()). One that no answer cites stays an alias, since nothing would fetch it. Returns whether
    it left."""
    if not con.execute("SELECT 1 FROM sources s JOIN current_answers c ON c.answer_id = s.answer_id "
                       "WHERE s.page_id = ? AND s.role = 'cited' AND c.collected_on >= ? LIMIT 1",
                       (page["id"], cfg()["since"])).fetchone():
        return False
    con.execute("UPDATE pages SET alias_of = NULL, status = ?, next_fetch = ? WHERE id = ?",
                ("ok" if page["current_text_id"] else None, now(), page["id"]))
    light.let_go(con, page["id"], light.load(con))
    return True


def page_for(con, url):
    """The pages row for a URL (by url_key), created if new: a redirect or canonical target."""
    key = urls.url_key(url)
    row = con.execute("SELECT * FROM pages WHERE url_key = ?", (key,)).fetchone()
    if row:
        return row
    return con.execute("INSERT INTO pages (url_key, url, domain) VALUES (?,?,?) RETURNING *",
                       (key, urls.clean_url(url), urls.domain(url))).fetchone()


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


def _insert_text(con, page_id, ex, fetch):
    """A text of a page: ex, what extraction read; fetch, the columns that the fetch gave. Returns its id."""
    row = {"page_id": page_id, **fetch,
           **{k: ex[k] for k in ("content_hash", "title", "description", "site_name", "lang", "published", "modified",
                                 "word_count", "text_md")},
           "links": json.dumps(ex["links"], ensure_ascii=False), "meta_types": json.dumps(ex.get("meta_types") or []),
           "extractor_version": extract.VERSION}
    return con.execute(f"INSERT INTO page_texts ({', '.join(row)}) VALUES ({', '.join('?' * len(row))}) RETURNING id",
                       list(row.values())).fetchone()[0]


def store(con, page, out, setup=None, again=False):
    """Write one fetch's outcome: page state, a new version if the content is new (one the page had before becomes its
    current one again), its light analysis and that of the citations that waited for it (setup: light.load()), and what
    the domain taught us. again: a new citation had a page with a text fetched again. Unless it is gone, a fetch without
    a text then only leaves its reason. Returns, of such a page, what the fetch gave: a key of AGAIN. The caller
    commits."""
    ts, setup = now(), setup or light.load(con)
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
                if target["current_text_id"]:
                    # The page it points to is already fetched: done. Another version of a dynamic page fetched
                    # minutes later would only queue a second analysis of near-identical text. One that is to be fetched
                    # again was, just now.
                    if not (out["body"] and light.awaited(con, [target["id"]])):
                        light.page(con, target["id"], setup, new=True)
                        return "moved" if again else None
                    again = True
        ex = out["extracted"]
        row = con.execute("SELECT id FROM page_texts WHERE page_id = ? AND content_hash = ?",
                          (target["id"], ex["content_hash"])).fetchone()
        fetch = {"final_url": out["final_url"], "html_gz": gzip.compress(out["body"]), "route": out["route"],
                 "location": out["location"]}
        if row:
            text_id = row["id"]
            con.execute("UPDATE page_texts SET replaced_by = NULL WHERE id = ?", (text_id,))   # what the page says now
            # A stored page that other rules read, or none: today's instead, which today's rules read as this text.
            con.execute(f"UPDATE page_texts SET {', '.join(f'{k} = ?' for k in fetch)}, extractor_version = ? "
                        "WHERE id = ? AND (html_gz IS NULL OR extractor_version IS NULL OR extractor_version <> ?)",
                        (*fetch.values(), extract.VERSION, text_id, extract.VERSION))
        else:
            text_id = _insert_text(con, target["id"], ex, {"fetched_at": ts, **fetch})
        con.execute("UPDATE pages SET status = 'ok', route = ?, http_status = ?, last_fetched = ?, checked_at = ?, "
                    "next_fetch = NULL, attempts = 0, last_error = NULL, current_text_id = ? WHERE id = ?",
                    (out["route"], out["http_status"], ts, ts, text_id, target["id"]))
        light.page(con, target["id"], setup, new=True)   # and the pages that are aliases of it (this one included)
        if out["tried"][:1] == ["direct"] and out["route"] != "direct":
            learn_route(con, domain, out["route"])
        return ("same" if text_id == target["current_text_id"] else "changed") if again else None
    if again and status != "gone":
        con.execute("UPDATE pages SET last_fetched = ?, last_error = ? WHERE id = ?",
                    (ts, (out["error"] or status)[:1000], page["id"]))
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
    if page["current_text_id"]:
        light.page(con, page["id"], setup, new=True)   # the citations that waited for this fetch take the text there is
    return ("failed" if status in ("blocked", "failed") else status.split(":")[0]) if again else None


def give_up(con, page, setup, again):
    """Oxylabs has refused us for alerts.GIVE_UP_AFTER, and the page has waited as long: failed, with the reason, until
    someone has it tried again (storage/retries.py). One with a text that was to be fetched again keeps it, and its
    status. The caller commits."""
    entry = alerts.rejected_keys(con)["oxylabs"]
    error = f"Oxylabs has refused us since {entry['first'][:16]} UTC ({entry['reason']}: {entry['error']})"
    if not again:
        con.execute("UPDATE pages SET status = 'failed' WHERE id = ?", (page["id"],))
    con.execute("UPDATE pages SET last_fetched = ?, next_fetch = NULL, last_error = ? WHERE id = ?",
                (now(), error, page["id"]))
    if page["current_text_id"]:
        light.page(con, page["id"], setup, new=True)


def settle(con):
    """See that no citation waits for a fetch that won't come. A page whose job crashed out of its attempts was tried;
    then every page with a text gives it to its citations without one, but for those it is still to be fetched again
    for: not when it was fetched meanwhile, no answer that counts cites it any more, or the settings say never. One that
    raises is left as it was, for the next sweep, and the others go on (unsettled()). The caller commits."""
    waiting = set(light.without_text(con))
    if not waiting:
        return
    crashed = {r["item_key"]: r["last_error"] for r in con.execute(
        "SELECT item_key, last_error FROM jobs WHERE task = ? AND version = ? AND status = 'failed'", (TASK, VERSION))}
    for p in crashed and con.execute("SELECT id, next_fetch, last_fetched FROM pages WHERE current_text_id IS NOT NULL "
                                     "AND alias_of IS NULL").fetchall():
        key = f"{p['id']}:{p['next_fetch']}" if p["next_fetch"] else again_key(p)
        if key in crashed and p["id"] in waiting:
            con.execute("UPDATE pages SET last_fetched = ?, last_error = ? WHERE id = ?",
                        (now(), crashed[key], p["id"]))
    setup = light.load(con)
    for page_id in sorted(waiting - light.awaited(con, waiting)):
        try:
            with db.savepoint(con):
                light.page(con, page_id, setup, new=True)
        except db.TransactionLost:
            raise
        except Exception:
            traceback.print_exc()
            print(f"[{TASK}] page {page_id}: its citations could not take its text; tried again at the next sweep.")


def unsettled(con):
    """The pages whose text a citation should have and doesn't: settle() met an error on them. Asked after the work."""
    waiting = set(light.without_text(con))
    return sorted(waiting - light.awaited(con, waiting)) if waiting else []


def stale(con, where="1 = 1", params=(), after=0):
    """The ids of the page texts whose stored page was read by other extraction rules than today's, above `after`.
    where, params: which of them, on page_texts v."""
    return [r[0] for r in con.execute(
        "SELECT v.id FROM page_texts v WHERE v.html_gz IS NOT NULL AND v.replaced_by IS NULL "
        "AND (v.extractor_version IS NULL OR v.extractor_version <> ?) "
        f"AND v.id > ? AND {where} ORDER BY v.id", [extract.VERSION, after, *params])]


def read_again(con, text_id, setup, request, reading=()):
    """Read the stored page of a text again with today's rules, for a request: a site method's reply with that method, on
    or off, and any other as HTML. Another text becomes a row of its own (or the row of the page that has it already),
    with the date and the route of the fetch; it takes over the stored page, the old one points to it (replaced_by), and
    the citations read with the old one follow (light.text_replaced()). The same text only gets today's version. A row
    that has it already with a stored page of its own, still to be read again, is read first (reading: the texts being
    read now): what that page says may be another text. Makes no request. The caller commits. Returns the counts."""
    v = con.execute("SELECT v.*, p.url FROM page_texts v JOIN pages p ON p.id = v.page_id WHERE v.id = ?",
                    (text_id,)).fetchone()
    if v["html_gz"] is None or v["extractor_version"] == extract.VERSION:   # read before another text of its page
        return Counter()
    try:
        body, method = gzip.decompress(v["html_gz"]), sites.by_route(v["route"])
        ex = sites.read(method, body) if method else extract.extract(body, v["final_url"] or v["url"])
    except Exception as e:   # one bad stored page must not stop the others
        print(f"[{TASK}] page text {text_id}: extraction failed ({type(e).__name__}: {e}); left as it was.")
        return Counter({"pages not read": 1})
    counts = Counter({"pages read": 1})
    if ex["content_hash"] == v["content_hash"]:
        con.execute("UPDATE page_texts SET extractor_version = ? WHERE id = ?", (extract.VERSION, text_id))
        return counts
    known = con.execute("SELECT id FROM page_texts WHERE page_id = ? AND content_hash = ?",
                        (v["page_id"], ex["content_hash"])).fetchone()
    if known and known["id"] in reading:   # the two stored pages give each other's text: this one keeps its own
        con.execute("UPDATE page_texts SET extractor_version = ? WHERE id = ?", (extract.VERSION, text_id))
        return counts
    counts["page texts changed"] += 1
    if v["word_count"] < cfg()["min_words"] <= ex["word_count"]:
        counts["pages no longer thin"] += 1
    elif ex["word_count"] < cfg()["min_words"] <= v["word_count"]:
        counts["pages now thin"] += 1
    if known:   # as another fetch gave it, or an earlier reading that this one goes back to
        new = known["id"]
        if stale(con, "v.id = ?", (new,)):
            counts += read_again(con, new, setup, request, (*reading, text_id))
        con.execute("UPDATE page_texts SET replaced_by = NULL WHERE id = ?", (new,))
        con.execute("UPDATE page_texts SET html_gz = ?, final_url = ?, route = ?, location = ?, extractor_version = ? "
                    "WHERE id = ? AND html_gz IS NULL",
                    (v["html_gz"], v["final_url"], v["route"], v["location"], extract.VERSION, new))
    else:
        new = _insert_text(con, v["page_id"], ex, {k: v[k] for k in ("fetched_at", "final_url", "html_gz", "route",
                                                                     "location")})
    con.execute("UPDATE page_texts SET replaced_by = ?, html_gz = NULL WHERE id = ?", (new, text_id))
    con.execute("UPDATE pages SET current_text_id = ? WHERE id = ? AND current_text_id = ?",
                (new, v["page_id"], text_id))
    light.text_replaced(con, text_id, new, setup, request)
    return counts


def learn_route(con, domain, route):
    """Direct was blocked and an Oxylabs route worked: after the second time, the domain starts there."""
    con.execute("INSERT INTO domains (domain, blocked_count) VALUES (?, 1) "
                "ON CONFLICT (domain) DO UPDATE SET blocked_count = domains.blocked_count + 1", (domain,))
    con.execute("UPDATE domains SET route = ? WHERE domain = ? AND blocked_count >= 2 AND route IS NULL",
                (route, domain))


def again_key(page):
    """The job key of a page fetched again for a new citation: one per time it was last tried."""
    return f"{page['id']}:{AGAIN_MARK}:{page['last_fetched']}"


def scrape_list(con, due_only=True):
    """Pages on the scrape list: cited (not only listed), themselves or through an alias, in answers collected since
    SCRAPER["since"] (a collection under way included), not aliases. With due_only, only those to fetch now. Each row has
    its site method's Hit (or None), its skip reason (or None), the answers and engines using it, and its job key (page
    id and due date; again_key() when a new citation has it fetched again)."""
    rows = con.execute(
        "SELECT p.id, p.url, p.url_key, p.domain, p.status, p.next_fetch, p.last_fetched, "
        "COUNT(DISTINCT s.answer_id) AS answers, MAX(c.collected_on) AS last_used "
        "FROM sources s JOIN pages a ON a.id = s.page_id JOIN pages p ON p.id = COALESCE(a.alias_of, a.id) "
        "JOIN current_answers c ON c.answer_id = s.answer_id "
        "WHERE s.role = 'cited' AND c.collected_on >= ? AND p.alias_of IS NULL "
        "GROUP BY p.id, p.url, p.url_key, p.domain, p.status, p.next_fetch, p.last_fetched ORDER BY p.id",
        (cfg()["since"],)).fetchall()
    engines = defaultdict(set)
    for r in con.execute("SELECT DISTINCT COALESCE(p.alias_of, p.id) AS page_id, c.engine FROM sources s "
                         "JOIN pages p ON p.id = s.page_id JOIN current_answers c ON c.answer_id = s.answer_id "
                         "WHERE s.role = 'cited'"):
        engines[r["page_id"]].add(r["engine"])
    t, methods, awaited = now(), sites.active(), light.awaited(con, light.without_text(con))
    out = []
    for r in rows:
        status = r["status"]
        if r["id"] in awaited and not r["next_fetch"]:
            due, key = True, again_key(r)
        elif status is None:   # with a date: put off by an earlier run, or an alias to ask for itself (refetch())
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


def sweep(con):
    """The jobs of the due pages that have none of this scraper version. Only this version's jobs count, so a job failed
    by a bug is queued again once VERSION is bumped with the fix. First, the citations that wait for no fetch any more
    take their page's text (settle())."""
    settle(con)
    queued = {r["item_key"] for r in con.execute(
        "SELECT item_key FROM jobs WHERE task = ? AND version = ? AND status != 'skipped'", (TASK, VERSION))}
    return [(r["key"], VERSION) for r in scatter(scrape_list(con)) if r["key"] not in queued]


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


def one_read(con, pages, ids, ctx, again=()):
    """A video or thread is read once in a run, whatever the number of its addresses among the pages: (read_as, done).
    read_as: per page id, the page whose fetch gives its outcome (itself, unless it shares another's). done: the
    outcomes known without a fetch: of what has its text already (store() makes the page its alias; None for the page
    that holds the text, when it came through another address since its job was queued), and of what this run asked for
    in vain (ctx.unread). again: the pages to fetch again though they have a text."""
    read_as, done, first = {i: i for i in ids}, {}, {}
    for i in ids:
        if not (hit := sites.find(pages[i]["url"], ctx.sites)):
            continue
        main = main_page(con, hit)
        if main and main["id"] == i and main["status"] == "ok" and i not in again and \
                not main["next_fetch"]:   # set: refetched by hand
            done[i] = None
        elif main and main["id"] != i and main["current_text_id"]:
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
        if r["hit"].address not in reads and not (main and main["current_text_id"]):
            reads.add(r["hit"].address)
            c["reads"] += 1
            c["requests"] += m.requests
            c["cost"] += m.requests * config.PROVIDER_PRICES["oxylabs"]["page"]
        if not dry_run:
            con.execute("UPDATE pages SET next_fetch = ? WHERE id = ?", (now(), r["id"]))
    return counts


def submit(con, ctx_args, jobs):
    """Fetch a claimed group in parallel, store each page and complete its job at once. Returns how many pages were
    fetched again for a new citation, by outcome (AGAIN)."""
    key, allowance = (None, 0) if ctx_args.get("direct_only") else oxylabs_allowance()
    ctx = ctx_args.get("ctx") or Context(con, key, allowance)
    ctx_args["ctx"] = ctx   # one context per run: robots.txt cache, Oxylabs allowance
    ids = [int(j["item_key"].split(":")[0]) for j in jobs]
    pages = {r["id"]: r for r in con.execute(
        f"SELECT * FROM pages WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()}
    again = {i for i, j in zip(ids, jobs) if f":{AGAIN_MARK}:" in j["item_key"]}
    if again:   # still so? The page may have been fetched through another address, or the settings changed
        again = {i for i in light.awaited(con, again) if not pages[i]["next_fetch"]}
        for i, job in zip(ids, jobs):
            if f":{AGAIN_MARK}:" in job["item_key"] and not (i in again and job["item_key"] == again_key(pages[i])):
                jobqueue.skip(con, job)
        jobs = jobqueue.still_running(con, [j["id"] for j in jobs])
        ids = [int(j["item_key"].split(":")[0]) for j in jobs]
    read_as, done = one_read(con, pages, ids, ctx, again)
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
    counts, came, refused, setup = Counter(), Counter(), [], light.load(con)
    for i, job, out in zip(ids, jobs, outcomes):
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
            refused.append((i, job))   # left running: released by the Stop below without using an attempt
            continue
        if i in again and out["status"] == "deferred":   # its citations wait on
            jobqueue.put_off(con, job["id"], config.TICK["time_budget_s"])
            counts["deferred"] += 1
            continue
        try:
            with db.savepoint(con):
                gave = store(con, pages[i], out, setup, again=i in again)
                jobqueue.complete(con, job, json.dumps({"status": out["status"], "route": out["route"]}))
        except Exception as e:
            jobqueue.item_failed(con, job, "store", e)
            counts["error"] += 1
            continue
        counts[out["status"].split(":")[0]] += 1
        if gave:
            came[AGAIN[gave]] += 1
    con.commit()
    print(f"[{TASK}] {len(jobs)} pages: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    if e := ctx.oxylabs.rejected:
        alerts.key_rejected(con, "oxylabs", e)
        given_up = refused_too_long(con, [job for _, job in refused])
        for i, job in refused:
            if job["id"] in given_up:
                try:
                    with db.savepoint(con):
                        give_up(con, pages[i], setup, i in again)
                        jobqueue.complete(con, job, json.dumps({"status": "failed", "route": None}))
                except Exception as e:
                    jobqueue.item_failed(con, job, "give up", e)
                    continue
                if i in again:
                    came[AGAIN["failed"]] += 1
        con.commit()
        if given_up:
            print(f"[{TASK}] {len(given_up)} pages given up: Oxylabs has refused us for {alerts.GIVE_UP_AFTER.days} "
                  "days.")
            if len(given_up) == len(refused):   # the next group: what needs no Oxylabs is fetched, and nothing is asked
                return came
        raise jobqueue.Stop(f"{REFUSED}: {e.reason} ({e}); " + (
            "its work waits until the plan renews or is raised" if e.reason == "quota used up" else "check oxylab_key"),
            came)
    if any(o["status"] == "ok" and (o["route"] or "").startswith("oxylabs") for o in outcomes if isinstance(o, dict)):
        alerts.key_ok(con, "oxylabs")
    return came


def refused_too_long(con, jobs):
    """The ids of these jobs, which Oxylabs refuses now, that are given up: it has refused us for alerts.GIVE_UP_AFTER
    and they have waited as long. None while the pipeline is paused: that is no refusal."""
    if alerts.refused_for(con, "oxylabs") < alerts.GIVE_UP_AFTER or not config_tables.scheduler_enabled(con):
        return set()
    before = (datetime.now(timezone.utc) - alerts.GIVE_UP_AFTER).strftime("%Y-%m-%d %H:%M:%S")
    return {j["id"] for j in jobs if j["created_at"] <= before}


def fetched_again(counts):
    """Take what submit() returned out of the counts, as a sentence for the summary: "42 pages fetched again: 31 same,
    10 changed, 1 failed"; None when there is none."""
    n = {word: counts.pop(key) for word, key in AGAIN.items() if key in counts}
    total = sum(n.values())
    return f"{total} page{'s' * (total != 1)} fetched again: " + ", ".join(f"{v} {k}" for k, v in n.items()) \
        if total else None


def register(direct_only=False):
    jobqueue.register(TASK, version=lambda con: VERSION, sweep=sweep, errors=(requests.RequestException,),
                      setup=lambda: setup(direct_only), submit=submit, poll=lambda con, ctx, ext, jobs: Counter())


register()
