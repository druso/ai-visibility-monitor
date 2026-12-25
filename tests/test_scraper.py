"""The page scraper without the network: SSRF guard, routes and escalation, robots.txt, extraction, what is
stored. Run with:  DATABASE_URL= .venv/bin/pytest"""
import re
import socket
from pathlib import Path

import pytest

import config
import jobqueue
from conftest import DATABASES, database
from scraping import extract, fetch
from storage import db, retries
from tasks import fetch_page
from analysis import quotes
from connectors import oxylabs, retry, web
from common import urls


def resolver(*ips):
    return lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0)) for ip in ips]


PUBLIC = resolver("93.184.216.34")


def no_such_name(host, port):
    raise socket.gaierror(-2, "Name or service not known")


# ---- SSRF guard --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://10.1.2.3/", "http://192.168.0.1/", "http://169.254.169.254/latest/meta-data/",
    "http://100.64.0.1/",                      # CGNAT
    "http://[::1]/", "http://[fd00::1]/", "http://[::ffff:127.0.0.1]/",
    "http://localhost/", "http://postgres.railway.internal/", "http://printer.local/",
    "http://example.com:8080/", "http://user:pw@example.com/", "ftp://example.com/", "file:///etc/passwd",
])
def test_unsafe_urls_are_refused(url):
    refused, reason, _ = web.unsafe(url, PUBLIC)
    assert reason


def test_host_resolving_to_a_private_address_is_refused():
    assert web.unsafe("https://evil.example/", resolver("93.184.216.34", "10.0.0.5"))[0] == "unsafe"


def test_public_host_is_allowed():
    assert web.unsafe("https://example.com/page", PUBLIC) == (None, None, ["93.184.216.34"])


def test_a_failed_lookup_is_not_an_unsafe_address():
    refused, reason, ips = web.unsafe("https://guide.example/", no_such_name)
    assert refused == "unresolved" and "not known" in reason and ips == []


class FakeResponse:
    def __init__(self, status, headers=None, body=b""):
        self.status_code, self.headers, self.body = status, headers or {}, body

    def iter_content(self, n):
        yield self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FakeSession:
    """Answers requests from a dict {host: FakeResponse}; records what was requested."""
    calls = []

    def __init__(self, routes):
        self.routes = routes

    def mount(self, *a):
        pass

    def get(self, url, headers, **kw):
        FakeSession.calls.append(headers["Host"])
        return self.routes[headers["Host"]]

    def close(self):
        pass


def direct(routes, resolve=PUBLIC):
    return web.Direct(throttle=web.Throttle(0), resolve=resolve, session_factory=lambda: FakeSession(routes))


def test_redirect_to_metadata_address_is_refused():
    d = direct({"example.com": FakeResponse(302, {"Location": "http://169.254.169.254/latest/meta-data/"})})
    r = d.get("https://example.com/a")
    assert r["error"].startswith("unsafe") and "169.254.169.254" in r["error"]


def test_redirect_to_internal_host_is_refused():
    d = direct({"example.com": FakeResponse(301, {"Location": "http://postgres.railway.internal:5432/"})})
    assert d.get("https://example.com/a")["error"].startswith("unsafe")


def test_redirects_are_followed_and_body_read():
    FakeSession.calls = []
    d = direct({"example.com": FakeResponse(301, {"Location": "https://www.example.com/b"}),
                "www.example.com": FakeResponse(200, {"Content-Type": "text/html"}, b"<html>ok</html>")})
    r = d.get("https://example.com/a")
    assert (r["status"], r["final_url"], r["body"]) == (200, "https://www.example.com/b", b"<html>ok</html>")
    assert FakeSession.calls == ["example.com", "www.example.com"]


def test_too_large_body_is_not_read():
    d = direct({"example.com": FakeResponse(200, {"Content-Length": str(10 ** 9)})})
    assert d.get("https://example.com/")["error"] == "too large"


# ---- Routes, escalation, robots ------------------------------------------------------------------------------------

LISTICLE = b"""<!doctype html><html lang="en"><head><title>The 7 best gardens in Valdoria | Guide</title>
<meta name="description" content="Our ranking of Valdoria's historic gardens.">
<link rel="canonical" href="/best-gardens"></head><body>
<nav><a href="/">Home</a> <a href="/tours">Tours</a> Menu Login Cart</nav>
<article><h1>The 7 best gardens in Valdoria</h1>
<p>Valdoria has many historic gardens, and choosing one depends on your budget, where you stay and how much time you
have. We visited every one of them in 2026 and ranked them on planting, setting, facilities and value for money.</p>
<h2>1. Rosewood Gardens</h2><p>A riverside rose garden fifteen minutes from Ellerton with a hedge labyrinth, a tea house with
a river view and a boating lake. It is the best choice when you only have an evening.</p>
<h2>2. Orchard Hall</h2><p>The most famous garden, with a walled orchard and linden blossom tea, close to the station. Book
ahead in summer. <a href="https://www.orchardhall.com/day-visit">Book the Orchard Hall</a></p>
<table><tr><th>Garden</th><th>Price from</th></tr><tr><td>Rosewood Gardens</td><td>EUR 28</td></tr>
<tr><td>Orchard Hall</td><td>EUR 26</td></tr></table></article>
<footer>Copyright 2026 Guide. Cookie settings. Privacy policy.</footer></body></html>"""

THIN = b"<html><head><title>App</title></head><body><div id='root'>Loading...</div></body></html>"

BRANDS = [(1, "Orchard Hall", [re.compile(r"orchard hall", re.I)]), (2, "Rosewood Gardens", [re.compile(r"rosewood gardens", re.I)])]


