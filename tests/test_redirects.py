"""Google's source redirects (google.com/goto): recorded by extraction, looked up by collection/redirects.py, then the
reply is read, once. No network: the direct route and Oxylabs are faked."""
import json

import builders
import pytest
import requests

import config
from collection import reading, redirects, replies
from connectors import oxylabs, retry, web
from conftest import DATABASES, database, external
from extraction import parsers, store
from extraction.parsers import google
from storage import db, health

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
        collection = builders.collection(c, "2026-11-10", ended_at=None)
        for raw in (MIXED, reply(("Orchard Hall is open from 8 AM.", [A]))):
            builders.received(c, collection, raw, engine="google_ai_mode")
        assert reading.read_received(c) == {"waiting": 2}
        yield c


def urls_of(con, reply_id):
    """The pages of the reply's answer; None without one."""
    if con.execute("SELECT answer_id FROM replies WHERE id = ?", (reply_id,)).fetchone()[0] is None:
        return None
    return [r[0] for r in con.execute("SELECT s.url FROM sources s JOIN replies r ON r.answer_id = s.answer_id "
                                      "WHERE r.id = ? ORDER BY s.rank", (reply_id,))]


def states(con, reply_id):
    return [tuple(r) for r in con.execute("SELECT url, status, attempts FROM reply_redirects WHERE reply_id = ? "
                                          "ORDER BY id", (reply_id,))]


def one(con, sql, *params):
    return con.execute(sql, params).fetchone()[0]


def test_an_answer_waits_for_its_redirects_and_is_written_once(con):
    assert states(con, 1) == [(A, "pending", 0), (B, "pending", 0)]
    assert reading.read_received(con) == {}   # nothing to read yet, however often it is asked
    assert replies.end(con) == [] and one(con, "SELECT COUNT(*) FROM answers") == 0
    assert redirects.resolve(con, direct=Direct({A: to(PAGE_A), B: {"status": 200}})) == {
        "resolved": 2, "to retry": 1, "left": 1}
    assert urls_of(con, 1) is None and urls_of(con, 2) == [PAGE_A]   # each reply waits for its own
    assert redirects.resolve(con, direct=Direct({B: to(PAGE_B)})) == {"resolved": 1, "left": 0}
    assert urls_of(con, 1) == [PAGE_A, REAL, PAGE_B]
    assert one(con, "SELECT COUNT(*) FROM answers") == 2 and one(con, "SELECT COUNT(*) FROM replies "
                                                                      "WHERE status = 'read'") == 2
    assert replies.end(con) == [1]


def test_resolved_redirects_become_sources(con):
    assert redirects.resolve(con, direct=Direct({A: to(PAGE_A), B: to(PAGE_B)})) == {"resolved": 3, "left": 0}
    first = con.execute("SELECT s.id, s.title, s.source_name FROM sources s JOIN replies r ON r.answer_id = s.answer_id "
                        "WHERE r.id = 1 AND s.rank = 1").fetchone()
    assert tuple(first)[1:] == ("Orchard Hall guide", "Garden Guide")
    assert {tuple(r) for r in con.execute("SELECT kind, text FROM quotes WHERE source_id = ?", (first[0],))} == {
        ("answer", "Orchard Hall is open from 8 AM."), ("page", "rose walk")}
    assert one(con, "SELECT COUNT(*) FROM source_facts") == 4   # light analyses follow
    # Offline from here on: reading the reply again takes the stored targets.
    assert reading.read_again(con, everything=True) == {"read": 2}
    assert urls_of(con, 1) == [PAGE_A, REAL, PAGE_B]
    assert redirects.resolve(con, direct=Direct({})) == {}


def test_a_dead_redirect_fails_after_its_attempts(con):
    direct = Direct({A: to(PAGE_A), B: {"status": 200}})
    for attempt in (1, 2, 3):
        assert urls_of(con, 1) is None
        redirects.resolve(con, direct=direct)
        assert states(con, 1)[1] == (B, "pending" if attempt < 3 else "failed", attempt)
    assert direct.calls.count(A) == 2 and direct.calls.count(B) == 3
    assert redirects.resolve(con, direct=direct) == {}
    assert urls_of(con, 1) == [PAGE_A, REAL]   # written without its page
    reading.read_again(con, everything=True)
    assert urls_of(con, 1) == [PAGE_A, REAL] and states(con, 1)[1] == (B, "failed", 3)


