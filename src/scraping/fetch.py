"""Fetch one page and extract it. A page its site's method reads (sites.py) goes to that method; any other through skip
rules (social hosts, files), robots.txt (on every route, unless SCRAPER["obey_robots"] is off), then the routes in
order (routes()): `direct` (connectors/web.py), `oxylabs` and `oxylabs_js` (connectors/oxylabs.py, within this run's
allowance). Runs in worker threads: no database. Context is built once per run, in the main thread."""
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
from scraping import sites
from scraping.extract import extract


FILE_TYPES = {"pdf": "skipped:pdf"} | {e: "skipped:binary" for e in (
    "jpg", "jpeg", "png", "gif", "webp", "svg", "mp4", "mp3", "zip", "doc", "docx", "xls", "xlsx", "ppt", "pptx")}


CHALLENGE = re.compile(r"just a moment\.\.\.|attention required|cf-chl-|captcha|access denied|are you a robot|"
                       r"enable javascript and cookies", re.I)


REFUSED_ADDRESS = {"unsafe": "skipped:unsafe", "unresolved": "failed"}   # what web.unsafe() says -> the page's status


REFUSED = "Oxylabs refused the account"   # starts a page's error when the key was rejected or the quota used up


def cfg():
    return config.SCRAPER


def routes(oxy):
    """The routes that can be used, in the order they are tried (SCRAPER["proxy"]): `direct` alone when Oxylabs (an
    OxylabsRoute) has no key or no allowance at all."""
    order = {"never": ["direct"], "fallback": ["direct", "oxylabs", "oxylabs_js"],
             "first": ["oxylabs", "oxylabs_js", "direct"]}[cfg()["proxy"]]
    return order if oxy.key and oxy.allowance else ["direct"]


class OxylabsRoute:
    """The page requests to Oxylabs, of its two routes (get(): without or with JavaScript rendering) and of the site
    methods (call()), with this run's allowance (max_oxylabs_per_run). A rejected key or a used-up quota stops the
    run."""
    def __init__(self, key, allowance):
        self.key, self.allowance, self.lock = key, allowance, threading.Lock()
        self.used = 0
        self.rejected = None   # the retry.KeyRejected (or QuotaExceeded) when Oxylabs refuses the account: the run stops

    def reserve(self, n=1):
        """Room for n requests, all or none."""
        with self.lock:
            if not self.key or self.rejected is not None or self.used + n > self.allowance:
                return False
            self.used += n
            return True

    def give_back(self, n):
        with self.lock:
            self.used -= n

    def refused(self):
        return f"{REFUSED}: {self.rejected.reason} ({self.rejected})"

    def no_room(self):
        """The outcome of a page that reserve() refused: `deferred` to a run with requests left, or failed with the
        refusal of the account, which gives its job back."""
        if self.rejected:
            return {"status": "failed", "error": self.refused()}
        return {"status": "deferred", "error": "waits for a run with Oxylabs requests left"}

    def call(self, route, url, request, cost):
        """One request (a connector's function without arguments): (its reply, None), or (None, a failed result).
        cost: what a reply costs, an unreadable one too."""
        try:
            return request(), None
        except KeyRejected as e:
            self.rejected = e
            return None, web.result(route, final_url=url, error=self.refused())
        except oxylabs.ScrapeError as e:
            return None, web.result(route, final_url=url, error=str(e))
        except oxylabs.BadReply as e:
            return None, web.result(route, final_url=url, error=f"Oxylabs reply: {e}", cost=cost)
        except requests.RequestException as e:
            return None, web.result(route, final_url=url, error=f"{type(e).__name__}: {e}"[:300])

    def get(self, url, js):
        route = "oxylabs_js" if js else "oxylabs"
        cost = config.PROVIDER_PRICES["oxylabs"]["page_js" if js else "page"]
        r, failure = self.call(
            route, url, lambda: oxylabs.scrape(url, js, cfg()["location"], cfg()["oxylabs_timeout_s"]), cost)
        if failure:
            return failure
        html = r.get("html") or r.get("content") or ""
        return web.result(route, status=sites.http_code(r), final_url=(r.get("metadata") or {}).get("url") or url,
                          cost=cost, content_type="text/html", body=html.encode() if isinstance(html, str) else html)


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
    """Fetch one page by its site's method or through its routes, and extract it. Runs in a worker thread: no database.
    Returns an outcome dict for store()."""
    url, cost, tried = page["url"], 0.0, []
    out = {"page_id": page["id"], "status": None, "route": None, "http_status": None, "error": None, "cost": 0.0,
           "final_url": None, "extracted": None, "body": None, "tried": tried, "location": None}
    if hit := sites.find(url, ctx.sites):
        return {**out, **sites.fetch(hit, ctx.oxylabs, ctx.brands)}
    if reason := skip_reason(url):
        return {**out, "status": reason}
    refused, reason, _ = web.unsafe(url, ctx.direct.resolve)
    if refused:
        return {**out, "status": REFUSED_ADDRESS[refused], "error": f"{refused}: {reason}"}
    if cfg()["obey_robots"] and not ctx.robots.allowed(url):
        return {**out, "status": "skipped:robots"}
    order = routes(ctx.oxylabs)
    start = start_route or ctx.route_for(urls.domain(url))
    queue = order[order.index(start):]
    fallback = None   # a thin but usable result, kept in case no route does better
    waits = False     # a route was left out that a later run may have room for
    i = 0
    while i < len(queue):
        route = queue[i]
        i += 1
        if route != "direct":
            if not ctx.oxylabs.reserve():
                # A page that had a whole run's allowance to itself doesn't wait: no later run has more for it.
                asked = len([t for t in tried if t != "direct"])
                waits = waits or ctx.oxylabs.rejected is not None or asked < ctx.oxylabs.allowance
                continue
            r = ctx.oxylabs.get(url, js=route == "oxylabs_js")
            waits = waits or ctx.oxylabs.rejected is not None   # refused on this route: not the page's fault
        else:
            r = ctx.direct.get(url)
        cost += r["cost"]
        tried.append(route)
        out.update(route=route, http_status=r["status"], final_url=r["final_url"], cost=cost,
                   location=None if route == "direct" else cfg()["location"])
        if r["refused"]:   # a redirect's address: no other route is asked for it either
            out.update(status=REFUSED_ADDRESS[r["refused"]], error=r["error"])
            if fallback and r["refused"] == "unresolved":
                break
            return out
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
    return {**out, **ctx.oxylabs.no_room()} if waits else out


class Context:
    """What a run's workers share: the fetchers, robots.txt cache, brands, the site methods that are on and each
    domain's starting route."""
    def __init__(self, con, oxylabs_key=None, oxylabs_allowance=0, direct=None):
        self.direct = direct or web.Direct()
        self.robots = web.Robots(self.direct)
        self.oxylabs = OxylabsRoute(oxylabs_key, oxylabs_allowance)
        self.brands = load_brands(con) if con else []
        self.sites = sites.active()
        self.unread = {}   # clean address -> outcome, of the videos and threads this run asked for in vain
        self.routes = {r["domain"]: r["route"] for r in con.execute(
            "SELECT domain, route FROM domains WHERE route IS NOT NULL")} if con else {}

    def route_for(self, domain):
        """Where a domain's pages start: its set or learned route, or the first there is when that can't be used."""
        order = routes(self.oxylabs)
        start = next((route for name, route in cfg()["domain_routes"].items() if in_domains(domain, [name])),
                     self.routes.get(domain))
        return start if start in order else order[0]