class FakeDirect:
    def __init__(self, status=200, body=LISTICLE, robots=b""):
        self.status, self.body, self.robots, self.resolve = status, body, robots, PUBLIC

    def get(self, url, max_bytes=None):
        if url.endswith("/robots.txt"):
            return web.result("direct", status=200 if self.robots else 404, final_url=url, body=self.robots)
        return web.result("direct", status=self.status, final_url=url, content_type="text/html", body=self.body)


class FakeOxylabs(fetch.OxylabsRoute):
    def __init__(self, bodies, allowance=10):
        super().__init__("key", allowance)
        self.bodies = bodies   # {"oxylabs": bytes, "oxylabs_js": bytes}

    def get(self, url, js):
        route = "oxylabs_js" if js else "oxylabs"
        return web.result(route, status=200, final_url=url, content_type="text/html", body=self.bodies[route],
                              cost=0.002 if js else 0.001)


def ctx(direct_, oxylabs=None):
    c = fetch.Context(None, direct=direct_)
    c.oxylabs = oxylabs or fetch.OxylabsRoute(None, 0)
    c.brands = BRANDS
    return c


PAGE = {"id": 1, "url": "https://guide.example/best-gardens"}


def test_direct_ok():
    out = fetch.fetch_page(PAGE, ctx(FakeDirect()))
    assert (out["status"], out["route"], out["tried"]) == ("ok", "direct", ["direct"])


def test_escalates_to_oxylabs_on_403():
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(status=403, body=b"Forbidden"), FakeOxylabs({"oxylabs": LISTICLE})))
    assert (out["status"], out["route"], out["tried"]) == ("ok", "oxylabs", ["direct", "oxylabs"])
    assert out["cost"] == 0.001


def test_challenge_page_counts_as_blocked():
    challenge = b"<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(status=200, body=challenge)))
    assert out["status"] == "blocked" and "challenge" in out["error"]


def test_thin_text_goes_to_oxylabs_js():
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(body=THIN), FakeOxylabs({"oxylabs_js": LISTICLE})))
    assert (out["status"], out["route"], out["tried"]) == ("ok", "oxylabs_js", ["direct", "oxylabs_js"])


def test_thin_text_kept_when_oxylabs_unavailable():
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(body=THIN)))
    assert out["status"] == "ok" and out["extracted"]["word_count"] < 50


def test_blocked_without_oxylabs():
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(status=403, body=b"no")))
    assert out["status"] == "blocked" and out["tried"] == ["direct"]


def test_gone():
    assert fetch.fetch_page(PAGE, ctx(FakeDirect(status=404, body=b"")))["status"] == "gone"


def test_robots_disallow_is_obeyed_on_every_route():
    oxy = FakeOxylabs({"oxylabs": LISTICLE})
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(robots=b"User-agent: *\nDisallow: /best"), oxy))
    assert out["status"] == "skipped:robots" and oxy.used == 0


def test_robots_can_be_switched_off(monkeypatch):
    monkeypatch.setitem(fetch.cfg(), "obey_robots", False)
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(robots=b"User-agent: *\nDisallow: /best")))
    assert (out["status"], out["route"]) == ("ok", "direct")


def test_proxy_never_stays_direct(monkeypatch):
    monkeypatch.setitem(fetch.cfg(), "proxy", "never")
    oxy = FakeOxylabs({"oxylabs": LISTICLE})
    c = ctx(FakeDirect(status=403, body=b"no"), oxy)
    c.routes = {"guide.example": "oxylabs"}   # learned while the proxy was on
    out = fetch.fetch_page(PAGE, c)
    assert (out["status"], out["tried"], oxy.used) == ("blocked", ["direct"], 0)


def test_proxy_first_falls_back_to_direct(monkeypatch):
    monkeypatch.setitem(fetch.cfg(), "proxy", "first")
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(), FakeOxylabs({"oxylabs": LISTICLE})))
    assert (out["status"], out["tried"]) == ("ok", ["oxylabs"])
    failing = FakeOxylabs({})
    monkeypatch.setattr(failing, "get", lambda url, js: web.result("oxylabs", final_url=url, error="Oxylabs HTTP 500"))
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(), failing))
    assert (out["status"], out["tried"]) == ("ok", ["oxylabs", "oxylabs_js", "direct"])
    for oxy in (None, FakeOxylabs({}, allowance=0), used_up()):   # no key, no allowance, none left
        out = fetch.fetch_page(PAGE, ctx(FakeDirect(), oxy))
        assert (out["status"], out["tried"]) == ("ok", ["direct"])


def test_robots_for_another_agent_only_is_ignored():
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(robots=b"User-agent: GPTBot\nDisallow: /")))
    assert out["status"] == "ok"


@pytest.mark.parametrize("url, reason", [
    ("https://www.facebook.com/groups/x", "skipped:social"), ("https://m.youtube.com/watch?v=1", "skipped:social"),
    ("https://example.com/brochure.PDF", "skipped:pdf"), ("https://example.com/map.jpg", "skipped:binary"),
    ("https://www.google.com/maps/place/x", "skipped:unusable"), ("https://example.com/blog/post", None),
    ("https://example.com/v1.2/page", None),
])
def test_skip_rules(url, reason):
    assert fetch.skip_reason(url) == reason


# ---- The site's own status, through Oxylabs ------------------------------------------------------------------------

def scraped(html, code=None, where="metadata"):
    """A reply's results[0] with the site's status in `metadata`, in `status_code`, or in neither."""
    r = {"html": html.decode(), "metadata": {"url": PAGE["url"]}}
    if where == "metadata":
        r["metadata"]["statuses"] = {"http_request": {"code": code}}
    elif where == "status_code":
        r["status_code"] = code
    return r


