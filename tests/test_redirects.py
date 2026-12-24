"""Google's source redirects (google.com/goto): recorded by extraction, looked up by collection/redirects.py, then the
answer is extracted again. No network: the direct route and Oxylabs are faked."""
import gzip
import json

import pytest
import requests

import config
from collection import redirects
from connectors import oxylabs, retry, web
from conftest import DATABASES, database, external
from extraction import parsers, store
from extraction.parsers import google
from storage import db

GOTO = "https://www.google.com/goto?url="
A, B = GOTO + "tokenA", GOTO + "tokenB"
PAGE_A, PAGE_B = "https://gardenguide.example/orchard-hall#:~:text=rose%20walk", "https://ellerton.example/visit"
REAL = "https://valdoria.example/gardens"
TEXT = "Orchard Hall is open from 8 AM. Rosewood Gardens has a rose walk."


def reply(*citations, links=()):
    return {"results": [{"json": {"response_text": TEXT, "links": list(links),
                                  "citations": [{"text": t, "urls": list(us)} for t, us in citations]}}]}


MIXED = reply(("Orchard Hall is open from 8 AM.", [A, REAL]), ("Rosewood Gardens has a rose walk.", [B]),
              links=[{"url": A, "text": "Orchard Hall guide", "publisher": "Garden Guide"}])


class Direct:
    """The direct route: {redirect: hop result}; counts the requests."""
    def __init__(self, hops):
        self.hops, self.calls, self.robots = hops, [], b"User-agent: *\nDisallow: /search\nDisallow: /goto?\n"

    def get(self, url, max_bytes=None):
        assert url == "https://www.google.com/robots.txt"
        external("robots.txt")
        return web.result("direct", status=200, final_url=url, body=self.robots)

    def hop(self, url):
        self.calls.append(url)
        return {"status": 302, "location": None, "error": None, **self.hops[url]}


def to(url):
    return {"location": url}


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    monkeypatch.setattr(oxylabs, "authorize", lambda: False)
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", False)
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        run = c.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES "
                        "('2026-11-10', 'oxylabs', '2026-11-10T00:00:00+00:00', 'done') RETURNING id").fetchone()[0]
        prompt = c.execute("SELECT id FROM prompts ORDER BY id LIMIT 1").fetchone()[0]
        for i, raw in ((1, MIXED), (2, reply(("Orchard Hall is open from 8 AM.", [A])))):
            c.execute("INSERT INTO responses (id, run_id, prompt_id, engine, location, sample_no, status, raw_json) "
                      "VALUES (?, ?, ?, 'google_ai_mode', 'US', ?, 'done', ?)",
                      (i, run, prompt, i, gzip.compress(json.dumps(raw).encode())))
            store.extract(c, i, "google_ai_mode", "oxylabs", raw)
        c.commit()
        yield c


def urls_of(con, response_id):
    return [r[0] for r in con.execute(
        "SELECT su.url FROM sources s JOIN source_urls su ON su.source_id = s.id WHERE s.response_id = ? "
        "ORDER BY s.rank", (response_id,))]


def states(con, response_id):
    return [tuple(r) for r in con.execute("SELECT url, status, attempts FROM source_redirects WHERE response_id = ? "
                                          "ORDER BY id", (response_id,))]


def test_extraction_records_redirects_and_keeps_the_real_urls(con):
    assert urls_of(con, 1) == [REAL] and urls_of(con, 2) == []
    assert states(con, 1) == [(A, "pending", 0), (B, "pending", 0)]


def test_resolved_redirects_become_sources(con):
    kept = con.execute("SELECT id FROM sources WHERE response_id = 1").fetchone()[0]
    counts = redirects.resolve(con, direct=Direct({A: to(PAGE_A), B: to(PAGE_B)}))
    assert counts == {"resolved": 3, "left": 0}
    assert urls_of(con, 1) == [PAGE_A, REAL, PAGE_B] and urls_of(con, 2) == [PAGE_A]
    assert kept in {r[0] for r in con.execute("SELECT id FROM sources WHERE response_id = 1")}   # its id survives
    first = con.execute("SELECT id, title, source_name FROM sources WHERE response_id = 1 AND rank = 1").fetchone()
    assert tuple(first)[1:] == ("Orchard Hall guide", "Garden Guide")
    assert {tuple(r) for r in con.execute("SELECT kind, text FROM quotes WHERE source_id = ?", (first[0],))} == {
        ("answer", "Orchard Hall is open from 8 AM."), ("page", "rose walk")}
    assert con.execute("SELECT COUNT(*) FROM source_facts").fetchone()[0] == 4   # light analyses follow
    # Offline from here on: a re-extraction reads the stored targets.
    store.extract_all(con, force=True)
    assert urls_of(con, 1) == [PAGE_A, REAL, PAGE_B]
    assert redirects.resolve(con, direct=Direct({})) == {}


