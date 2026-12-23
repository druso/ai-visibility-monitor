"""Fetch one page through its routes and extract it: skip rules (social hosts, files), robots.txt (on
every route, unless SCRAPER["obey_robots"] is off), then the routes in order (routes()): `direct` (connectors/web.py),
`oxylabs` and `oxylabs_js` (connectors/oxylabs.py, within this run's allowance). Runs in worker threads: no database. Context is built once per run, in the main thread."""
import re
import threading
from urllib.parse import urlsplit

import requests

import config
from common import urls
from common.urls import in_domains
from connectors import oxylabs, web
from connectors.retry import KeyRejected
from common.brands import load_brands
from scraping.extract import extract


FILE_TYPES = {"pdf": "skipped:pdf"} | {e: "skipped:binary" for e in (
    "jpg", "jpeg", "png", "gif", "webp", "svg", "mp4", "mp3", "zip", "doc", "docx", "xls", "xlsx", "ppt", "pptx")}


CHALLENGE = re.compile(r"just a moment\.\.\.|attention required|cf-chl-|captcha|access denied|are you a robot|"
                       r"enable javascript and cookies", re.I)


REFUSED = "Oxylabs refused the account"   # starts a page's error when the key was rejected or the quota used up


def cfg():
    return config.SCRAPER


def routes():
    """The routes in the order they are tried (SCRAPER["proxy"])."""
    return {"never": ["direct"], "fallback": ["direct", "oxylabs", "oxylabs_js"],
            "first": ["oxylabs", "oxylabs_js", "direct"]}[cfg()["proxy"]]


class OxylabsRoute:
    """The Oxylabs routes (connectors/oxylabs.py scrape(), without or with JavaScript rendering) with this run's
    allowance: spend is capped per run (max_oxylabs_per_run) and by the budgets (fetch_page's monthly one, Oxylabs'
    total). A rejected key or a used-up quota stops the run."""
    def __init__(self, key, allowance):
        self.key, self.allowance, self.lock = key, allowance, threading.Lock()
        self.used = 0
        self.rejected = None   # the retry.KeyRejected (or QuotaExceeded) when Oxylabs refuses the account: the run stops

    def available(self):
        return bool(self.key) and self.rejected is None and self.used < self.allowance

    def reserve(self):
        with self.lock:
            if not self.available():
                return False
            self.used += 1
            return True

    def get(self, url, js):
        route = "oxylabs_js" if js else "oxylabs"
        cost = oxylabs.PRICES["page_js" if js else "page"]
        try:
            r = oxylabs.scrape(url, js, cfg()["location"], cfg()["oxylabs_timeout_s"])
        except KeyRejected as e:
            self.rejected = e
            return web.result(route, final_url=url, error=f"{REFUSED}: {e.reason} ({e})")
        except oxylabs.ScrapeError as e:
            return web.result(route, final_url=url, error=str(e))
        except oxylabs.BadReply as e:
            return web.result(route, final_url=url, error=f"Oxylabs reply: {e}", cost=cost)
        except requests.RequestException as e:
            return web.result(route, final_url=url, error=f"{type(e).__name__}: {e}"[:300])
        html = r.get("html") or r.get("content") or ""
        status = r.get("status_code") or (200 if html else None)
        return web.result(route, status=status, final_url=(r.get("metadata") or {}).get("url") or url, cost=cost,
                          content_type="text/html", body=html.encode() if isinstance(html, str) else html)


def challenged(r):
    """A bot challenge or block page rather than the content: on an error status, anywhere in the start of the page;
    on a 200, only in its <title> (a real page may well mention captchas)."""
    head = r["body"][:20000].decode("utf-8", "replace")
    if (r["status"] or 0) >= 400:
        return bool(CHALLENGE.search(head))
    title = re.search(r"<title[^>]*>(.*?)</title>", head, re.I | re.S)
    return bool(title and CHALLENGE.search(title.group(1)))


def skip_reason(url):
    """Skip rules that need no fetch."""
    s = urlsplit(url)
    host = urls.domain(url)
    if in_domains(host, cfg()["skip_hosts"]):
        return "skipped:social"
    if host == "google.com" or host.endswith(".google.com"):
        return "skipped:unusable"
    ext = s.path.rsplit(".", 1)[-1].lower() if "." in s.path.rsplit("/", 1)[-1] else ""
    return FILE_TYPES.get(ext)