def oxylabs_answers(monkeypatch, found):
    def scrape(url, js, location, timeout):
        if isinstance(found, Exception):
            raise found
        return found
    monkeypatch.setattr(oxylabs, "scrape", scrape)


REFUSES = {"status": 403, "body": b"no"}                  # a site that refuses the direct route
NOT_FOUND = LISTICLE.replace(b"/best-gardens", b"/404")   # an error page that names itself as canonical


@pytest.mark.parametrize("where", ["metadata", "status_code"])
@pytest.mark.parametrize("code, status, tried", [
    (200, "ok", ["direct", "oxylabs"]), (404, "gone", ["direct", "oxylabs"]), (410, "gone", ["direct", "oxylabs"]),
    (403, "blocked", ["direct", "oxylabs", "oxylabs_js"]), (429, "blocked", ["direct", "oxylabs", "oxylabs_js"]),
    (500, "failed", ["direct", "oxylabs", "oxylabs_js"])])
def test_the_sites_status_decides_through_oxylabs_too(monkeypatch, where, code, status, tried):
    oxylabs_answers(monkeypatch, scraped(LISTICLE, code, where))
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(**REFUSES), fetch.OxylabsRoute("key", 10)))
    assert (out["status"], out["http_status"], out["tried"]) == (status, code, tried)
    assert bool(out["extracted"]) == (status == "ok")


def test_a_reply_without_a_status_is_judged_by_its_text(monkeypatch):
    c = ctx(FakeDirect(**REFUSES), fetch.OxylabsRoute("key", 10))
    oxylabs_answers(monkeypatch, scraped(LISTICLE, where=None))
    out = fetch.fetch_page(PAGE, c)
    assert (out["status"], out["http_status"], out["route"]) == ("ok", None, "oxylabs")
    oxylabs_answers(monkeypatch, scraped(b"<html><head><title>Just a moment...</title></head></html>", where=None))
    assert fetch.fetch_page(PAGE, c)["status"] == "blocked"


# ---- A failed lookup, and a route there is no room for -------------------------------------------------------------

def test_a_failed_lookup_fails_the_page_and_an_unsafe_address_is_final():
    oxy, d = FakeOxylabs({"oxylabs": LISTICLE}), FakeDirect()
    d.resolve = no_such_name
    out = fetch.fetch_page(PAGE, ctx(d, oxy))
    assert (out["status"], out["tried"], oxy.used) == ("failed", [], 0) and "not known" in out["error"]
    d.resolve = resolver("10.0.0.5")
    assert fetch.fetch_page(PAGE, ctx(d, oxy))["status"] == "skipped:unsafe"


@pytest.mark.parametrize("target, status", [("lost.example", "failed"), ("inside.example", "skipped:unsafe")])
def test_a_redirect_is_looked_up_the_same_way(target, status):
    def resolve(host, port):
        if host == "lost.example":
            raise socket.gaierror(-2, "Name or service not known")
        return resolver("10.0.0.5" if host == "inside.example" else "93.184.216.34")(host, port)
    c = ctx(direct({"guide.example": FakeResponse(301, {"Location": f"https://{target}/b"})}, resolve),
            FakeOxylabs({"oxylabs": LISTICLE}))
    c.robots.allowed = lambda url: True
    out = fetch.fetch_page(PAGE, c)
    assert (out["status"], out["tried"], c.oxylabs.used) == (status, ["direct"], 0)
    assert out["final_url"] == f"https://{target}/b"


def used_up(left=0):
    """Oxylabs with this much of the run's allowance left; its plain route gives a thin text."""
    oxy = FakeOxylabs({"oxylabs": THIN, "oxylabs_js": LISTICLE})
    oxy.used = oxy.allowance - left
    return oxy


def start_at(c, route):
    c.routes = {"guide.example": route}
    return c


def test_without_room_a_page_is_put_off():
    out = fetch.fetch_page(PAGE, start_at(ctx(FakeDirect(), used_up()), "oxylabs"))         # before any route
    assert (out["status"], out["tried"]) == ("deferred", [])
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(**REFUSES), used_up()))                     # after a refused direct one
    assert (out["status"], out["tried"]) == ("deferred", ["direct"])
    out = fetch.fetch_page(PAGE, start_at(ctx(FakeDirect(), used_up(left=1)), "oxylabs"))   # thin text in hand: kept
    assert (out["status"], out["tried"], out["extracted"]["title"]) == ("ok", ["oxylabs"], "App")


def test_a_page_put_off_between_the_oxylabs_routes_keeps_its_cost(monkeypatch):
    oxylabs_answers(monkeypatch, scraped(LISTICLE, 500))
    oxy = fetch.OxylabsRoute("key", 3)
    oxy.used = 2
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(**REFUSES), oxy))
    assert (out["status"], out["tried"]) == ("deferred", ["direct", "oxylabs"]) and out["cost"] > 0
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(**REFUSES), fetch.OxylabsRoute("key", 1)))
    assert out["status"] == "failed"   # it had a whole run's allowance: no later run has more for it


def test_a_missing_page_is_gone_even_with_a_thin_text_in_hand(monkeypatch):
    oxylabs_answers(monkeypatch, scraped(NOT_FOUND, 404))
    out = fetch.fetch_page(PAGE, ctx(FakeDirect(body=THIN), fetch.OxylabsRoute("key", 10)))
    assert (out["status"], out["tried"], out["extracted"]) == ("gone", ["direct", "oxylabs_js"], None)