def test_the_brands_of_what_the_answer_shows_follow(con):
    """An older parser read no products: the extraction that follows a redirect does, and their brands are matched."""
    raw = reply(("Orchard Hall is open from 8 AM.", [A]))
    raw["results"][0]["json"]["products"] = {"items": [{"title": "Orchard Hall Seed Box"}]}
    con.execute("UPDATE responses SET raw_json = ? WHERE id = 2", (gzip.compress(json.dumps(raw).encode()),))
    redirects.resolve(con, direct=Direct({A: to(PAGE_A), B: to(PAGE_B)}))
    assert [r[0] for r in con.execute("SELECT b.name FROM product_brands j JOIN brands b ON b.id = j.brand_id")] == [
        "Orchard Hall"]


def test_a_dead_redirect_fails_after_its_attempts(con):
    direct = Direct({A: to(PAGE_A), B: {"status": 200}})
    for attempt in (1, 2, 3):
        redirects.resolve(con, direct=direct)
        assert states(con, 1)[1] == (B, "pending" if attempt < 3 else "failed", attempt)
    assert direct.calls.count(A) == 2 and direct.calls.count(B) == 3
    assert redirects.resolve(con, direct=direct) == {}
    store.extract_all(con, force=True)
    assert urls_of(con, 1) == [PAGE_A, REAL] and states(con, 1)[1] == (B, "failed", 3)


@pytest.mark.parametrize("refusal", [{"status": 429}, to("https://www.google.com/sorry/index?continue=x")])
def test_google_refusing_without_oxylabs_uses_no_attempt(con, refusal):
    direct = Direct({A: refusal, B: refusal})
    assert redirects.resolve(con, direct=direct) == {"left": 3}
    assert len(direct.calls) == 1 and all(s[2] == 0 for s in states(con, 1) + states(con, 2))


def test_oxylabs_takes_over_when_google_refuses(con, monkeypatch):
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)

    def scrape(url, js, location, timeout):
        if url == B:
            raise oxylabs.ScrapeError("Oxylabs HTTP 500")
        return {"metadata": {"url": PAGE_A}}
    monkeypatch.setattr(oxylabs, "scrape", scrape)
    direct = Direct({A: {"status": 429}})
    assert redirects.resolve(con, direct=direct) == {"resolved": 2, "to retry": 1, "left": 1}
    assert len(direct.calls) == 1 and urls_of(con, 2) == [PAGE_A]
    spent = con.execute("SELECT SUM(cost) FROM source_redirects").fetchone()[0]
    assert spent == pytest.approx(2 * config.PROVIDER_PRICES["oxylabs"]["page"])   # the failure is free


def test_by_default_robots_txt_is_obeyed_and_nothing_is_lost(con, monkeypatch):
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", True)
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "scrape", lambda *a: pytest.fail("not through the proxy either"))
    direct = Direct({A: to(PAGE_A), B: to(PAGE_B)})
    for proxy in config.PROXY:
        monkeypatch.setitem(config.REDIRECTS, "proxy", proxy)
        assert redirects.resolve(con, direct=direct) == {"not looked up (robots.txt)": 3}
    assert not direct.calls and all(s[1:] == ("pending", 0) for s in states(con, 1) + states(con, 2))
    direct.robots = b"User-agent: *\nDisallow: /search\n"   # allowed: looked up
    monkeypatch.setitem(config.REDIRECTS, "proxy", "never")
    assert redirects.resolve(con, direct=direct) == {"resolved": 3, "left": 0}