def fetch_page(page, ctx, start_route=None):
    """Fetch one page through its routes and extract it. Runs in a worker thread: no database. Returns an outcome
    dict for store()."""
    url, cost, tried = page["url"], 0.0, []
    out = {"page_id": page["id"], "status": None, "route": None, "http_status": None, "error": None, "cost": 0.0,
           "final_url": None, "extracted": None, "body": None, "tried": tried}
    if reason := skip_reason(url):
        return {**out, "status": reason}
    reason, _ = web.unsafe(url, ctx.direct.resolve)
    if reason:
        return {**out, "status": "skipped:unsafe", "error": reason}
    if cfg()["obey_robots"] and not ctx.robots.allowed(url):
        return {**out, "status": "skipped:robots"}
    order = routes()
    start = start_route or ctx.route_for(urls.domain(url))
    queue = order[order.index(start):] if start in order else order
    fallback = None   # a thin but usable result, kept in case no route does better
    i = 0
    while i < len(queue):
        route = queue[i]
        i += 1
        if route != "direct":
            if not ctx.oxylabs.reserve():
                continue
            r = ctx.oxylabs.get(url, js=route == "oxylabs_js")
        else:
            r = ctx.direct.get(url)
        cost += r["cost"]
        tried.append(route)
        out.update(route=route, http_status=r["status"], final_url=r["final_url"], cost=cost)
        if r["error"] and r["error"].startswith("unsafe"):
            return {**out, "status": "skipped:unsafe", "error": r["error"]}
        if r["error"] == "too large":
            return {**out, "status": "skipped:too_large"}
        if r["status"] in (404, 410):
            return {**out, "status": "gone"}
        challenge = bool(r["body"]) and challenged(r)
        if r["error"] or (r["status"] or 0) >= 400 or challenge:
            # Blocked (401/403/429, a challenge page) or failed (network error, other HTTP errors after the
            # retries): try the next route.
            out.update(status="blocked" if r["status"] in (401, 403, 429) or challenge else "failed",
                       error=r["error"] or f"HTTP {r['status']}" + (" (challenge page)" if challenge else ""))
            if ctx.oxylabs.rejected and "direct" not in queue[i:]:
                break
            continue
        ctype = r["content_type"].split(";")[0].strip().lower()
        if ctype and "html" not in ctype and "xml" not in ctype:
            return {**out, "status": "skipped:pdf" if "pdf" in ctype else "skipped:binary"}
        try:
            ex = extract(r["body"], r["final_url"] or url, ctx.brands)
        except Exception as e:   # untrusted HTML must not stop the run: this page fails, the others go on
            return {**out, "status": "failed", "error": f"extraction: {type(e).__name__}: {e}"[:300]}
        if ex["word_count"] < cfg()["min_words"] and route != "oxylabs_js":
            fallback = fallback or {**out, "status": "ok", "extracted": ex, "body": r["body"], "error": None}
            if "oxylabs_js" not in queue[i:]:
                break
            i = queue.index("oxylabs_js", i)   # thin text: a JavaScript page, so skip plain oxylabs
            continue
        return {**out, "status": "ok", "extracted": ex, "body": r["body"], "error": None}
    if fallback:
        return {**fallback, "cost": cost, "tried": tried}
    return {**out, "status": out["status"] or "blocked", "error": out["error"] or "no route available"}


class Context:
    """What a run's workers share: the fetchers, robots.txt cache, brands and each domain's starting route."""
    def __init__(self, con, oxylabs_key=None, oxylabs_allowance=0, direct=None):
        self.direct = direct or web.Direct()
        self.robots = web.Robots(self.direct)
        self.oxylabs = OxylabsRoute(oxylabs_key, oxylabs_allowance)
        self.brands = load_brands(con) if con else []
        self.routes = {r["domain"]: r["route"] for r in con.execute(
            "SELECT domain, route FROM domains WHERE route IS NOT NULL")} if con else {}

    def route_for(self, domain):
        for name, route in cfg()["domain_routes"].items():
            if in_domains(domain, [name]):
                return route
        return self.routes.get(domain, routes()[0])