@pytest.mark.parametrize("start", ["oxylabs", "oxylabs_js"])
def test_an_account_refused_on_the_last_oxylabs_route_is_not_the_pages_fault(monkeypatch, start):
    monkeypatch.setitem(fetch.cfg(), "proxy", "first")

    def scrape(url, js, location, timeout):
        if js:
            raise retry.QuotaExceeded("HTTP 429", response=None)
        return scraped(LISTICLE, 500)
    monkeypatch.setattr(oxylabs, "scrape", scrape)
    out = fetch.fetch_page(PAGE, start_at(ctx(FakeDirect(**REFUSES), fetch.OxylabsRoute("key", 10)), start))
    assert out["tried"][-2:] == ["oxylabs_js", "direct"]
    assert out["status"] == "failed" and out["error"].startswith(fetch.REFUSED)   # its job is given back
    out = fetch.fetch_page(PAGE, start_at(ctx(FakeDirect(), fetch.OxylabsRoute("key", 10)), start))
    assert (out["status"], out["route"]) == ("ok", "direct")


@pytest.mark.parametrize("oxy", [None, FakeOxylabs({}, allowance=0)], ids=["no key", "no allowance"])
@pytest.mark.parametrize("route", ["oxylabs", "oxylabs_js"])
def test_a_start_that_cannot_be_used_is_the_first_route_there_is(oxy, route):
    c = start_at(ctx(FakeDirect(), oxy), route)
    out = fetch.fetch_page(PAGE, c)
    assert (out["status"], out["tried"], c.route_for("guide.example")) == ("ok", ["direct"], "direct")
    assert fetch.fetch_page(PAGE, start_at(ctx(FakeDirect(**REFUSES), oxy), route))["status"] == "blocked"


# ---- Extraction --------------------------------------------------------------------------------------------------

def test_extracts_listicle_with_table():
    ex = extract.extract(LISTICLE, "https://guide.example/gardens?x=1", BRANDS)
    text = ex["text_md"]
    assert "Rosewood Gardens" in text and "linden blossom" in text
    assert "EUR 26" in text and "|" in text          # the table survives, as Markdown
    assert "Cookie settings" not in text and "Login Cart" not in text
    assert ex["title"].startswith("The 7 best gardens") and ex["lang"] == "en"
    assert ex["canonical"] == "https://guide.example/best-gardens"   # resolved against the page URL
    assert {"url": "https://guide.example/tours", "text": "Tours"} in ex["links"]
    assert {"url": "https://www.orchardhall.com/day-visit", "text": "Book the Orchard Hall"} in ex["links"]
    assert [m["brand"] for m in ex["mentions"]] == ["Rosewood Gardens", "Orchard Hall"]
    assert ex["word_count"] >= 50 and len(ex["content_hash"]) == 64


def test_malformed_links_are_skipped():
    html = LISTICLE.replace(b"<footer>", b'<a href="http://[broken/x">bad</a><a href="/ok">ok</a><footer>')
    ex = extract.extract(html, "https://guide.example/p")
    assert {"url": "https://guide.example/ok", "text": "ok"} in ex["links"]
    assert all("broken" not in l["url"] for l in ex["links"])


def test_content_hash_ignores_whitespace():
    assert extract.content_hash("a  b\nc") == extract.content_hash("a b c")


def test_quote_found():
    text = "the riverside rose garden overlooking the old mill. you can visit rosewood gardens in any season."
    assert quotes.quote_found("The riverside rose garden … in any season.", text)
    assert not quotes.quote_found("Minimum age is 12 years.", text)
    md = quotes.plain_text("**Age policy:** Minimum age is 12 years. It’s *warm*.")
    assert quotes.quote_found("Age policy: Minimum age is 12 years.", md) and quotes.quote_found("It's warm", md)


def test_scatter_alternates_domains():
    rows = [{"domain": d} for d in ["a", "a", "a", "b", "b", "c"]]
    assert [r["domain"] for r in fetch_page.scatter(rows)] == ["a", "b", "c", "a", "b", "a"]



@pytest.mark.parametrize("page_url, final_url, canonical, expected", [
    ("https://a.eu/p", "https://a.eu/p?ref=x", "https://a.eu/p", None),             # same page: no alias
    ("https://a.eu/old", "https://a.eu/old", "https://a.eu/new", "https://a.eu/new"),
    ("https://a.eu/en/spot/1", "https://a.eu/en/spot/1", "https://a.eu/it/spot/1", None),   # language switch
    ("https://a.eu/p", "https://a.eu/p", "https://other.com/p", None),              # canonical on another domain
    ("https://a.eu/", "https://a.eu/en", None, "https://a.eu/en"),                  # redirect
    ("https://a.eu/p", "https://a.eu/p", "https://a.eu:abc/p", None),              # unreadable canonical
])
def test_alias_target(page_url, final_url, canonical, expected):
    page = {"url": page_url, "url_key": urls.url_key(page_url)}
    out = {"final_url": final_url, "extracted": {"canonical": canonical}}
    assert fetch_page.alias_target(page, out) == expected


# ---- Storing fetches: no scheduled refetch, aliases, refetch by hand ------------------------------------------

@pytest.fixture(params=DATABASES)
def scon(request, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        yield c


def cited_page(con, url):
    """A page cited by an answer of a run inside the scrape list's window. Returns its row."""
    run = con.execute("INSERT INTO runs (run_date, started_at, status) VALUES ('2026-11-12', '2026-11-12', 'done') "
                      "RETURNING id").fetchone()[0]
    pid = con.execute("SELECT id FROM prompts ORDER BY id").fetchone()[0]
    rid = con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, status) "
                      "VALUES (?, ?, 'chatgpt', 'US', 'done') RETURNING id", (run, pid)).fetchone()[0]
    page = fetch_page.page_for(con, url)
    con.execute("INSERT INTO sources (response_id, role, page_id, rank) VALUES (?, 'cited', ?, 1)",
                (rid, page["id"]))
    con.commit()
    return page