def test_proxy_first_asks_google_only_for_what_oxylabs_misses(con, monkeypatch):
    monkeypatch.setitem(config.REDIRECTS, "proxy", "first")
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)

    def scrape(url, js, location, timeout):
        if url == B:
            raise oxylabs.ScrapeError("Oxylabs HTTP 500")
        return {"metadata": {"url": PAGE_A}}
    monkeypatch.setattr(oxylabs, "scrape", scrape)
    direct = Direct({B: to(PAGE_B)})
    assert redirects.resolve(con, direct=direct) == {"resolved": 3, "left": 0}
    assert direct.calls == [B] and urls_of(con, 1) == [PAGE_A, REAL, PAGE_B]


def test_proxy_never_makes_no_paid_request(con, monkeypatch):
    monkeypatch.setitem(config.REDIRECTS, "proxy", "never")
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "scrape", lambda *a: pytest.fail("proxy: never"))
    assert redirects.resolve(con, direct=Direct({A: {"status": 429}})) == {"left": 3}


def test_a_used_up_quota_stops_without_an_attempt(con, monkeypatch):
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)

    def scrape(*a):
        raise retry.QuotaExceeded("HTTP 429", response=requests.Response())
    monkeypatch.setattr(oxylabs, "scrape", scrape)
    assert redirects.resolve(con, direct=Direct({A: {"status": 429}})) == {"left": 3}
    assert all(s[2] == 0 for s in states(con, 2))


def test_time_limit_leaves_the_rest_for_the_next_call(con):
    direct = Direct({A: to(PAGE_A), B: to(PAGE_B)})
    assert redirects.resolve(con, seconds=-1, direct=direct) == {"left": 3} and not direct.calls


@pytest.mark.parametrize("url,page", [
    (PAGE_B, True), ("https://www.google.com/search?q=x", False), (A, False), ("", False), ("http://[bad/", False),
    ("ftp://a.example/x", False)])
def test_what_counts_as_a_page(url, page):
    assert store.is_page(url) is page


def test_only_goto_links_are_redirects():
    assert google.is_redirect(A) and not google.is_redirect("https://www.google.com/searchviewer/10?x=1")
    assert not google.is_redirect("https://gardenguide.example/goto?url=x")


PAD = "Open from  [Highlight start] {} [Highlight end] , all year."


@pytest.mark.parametrize("marked,clean", [
    (PAD.format("**8 AM**"), "Open from **8 AM**, all year."),
    ("In Valdoria,  **[Highlight start] **Orchard Hall** [Highlight end]**  (Ellerton)",
     "In Valdoria,  **Orchard Hall**  (Ellerton)"),
    ("They  **[Highlight start] praise it [Highlight end]** —often", "They  **praise it** —often"),
])
def test_highlight_marks_are_dropped_from_both_google_engines(marked, clean):
    md = f"# AI Mode reply for gardens\n\n{marked}\n\nCopied to clipboard\n"
    for engine, block in (("google_ai_mode", {}), ("google_ai_overview", {"results": {}})):
        assert parsers.parse("oxylabs", engine, {"results": [{"json": block, "markdown": md}]}).answer_md == clean
    j = {"response_text": marked, "citations": [{"text": marked, "urls": [REAL]}]}
    out = parsers.parse("oxylabs", "google_ai_mode", {"results": [{"json": j}]})
    assert out.answer_md == clean and out.sources[0].answer_quotes == [clean]


def test_inline_redirect_links_keep_only_their_text():
    md = ("# AI Mode reply for gardens\n\nVisit **[Orchard Hall](/goto?url=CAES_x-1)** or [the [old] mill]"
          "(https://www.google.com/goto?url=CAES2), see [the guide](https://gardenguide.example/a).\n\n"
          "“A quiet walk.” ![Garden Forum · 1 year ago](/goto?url=CAES4)\n\n"
          "[Website](/goto?url=CAES3)\n\nCopied to clipboard\n")
    for engine, block in (("google_ai_mode", {}), ("google_ai_overview", {"results": {}})):
        out = parsers.parse("oxylabs", engine, {"results": [{"json": block, "markdown": md}]})
        assert out.answer_md == ("Visit **Orchard Hall** or the [old] mill, see "
                                    "[the guide](https://gardenguide.example/a).\n\n"
                                    "“A quiet walk.” Garden Forum · 1 year ago")