def told(con, reply_id):
    return json.loads(one(con, "SELECT a.not_told FROM answers a JOIN replies r ON r.answer_id = a.id WHERE r.id = ?",
                          reply_id))


def test_an_answer_that_lost_every_cited_page_doesnt_tell_which_it_cites(con):
    """It would count as citing nothing; one that lost some of them still tells the others."""
    direct = Direct({A: {"status": 200}, B: {"status": 200}})
    for _ in range(3):
        redirects.resolve(con, direct=direct)
    assert urls_of(con, 1) == [REAL] and "cited" not in told(con, 1)
    assert urls_of(con, 2) == [] and "cited" in told(con, 2)


@pytest.mark.parametrize("refusal", [{"status": 429}, to("https://www.google.com/sorry/index?continue=x")])
def test_google_refusing_without_oxylabs_uses_no_attempt(con, refusal):
    direct = Direct({A: refusal, B: refusal})
    assert redirects.resolve(con, direct=direct) == {"left": 3}
    assert len(direct.calls) == 1 and all(s[2] == 0 for s in states(con, 1) + states(con, 2))


def next_opened(con):
    """The provider's next collection has opened; then an answer of the first one arrives, as reply 4 (3 is the new
    one's), with two redirects."""
    con.execute("UPDATE replies SET status = 'failed'")
    con.execute("DELETE FROM reply_redirects")
    later = builders.collection(con, "2026-11-17", ended_at=None)
    for collection in (later, 1):
        builders.received(con, collection, MIXED, engine="google_ai_mode", prompt=2)
    con.commit()
    assert reading.read_received(con) == {"waiting": 2}


def test_an_answer_arriving_after_the_next_collection_opened_waits_for_no_route(con):
    """Its redirects are given up when they can't be looked up, so its collection ends; the latest one's still wait."""
    next_opened(con)
    refusal = Direct({A: {"status": 429}, B: {"status": 429}})
    assert redirects.resolve(con, direct=refusal) == {"left": 2}
    assert [s[1:] for s in states(con, 4)] == [("given_up", 0)] * 2 and urls_of(con, 4) == [REAL]
    assert "next collection has started" in one(con, "SELECT MIN(error) FROM reply_redirects WHERE reply_id = 4")
    assert [s[1:] for s in states(con, 3)] == [("pending", 0)] * 2 and replies.end(con) == [1]


def test_a_late_answers_failing_lookups_keep_their_attempts(con):
    """One per tick: its collection ends after MAX_ATTEMPTS ticks at most, and no source is lost sooner."""
    next_opened(con)
    con.execute("DELETE FROM reply_redirects WHERE reply_id = 3")
    direct = Direct({A: to(PAGE_A), B: {"status": 200}})
    for attempt in range(1, redirects.MAX_ATTEMPTS + 1):
        assert replies.end(con) == []
        redirects.resolve(con, direct=direct)
        assert states(con, 4)[1][2] == attempt
    assert states(con, 4)[1][1] == "failed" and urls_of(con, 4) == [PAGE_A, REAL] and replies.end(con) == [1]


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
    spent = con.execute("SELECT SUM(cost) FROM reply_redirects").fetchone()[0]
    assert spent == pytest.approx(2 * config.PROVIDER_PRICES["oxylabs"]["page"])   # the failure is free


@pytest.mark.parametrize("proxy", config.PROXY)
def test_lookups_robots_txt_forbids_are_given_up_at_once(con, monkeypatch, proxy):
    """The default. The answers are written at once, and one left without a cited page doesn't tell which it cites."""
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", True)
    monkeypatch.setitem(config.REDIRECTS, "proxy", proxy)
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "scrape", lambda *a: pytest.fail("not through the proxy either"))
    direct = Direct({})
    assert redirects.resolve(con, direct=direct) == {"not looked up (robots.txt)": 3}
    assert not direct.calls and all(s[1:] == ("given_up", 0) for s in states(con, 1) + states(con, 2))
    assert {r[0] for r in con.execute("SELECT error FROM reply_redirects")} == {health.FORBIDDEN}
    assert urls_of(con, 1) == [REAL] and "cited" not in told(con, 1)
    assert urls_of(con, 2) == [] and "cited" in told(con, 2)
    assert replies.end(con) == [1]


def test_lookups_robots_txt_allows_are_made(con, monkeypatch):
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", True)
    direct = Direct({A: to(PAGE_A), B: to(PAGE_B)})
    direct.robots = b"User-agent: *\nDisallow: /search\n"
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