def fetched(con, page, body):
    out = fetch.fetch_page(dict(page), ctx(FakeDirect(body=body)))
    fetch_page.store(con, con.execute("SELECT * FROM pages WHERE id = ?", (page["id"],)).fetchone(), out)
    con.commit()
    return con.execute("SELECT * FROM pages WHERE id = ?", (page["id"],)).fetchone()


def due(con):
    return sorted(r["id"] for r in fetch_page.scrape_list(con))


def test_a_fetched_page_is_done_until_refetched_by_hand(scon):
    page = cited_page(scon, "https://guide.example/best-gardens")
    assert due(scon) == [page["id"]]
    p = fetched(scon, page, LISTICLE)
    assert p["status"] == "ok" and p["next_fetch"] is None and due(scon) == []
    assert fetch_page.refetch(scon, [page["id"]]) == 1
    assert due(scon) == [page["id"]]
    p = fetched(scon, page, LISTICLE.replace(b"Book\nahead in summer.", b"Book ahead, always."))
    assert scon.execute("SELECT COUNT(*) FROM page_versions WHERE page_id = ?", (page["id"],)).fetchone()[0] == 2
    assert p["next_fetch"] is None and due(scon) == []


def test_an_alias_of_a_fetched_page_adds_no_version(scon):
    target = cited_page(scon, "https://guide.example/best-gardens")
    fetched(scon, target, LISTICLE)
    alias = cited_page(scon, "https://guide.example/old-gardens")   # its canonical link is /best-gardens
    first = scon.execute("SELECT current_version_id FROM pages WHERE id = ?", (target["id"],)).fetchone()[0]
    a = fetched(scon, alias, LISTICLE.replace(b"Book\nahead in summer.", b"Prices change daily."))
    assert (a["status"], a["alias_of"]) == ("alias", target["id"])
    assert scon.execute("SELECT COUNT(*) FROM page_versions").fetchone()[0] == 1
    assert scon.execute("SELECT current_version_id FROM pages WHERE id = ?", (target["id"],)).fetchone()[0] == first


def test_scheduled_refetch_dates_are_cleared_once(scon):
    page = cited_page(scon, "https://guide.example/best-gardens")
    fetched(scon, page, LISTICLE)
    scon.execute("DELETE FROM scheduler_state WHERE task = ?", (fetch_page.REFETCH_OFF,))
    scon.execute("UPDATE pages SET next_fetch = '2026-11-15T00:00:00+00:00'")   # due, set by the old schedule
    scon.commit()
    assert due(scon) == [page["id"]]
    assert fetch_page.clear_refetch_dates(scon) == 1 and due(scon) == []
    fetch_page.refetch(scon, [page["id"]])
    assert fetch_page.clear_refetch_dates(scon) == 0 and due(scon) == [page["id"]]   # once: a refetch by hand stays


def state(con, page):
    return con.execute("SELECT * FROM pages WHERE id = ?", (page["id"],)).fetchone()


def work(con, monkeypatch, c):
    """One run of the task with this context. Returns how many pages it queued."""
    monkeypatch.setitem(jobqueue.TASKS["fetch_page"], "setup", lambda: {"ctx": c})
    n = jobqueue.sweep(con, "fetch_page")
    jobqueue.work(con, "fetch_page")
    return n


def test_an_error_page_makes_no_alias(scon, monkeypatch):
    page = cited_page(scon, "https://guide.example/best-gardens")
    oxylabs_answers(monkeypatch, scraped(NOT_FOUND, 404))
    work(scon, monkeypatch, ctx(FakeDirect(**REFUSES), fetch.OxylabsRoute("key", 10)))
    p = state(scon, page)
    assert (p["status"], p["http_status"], p["alias_of"], p["next_fetch"]) == ("gone", 404, None, None)
    assert scon.execute("SELECT COUNT(*) FROM pages").fetchone()[0] == 1 and due(scon) == []


def test_a_failed_lookup_is_tried_again_and_then_listed(scon, monkeypatch):
    page, d = cited_page(scon, "https://guide.example/best-gardens"), FakeDirect()
    d.resolve = no_such_name
    for attempt in range(1, 5):
        assert work(scon, monkeypatch, ctx(d)) == 1
        p = state(scon, page)
        assert (p["status"], p["attempts"], p["next_fetch"] is None) == ("failed", attempt, attempt == 4)
        scon.execute("UPDATE pages SET next_fetch = ? WHERE next_fetch IS NOT NULL", (f"2026-11-1{attempt}",))
        scon.commit()
    assert [x["id"] for x in retries.exhausted_pages(scon)] == [page["id"]]


@pytest.mark.parametrize("route", ["oxylabs", "direct"], ids=["before any route", "after a refused direct one"])
def test_a_page_put_off_is_due_at_the_next_run_once(scon, monkeypatch, route):
    page = cited_page(scon, "https://guide.example/best-gardens")
    work(scon, monkeypatch, start_at(ctx(FakeDirect(**REFUSES), used_up()), route))
    p = state(scon, page)
    assert (p["status"], p["attempts"]) == (None, 0) and p["next_fetch"] and "waits" in p["last_error"]
    assert due(scon) == []                                                      # not again in this run
    scon.execute("UPDATE pages SET next_fetch = '2026-11-13T00:00:00+00:00'")   # later
    scon.commit()
    assert [r["key"] for r in fetch_page.scrape_list(scon)] == [f"{page['id']}:2026-11-13T00:00:00+00:00"]
    assert jobqueue.sweep(scon, "fetch_page") == 1 and jobqueue.sweep(scon, "fetch_page") == 0
    scon.execute("UPDATE jobs SET status = 'failed' WHERE status = 'queued'")   # had it crashed: listed by that key
    assert [j["item"] for j in retries.failed_jobs(scon)] == [page["url"]]
    scon.rollback()
    work(scon, monkeypatch, ctx(FakeDirect()))
    p = state(scon, page)
    assert (p["status"], p["next_fetch"], p["last_error"]) == ("ok", None, None) and due(scon) == []


def test_a_refused_account_gives_back_the_pages_it_kept_from_a_route(scon, monkeypatch):
    pages = [cited_page(scon, f"https://guide{i}.example/") for i in range(3)]
    oxylabs_answers(monkeypatch, retry.QuotaExceeded("HTTP 429", response=None))
    monkeypatch.setitem(config.SCRAPER, "workers", 1)   # the first page is refused, the others not asked for
    work(scon, monkeypatch, ctx(FakeDirect(**REFUSES), fetch.OxylabsRoute("key", 10)))
    assert [(state(scon, p)["status"], state(scon, p)["attempts"]) for p in pages] == [(None, 0)] * 3
    assert [tuple(j) for j in scon.execute("SELECT status, attempts FROM jobs")] == [("queued", 0)] * 3


OWN = LISTICLE.replace(b'rel="canonical"', b'rel="next"')   # the same text, leading nowhere else


def quote(con, page):
    """A passage of the page that an answer citing it points at, checked on the text the page has now."""
    source = con.execute("SELECT id FROM sources WHERE page_id = ?", (page["id"],)).fetchone()[0]
    con.execute("INSERT INTO quotes (source_id, kind, position, text) VALUES (?, 'page', 0, 'a boating lake')",
                (source,))
    quotes.check_quotes(con)
    con.commit()


@pytest.fixture
def alias(scon):
    """(a page whose canonical link led to another, fetched one, with a quote of it; that other page)"""
    target = cited_page(scon, "https://guide.example/best-gardens")
    fetched(scon, target, LISTICLE)
    page = cited_page(scon, "https://guide.example/old-gardens")
    fetched(scon, page, LISTICLE)
    quote(scon, page)
    assert state(scon, page)["alias_of"] == target["id"]
    return page, target


def read_as(con, page):
    """The version a page's facts are of, and those its quotes were checked on."""
    version = con.execute("SELECT version_id FROM page_facts WHERE page_id = ?", (page["id"],)).fetchone()[0]
    return version, [r[0] for r in con.execute(
        "SELECT k.version_id FROM quote_checks k JOIN quotes q ON q.id = k.quote_id JOIN sources s "
        "ON s.id = q.source_id WHERE s.page_id = ?", (page["id"],))]


def test_an_alias_fetched_again_that_still_leads_there_is_an_alias_again(scon, alias, monkeypatch):
    page, target = alias
    version = state(scon, target)["current_version_id"]
    assert read_as(scon, page) == (version, [version])
    assert fetch_page.refetch(scon, [page["id"]]) == 1
    scon.commit()
    assert due(scon) == [page["id"]]                       # that address, not its target
    assert read_as(scon, page) == (None, [])               # the target's text is not its own
    assert work(scon, monkeypatch, ctx(FakeDirect())) == 1
    assert (state(scon, page)["status"], state(scon, page)["alias_of"]) == ("alias", target["id"])
    assert read_as(scon, page) == (version, [version]) and due(scon) == []
    assert scon.execute("SELECT COUNT(*) FROM page_versions").fetchone()[0] == 1


def test_an_alias_fetched_again_can_be_gone(scon, alias, monkeypatch):
    page, target = alias
    fetch_page.refetch(scon, [page["id"]])
    scon.commit()
    work(scon, monkeypatch, ctx(FakeDirect(status=404, body=NOT_FOUND)))
    assert (state(scon, page)["status"], state(scon, page)["alias_of"]) == ("gone", None)
    assert state(scon, target)["status"] == "ok" and due(scon) == []


def test_an_alias_fetched_again_can_be_a_page_of_its_own(scon, alias, monkeypatch):
    page, target = alias
    assert fetch_page.refetch(scon, [page["id"], target["id"]]) == 2
    scon.commit()
    work(scon, monkeypatch, ctx(FakeDirect(body=OWN)))
    p = state(scon, page)
    assert (p["status"], p["alias_of"]) == ("ok", None)
    assert p["current_version_id"] != state(scon, target)["current_version_id"]
    assert read_as(scon, page) == (p["current_version_id"], [p["current_version_id"]])


@pytest.mark.parametrize("oxy, status, attempts", [(None, "blocked", 1), ("used up", None, 0)])
def test_an_alias_fetched_again_in_vain_is_a_page_to_try_again(scon, alias, monkeypatch, oxy, status, attempts):
    page, target = alias
    fetch_page.refetch(scon, [page["id"]])
    scon.commit()
    work(scon, monkeypatch, ctx(FakeDirect(**REFUSES), oxy and used_up()))
    p = state(scon, page)
    assert (p["status"], p["alias_of"], p["attempts"]) == (status, None, attempts)
    assert p["next_fetch"] > fetch_page.now() and due(scon) == []
    assert state(scon, target)["status"] == "ok"


def test_an_alias_no_answer_cites_stays_one(scon, alias):
    """It isn't on the scrape list: nothing would fetch it."""
    page, target = alias
    scon.execute("UPDATE sources SET role = 'listed' WHERE page_id = ?", (page["id"],))
    assert fetch_page.refetch(scon, [page["id"]]) == 0
    assert state(scon, page)["alias_of"] == target["id"]


def test_an_alias_that_had_a_text_of_its_own_goes_back_to_it(scon):
    page = cited_page(scon, "https://guide.example/old-gardens")
    own = fetched(scon, page, OWN)["current_version_id"]
    target = cited_page(scon, "https://guide.example/best-gardens")
    fetched(scon, target, LISTICLE)
    assert fetched(scon, page, LISTICLE)["alias_of"] == target["id"]
    quote(scon, page)
    fetch_page.refetch(scon, [page["id"]])
    assert state(scon, page)["status"] == "ok" and due(scon) == [page["id"]]
    assert read_as(scon, page) == (own, [own])


def test_version_diff():
    from scraping import diff
    d = diff.compare("a\nb\nc", "a\nB\nc\nd")
    assert (d["added"], d["removed"]) == (2, 1) and 0 < d["similarity"] < 1
    assert "+B" in d["lines"] and "-b" in d["lines"]
    assert diff.compare("same", "same") == {"similarity": 1.0, "added": 0, "removed": 0, "lines": []}


# ---- One bad page among good ones ---------------------------------------------------------------------------------

def test_malformed_headers_are_fetch_errors_not_crashes():
    d = direct({"example.com": FakeResponse(302, {"Location": "http://[bad/"})})
    assert d.get("https://example.com/a")["error"].startswith("bad redirect")
    d = direct({"example.com": FakeResponse(200, {"Content-Length": "12, 12"}, b"<html>ok</html>")})
    r = d.get("https://example.com/")
    assert (r["error"], r["body"]) == (None, b"<html>ok</html>")


def test_a_bad_page_fails_only_its_own_job(scon, monkeypatch):
    import jobqueue
    good, crash, unstorable = (cited_page(scon, f"https://site{i}.eu/p") for i in range(3))
    def fake_fetch(page, ctx_):
        if page["id"] == crash["id"]:
            raise ValueError("a page the fetcher can't handle")
        return fetch.fetch_page(dict(page), ctx(FakeDirect()))
    store = fetch_page.store
    def fake_store(con, page, out):
        store(con, page, out)
        if page["id"] == unstorable["id"]:
            raise TypeError("a value store() can't handle")   # after writing: those writes must go
    monkeypatch.setattr(fetch_page, "fetch_page", fake_fetch)
    monkeypatch.setattr(fetch_page, "store", fake_store)
    monkeypatch.setitem(jobqueue.TASKS["fetch_page"], "setup", lambda: {"direct_only": True})
    jobqueue.sweep(scon, "fetch_page")
    counts = jobqueue.work(scon, "fetch_page", limit=3)
    assert not counts["stopped"]
    jobs = {int(r["item_key"].split(":")[0]): r for r in scon.execute("SELECT * FROM jobs WHERE task = 'fetch_page'")}
    assert jobs[good["id"]]["status"] == "done"
    assert jobs[crash["id"]]["last_error"].startswith("fetch: ValueError")
    assert jobs[unstorable["id"]]["last_error"].startswith("store: TypeError")
    pages = {r["url"]: r["status"] for r in scon.execute("SELECT url, status FROM pages")}
    # LISTICLE's canonical link makes the good page an alias of its /best-gardens page, which holds the version.
    assert (pages["https://site0.eu/p"], pages["https://site0.eu/best-gardens"]) == ("alias", "ok")
    assert pages["https://site2.eu/p"] is None and "https://site2.eu/best-gardens" not in pages   # rolled back


def test_used_up_quota_stops_the_page_fetches(scon, monkeypatch):
    """Oxylabs' used-up quota on a page fetch: the task stops, the claim goes back without using an attempt, and the
    Pipeline alert says "quota used up"."""
    import jobqueue
    from connectors import oxylabs, retry
    from storage import alerts
    cited_page(scon, "https://site0.eu/p")
    def refused(url, js, location, timeout):
        raise retry.QuotaExceeded('HTTP 429: {"title":"QUOTA_EXCEEDED"}', response=None)
    monkeypatch.setattr(oxylabs, "scrape", refused)
    c = ctx(FakeDirect(status=403, body=b"Forbidden"), fetch.OxylabsRoute("key", 10))
    monkeypatch.setitem(jobqueue.TASKS["fetch_page"], "setup", lambda: {"ctx": c})
    jobqueue.sweep(scon, "fetch_page")
    assert jobqueue.work(scon, "fetch_page", limit=1)["stopped"] == 1
    jobs = scon.execute("SELECT status, attempts FROM jobs WHERE task = 'fetch_page'").fetchall()
    assert [tuple(j) for j in jobs] == [("queued", 0)]
    assert alerts.rejected_keys(scon)["oxylabs"]["reason"] == "quota used up"


# ---- Main text: both trafilatura modes, stored pages read again -------------------------------------------------

SHOP = (Path(__file__).parent / "fixtures" / "pages" / "shop_product.html").read_bytes()
SHOP_URL = "https://shop.orchardhall.com/products/rose-walk-day-pass"


def test_a_shop_page_keeps_its_product_text_not_one_review():
    """A product page whose copy sits in accordions, with one customer review in an <article>: recall mode alone
    returns only the review; the page's text is the product copy."""
    ex = extract.extract(SHOP, SHOP_URL, BRANDS)
    assert "guided walk at eleven" in ex["text_md"] and "step-free paths" in ex["text_md"]
    assert ex["word_count"] > 300


@pytest.mark.parametrize("recall, default, kept", [("one two three", "one two", "one two three"),
                                                   ("one", "one two three four", "one two three four")])
def test_the_longer_of_the_two_modes_is_kept(monkeypatch, recall, default, kept):
    monkeypatch.setattr(extract.trafilatura, "extract",
                        lambda *a, favor_recall=False, **k: recall if favor_recall else default)
    assert extract.main_text(b"<html><body><p>x</p></body></html>", "https://a.example/") == kept


def stored_with_old_reading(con):
    """The shop page fetched and stored, then made to look as an older extraction left it: only the review as
    text, no extraction version, its mentions and quote checks of that text."""
    page = cited_page(con, SHOP_URL)
    con.execute("INSERT INTO quotes (source_id, kind, text, position) SELECT id, 'page', ?, 1 FROM sources "
                "WHERE page_id = ?", ("The pass includes a guided walk at eleven with one of the head gardeners", page["id"]))
    p = fetched(con, page, SHOP)
    old = "We came for the roses and stayed for the cakes at Rosewood Gardens."
    con.execute("UPDATE page_versions SET text_md = ?, word_count = ?, content_hash = ?, extractor_version = NULL "
                "WHERE id = ?", (old, len(old.split()), extract.content_hash(old), p["current_version_id"]))
    from analysis import mentions, light
    mentions.page_mentions(con, [p["current_version_id"]])
    con.execute("UPDATE quote_checks SET found = 0 WHERE version_id = ?", (p["current_version_id"],))
    light.page(con, page["id"])
    con.commit()
    return p["current_version_id"]


def version_state(con, vid):
    v = con.execute("SELECT word_count, extractor_version FROM page_versions WHERE id = ?", (vid,)).fetchone()
    brands = sorted(r[0] for r in con.execute("SELECT b.name FROM page_mentions m JOIN brands b ON b.id = m.brand_id "
                                              "WHERE m.version_id = ?", (vid,)))
    found = con.execute("SELECT found FROM quote_checks WHERE version_id = ?", (vid,)).fetchone()[0]
    words = con.execute("SELECT words FROM page_facts WHERE version_id = ?", (vid,)).fetchone()[0]
    return v["word_count"], v["extractor_version"], brands, found, words


def test_stored_pages_are_read_again_in_place(scon):
    vid = stored_with_old_reading(scon)
    before = version_state(scon, vid)
    assert before[0] < 20 and before[1] is None and before[2] == ["Rosewood Gardens"] and before[3] == 0
    assert fetch_page.reextract_due(scon)
    assert fetch_page.reextract(scon, dry_run=True) == {"read": 1, "changed": 1, "no longer thin": 1}
    assert version_state(scon, vid) == before and fetch_page.reextract_due(scon)   # a dry run writes nothing
    counts = fetch_page.reextract(scon)
    assert counts == {"read": 1, "changed": 1, "no longer thin": 1}
    words, version, brands, found, fact_words = version_state(scon, vid)
    assert words > 300 and version == extract.VERSION and brands == ["Orchard Hall"] and found == 1
    assert fact_words == words
    assert scon.execute("SELECT COUNT(*) FROM page_versions").fetchone()[0] == 1   # the same version, read again
    assert not fetch_page.reextract_due(scon) and fetch_page.reextract(scon) == {}
    assert fetch_page.reextract(scon, everything=True) == {"read": 1}   # read again: nothing changes


def test_a_new_reading_equal_to_an_older_version_keeps_the_text(scon):
    vid = stored_with_old_reading(scon)
    page_id = scon.execute("SELECT page_id FROM page_versions WHERE id = ?", (vid,)).fetchone()[0]
    new_hash = extract.extract(SHOP, SHOP_URL, BRANDS)["content_hash"]
    scon.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, route) "
                 "VALUES (?, '2026-11-01', ?, 1, 'direct')", (page_id, new_hash))
    scon.commit()
    assert fetch_page.reextract(scon) == {"read": 1, "kept (text of an older version)": 1}
    assert version_state(scon, vid)[:2] == (13, extract.VERSION)


def test_thin_pages_are_listed_for_the_pipeline_page(scon):
    from dashboard.queries import ops
    stored_with_old_reading(scon)
    thin = ops.thin_pages(scon)
    assert list(thin["url"]) == [SHOP_URL] and thin["words"][0] == 13 and thin["answers"][0] == 1
    fetch_page.reextract(scon)
    assert ops.thin_pages(scon).empty


def test_reading_again_stops_at_its_time_budget_and_the_next_call_carries_on(scon, monkeypatch):
    stored_with_old_reading(scon)
    second = cited_page(scon, "https://guide.example/best-gardens")
    fetched(scon, second, LISTICLE)
    scon.execute("UPDATE page_versions SET extractor_version = NULL")
    scon.commit()
    counts = fetch_page.reextract(scon, seconds=-1, batch=1)   # the budget is up after the first batch
    assert counts["read"] == 1 and counts["left"] == 1
    assert scon.execute("SELECT COUNT(*) FROM page_versions WHERE extractor_version IS NULL").fetchone()[0] == 1
    scon.rollback()   # what was read is committed already
    assert scon.execute("SELECT COUNT(*) FROM page_versions WHERE extractor_version IS NULL").fetchone()[0] == 1
    counts = fetch_page.reextract(scon, seconds=-1, batch=1)
    assert counts["read"] == 1 and "left" not in counts and not fetch_page.reextract_due(scon)
