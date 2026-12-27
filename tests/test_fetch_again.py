"""A cited page fetched again after a set number of days: which pages are due, the citation that waits for the fetch,
what each outcome leaves, and that every wait ends. On SQLite and Postgres, without a provider or the network.
docs/configuration.md, "Fetching again"."""
import gzip
import json
from datetime import datetime, timedelta, timezone

import builders
import pytest

import config
import jobqueue
import tick
from analysis import light
from connectors import azure_openai, retry
from dashboard import definitions
from dashboard.queries import metrics as m
from dashboard.queries import seo, sources
from scraping import extract, fetch, sites
from storage import alerts, db, retries
from storage import config_tables as ct
from tasks import fetch_page
from test_redo import (ALL, ENGINE, FERNLEY, HALL, NEWS, ask, azure, con, llm, newer, raw, receive,  # noqa: F401
                       requested, version)
from test_scraper import FakeDirect, ctx

GUIDE = "https://guide.example/y"
VIDEO = "https://www.youtube.com/watch?v=abcdefghijk"
OLD, NEW = f"{HALL} has a linden walk." + " Quiet paths." * 60, f"{HALL} has a new tea house." + " Quiet paths." * 60


def day(n=0):
    return (datetime.now(timezone.utc) - timedelta(days=n)).date().isoformat()


def at(n):
    return (datetime.now(timezone.utc) - timedelta(days=n)).isoformat(timespec="seconds")


def one(con, sql, *params):
    return con.execute(sql, params).fetchone()[0]


class Web:
    """What the web answers: {url: a text, or an outcome's status}, and what it was asked."""

    def __init__(self, monkeypatch):
        self.pages, self.asked = {}, []
        monkeypatch.setattr(fetch_page, "fetch_page", self.fetch)
        monkeypatch.setitem(jobqueue.TASKS["fetch_page"], "setup", lambda: {"ctx": self.context()})
        self.context = lambda: ctx(FakeDirect())

    def fetch(self, page, c):
        self.asked.append(page["url"])
        said = self.pages[page["url"]]
        if isinstance(said, Exception):
            raise said
        out = {"page_id": page["id"], "status": said, "route": "direct", "http_status": 200, "error": None, "cost": 0.0,
               "final_url": page["url"], "extracted": None, "body": None, "tried": ["direct"], "location": None}
        if isinstance(said, dict):
            return {**out, **said}
        if " " not in said:
            return {**out, "error": f"HTTP {said}"}
        return {**out, "status": "ok", "body": said.encode(), "extracted": extract_as(said)}


def extract_as(text):
    return {"content_hash": extract.content_hash(text), "title": "T", "description": None, "site_name": None,
            "lang": "en", "published": None, "modified": None, "word_count": len(text.split()), "text_md": text,
            "links": [], "canonical": None}


@pytest.fixture
def web(con, monkeypatch):
    monkeypatch.setitem(config.SCRAPER, "refetch_days", 30)
    return Web(monkeypatch)


def fetches(con):
    """The page task once, as a tick runs it; its line of the summary."""
    jobqueue.sweep(con, "fetch_page")
    return fetch_page.fetched_again(jobqueue.work(con, "fetch_page"))


def collected(con, n=0, **more):
    """A collection started n days ago."""
    return builders.collection(con, day(n), **{"started_at": at(n), **more})


def read_page(con, web, url=NEWS, text=OLD, n=40):
    """A page cited and fetched n days ago; its id."""
    ask(con, "No brand here.", url, collection=collected(con, n))
    web.pages[url] = text
    fetches(con)
    page_id = one(con, "SELECT id FROM pages WHERE url = ?", url)
    aged(con, page_id, n)
    web.asked.clear()
    return page_id


def aged(con, page_id, n):
    con.execute("UPDATE pages SET last_fetched = ?, checked_at = ? WHERE id = ?", (at(n), at(n), page_id))
    con.execute("UPDATE page_texts SET fetched_at = ? WHERE page_id = ?", (at(n), page_id))
    con.commit()


def page(con, page_id):
    return dict(con.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone())


def texts_read(con, page_id):
    """The text of each citation of the page and its aliases, oldest first; None: it waits."""
    return [r[0] for r in con.execute(
        "SELECT v.text_md FROM sources s JOIN pages p ON p.id = s.page_id JOIN source_light l ON l.source_id = s.id "
        "LEFT JOIN page_texts v ON v.id = l.text_id WHERE COALESCE(p.alias_of, p.id) = ? ORDER BY s.id", (page_id,))]


# ---- Due or not ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("days, domains, waits", [
    (None, {}, False), ("never", {}, False), (30, {}, True), (40, {}, True), (41, {}, False),
    (None, {"news.example": 7}, True), (30, {"news.example": "never"}, False), (30, {"news.example": 60}, False),
    (30, {"example": "never"}, False), (30, {"other.example": "never"}, True), (30, {"ews.example": "never"}, True),
])
def test_a_page_is_due_when_a_new_collection_cites_it_and_its_text_is_old(con, web, monkeypatch, days, domains, waits):
    page_id = read_page(con, web)
    monkeypatch.setitem(config.SCRAPER, "refetch_days", days)
    monkeypatch.setitem(config.SCRAPER, "refetch_domains", domains)
    ask(con, "Go.", NEWS, collection=collected(con))
    assert texts_read(con, page_id) == [OLD, None if waits else OLD]
    said = fetches(con)
    assert web.asked == ([NEWS] if waits else []) and said == ("1 page fetched again: 1 same" if waits else None)
    assert texts_read(con, page_id) == [OLD, OLD]


def test_the_most_specific_domain_wins(monkeypatch):
    monkeypatch.setitem(config.SCRAPER, "refetch_days", 30)
    monkeypatch.setitem(config.SCRAPER, "refetch_domains", {"news.example": 7, "old.news.example": "never"})
    assert [light.refetch_after(d) for d in ("news.example", "today.news.example", "old.news.example",
                                             "a.old.news.example", "guide.example")] == [7, 7, None, None, 30]


def test_a_page_no_new_collection_cites_is_left_alone(con, web):
    page_id = read_page(con, web)
    listed = builders.answer(con, collected(con), text="Go.")
    builders.source(con, listed, page_id, role="listed")
    con.commit()
    assert texts_read(con, page_id) == [OLD, OLD] and fetches(con) is None and not web.asked


@pytest.mark.parametrize("change", ["UPDATE sources SET role = 'listed' WHERE answer_id = ?",
                                    "UPDATE answers SET request_id = 1 WHERE id = ?"])
def test_a_page_only_listed_or_cited_for_a_request_is_not_due(con, web, change):
    page_id = read_page(con, web)
    reply_id = ask(con, "Go.", NEWS, collection=collected(con))
    assert light.awaited(con, [page_id]) == {page_id}
    assert builders.request(con) == 1
    con.execute(change, (one(con, "SELECT answer_id FROM replies WHERE id = ?", reply_id),))
    assert light.awaited(con, [page_id]) == set() and light.without_text(con) == [page_id]


def test_a_page_read_since_is_not_due(con, web):
    page_id = read_page(con, web, n=20)
    ask(con, "Go.", NEWS, collection=collected(con))
    assert texts_read(con, page_id) == [OLD, OLD] and not fetches(con) and not web.asked


def test_an_answer_of_before_the_scrape_lists_start_waits_for_nothing(con, web, monkeypatch):
    page_id = read_page(con, web)
    monkeypatch.setitem(config.SCRAPER, "since", day(-2))
    ask(con, "Go.", NEWS, collection=collected(con))
    assert texts_read(con, page_id) == [OLD, OLD]


def test_with_nothing_set_no_page_is_looked_for(con, web, monkeypatch):
    read_page(con, web)
    monkeypatch.setitem(config.SCRAPER, "refetch_days", None)
    monkeypatch.setattr(light, "refetch_after", lambda domain: pytest.fail("looked"))
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) is None and not web.asked


# ---- What came of it -------------------------------------------------------------------------------------------------

def test_the_same_text(con, web, azure):
    page_id = read_page(con, web)
    llm(con)
    before, asked = builders.everything(con, "page_texts"), len(azure.bodies)
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) == "1 page fetched again: 1 same"
    p = page(con, page_id)
    assert p["checked_at"] == p["last_fetched"] > at(1) and p["last_error"] is None
    assert builders.everything(con, "page_texts") == before and texts_read(con, page_id) == [OLD, OLD]
    llm(con)
    assert len(azure.bodies) == asked      # that text was analysed: not paid twice


def test_another_text(con, web, azure):
    page_id = read_page(con, web)
    llm(con)
    asked = len(azure.bodies)
    web.pages[NEWS] = NEW
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) == "1 page fetched again: 1 changed"
    assert texts_read(con, page_id) == [OLD, NEW]                       # the earlier citation keeps its own
    old, new = con.execute("SELECT * FROM page_texts ORDER BY id").fetchall()
    assert page(con, page_id)["current_text_id"] == new["id"] and new["fetched_at"] > old["fetched_at"]
    assert [gzip.decompress(bytes(v["html_gz"])).decode() for v in (old, new)] == [OLD, NEW]
    llm(con)
    assert len(azure.bodies) == asked + 1 and "tea house" in str(azure.bodies[-1])


def test_a_text_the_page_had_before_is_its_current_one_again(con, web):
    page_id = read_page(con, web, n=90)
    first = page(con, page_id)["current_text_id"]
    web.pages[NEWS] = NEW
    ask(con, "Go.", NEWS, collection=collected(con, 45))
    fetches(con)
    aged(con, page_id, 45)
    web.pages[NEWS] = OLD
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) == "1 page fetched again: 1 changed"
    assert page(con, page_id)["current_text_id"] == first and one(con, "SELECT COUNT(*) FROM page_texts") == 2
    assert texts_read(con, page_id) == [OLD, NEW, OLD]


def test_a_text_that_newer_rules_had_replaced_is_the_pages_text_again(con, web, monkeypatch):
    page_id = read_page(con, web)
    first = page(con, page_id)["current_text_id"]
    rules(monkeypatch, {OLD: "What the next rules read."})
    requested(con)
    assert page(con, page_id)["current_text_id"] != first and texts_read(con, page_id) == ["What the next rules read."]
    web.pages[NEWS] = {"status": "ok", "body": NEW.encode(), "extracted": extract_as(OLD)}      # what it says now
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) == "1 page fetched again: 1 changed"
    assert page(con, page_id)["current_text_id"] == first
    assert one(con, "SELECT replaced_by FROM page_texts WHERE id = ?", first) is None
    assert texts_read(con, page_id) == ["What the next rules read.", OLD]


def test_a_page_that_moved_to_one_read_lately_takes_its_text(con, web):
    page_id, target = read_page(con, web), read_page(con, web, GUIDE, "The guide's own text.")
    aged(con, target, 3)
    web.pages[NEWS] = {"status": "ok", "final_url": GUIDE, "body": NEW.encode(), "extracted": extract_as(NEW)}
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) == "1 page fetched again: 1 moved"
    p = page(con, page_id)
    assert (p["status"], p["alias_of"]) == ("alias", target)
    assert texts_read(con, target) == [OLD, "The guide's own text.", "The guide's own text."]


@pytest.mark.parametrize("said, status, summary", [
    ("failed", "ok", "1 failed"), ("blocked", "ok", "1 failed"), ("skipped:robots", "ok", "1 skipped"),
    ("gone", "gone", "1 gone")])
def test_without_a_text_the_page_keeps_the_one_it_has(con, web, azure, said, status, summary):
    page_id = read_page(con, web)
    before = page(con, page_id)
    web.pages[NEWS] = said
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) == f"1 page fetched again: {summary}"
    p = page(con, page_id)
    assert (p["status"], p["current_text_id"], p["next_fetch"], p["attempts"], p["checked_at"]) == (
        status, before["current_text_id"], None, 0, before["checked_at"])
    assert said in p["last_error"] and texts_read(con, page_id) == [OLD, OLD]
    assert retries.failed(con) == [] and fetches(con) is None and len(web.asked) == 1          # not tried again
    ask(con, "Go.", NEWS, collection=collected(con, started_at=at(1)))                          # nor for the same time
    assert texts_read(con, page_id) == [OLD] * 3
    con.execute("UPDATE pages SET last_fetched = ?", (at(7),))                                 # but a week later
    con.commit()
    web.pages[NEWS] = NEW
    ask(con, "Go.", NEWS, collection=collected(con))
    assert fetches(con) == "1 page fetched again: 1 changed" and page(con, page_id)["status"] == "ok"
    assert texts_read(con, page_id) == [OLD, OLD, OLD, NEW]


def test_a_page_cited_again_gets_todays_analyses_though_it_said_the_same(con, web, azure):
    page_id = read_page(con, web)
    llm(con)
    version(con, "mood", "v2")
    ct.save_brand(con, "tester", "Mossbank", "competitor", ["quiet paths"])
    ask(con, "Go.", NEWS, collection=collected(con))
    llm(con)
    text_id = page(con, page_id)["current_text_id"]
    made = "SELECT light_version FROM text_light WHERE text_id = ?"
    assert one(con, made, text_id) != light.version(con)
    assert one(con, "SELECT wanted_version FROM marks WHERE text_id = ?", text_id) == "v1"   # not while it waits
    fetches(con)
    assert one(con, made, text_id) == light.version(con)
    assert one(con, "SELECT wanted_version FROM marks WHERE text_id = ?", text_id) == "v2"


# ---- While it waits --------------------------------------------------------------------------------------------------

def test_two_answers_of_a_collection_ask_once(con, web, azure):
    page_id = read_page(con, web)
    web.pages[NEWS] = NEW
    now = collected(con)
    ask(con, "Go.", NEWS, collection=now)
    ask(con, "Go there.", NEWS, f"{NEWS}?utm_source=x", collection=now, prompt=2)
    assert texts_read(con, page_id)[1:] == [None] * (len(texts_read(con, page_id)) - 1)
    fetches(con)
    ask(con, "And go.", NEWS, collection=now)          # one that comes in after the fetch
    assert web.asked == [NEWS] and set(texts_read(con, page_id)[1:]) == {NEW} and fetches(con) is None
    llm(con)
    assert sum("tea house" in str(b) for b in azure.bodies) == 1


def test_a_page_that_waits_counts_as_not_read_yet(con, web, azure):
    page_id = read_page(con, web)
    llm(con)
    asked = len(azure.bodies)
    ask(con, "Go.", NEWS, collection=collected(con))
    f = m.Filters("oxylabs", day(), 1)
    assert sources.fetched(con, f) == {"pages": 1, "fetched": 0}
    llm(con)
    assert len(azure.bodies) == asked
    text_id = page(con, page_id)["current_text_id"]
    context = sources.page_context(con, f, text_id)
    assert [s["text_id"] for s in context["sources"]] == [text_id, None]
    fetches(con)
    assert sources.fetched(con, f) == {"pages": 1, "fetched": 1}


@pytest.mark.parametrize("what", ["light", "read again", "remade"])
def test_no_pass_over_the_past_gives_it_the_old_text(con, web, azure, monkeypatch, what):
    page_id = read_page(con, web)
    ask(con, "Go.", NEWS, collection=collected(con))
    if what == "light":
        ct.save_brand(con, "tester", "Mossbank", "competitor", ["quiet paths"])
        requested(con, "light")
    elif what == "read again":
        newer(monkeypatch, lambda text: text + " Now.")
        requested(con)
    else:
        builders.light_again(con)
        con.commit()
    assert texts_read(con, page_id)[-1] is None
    web.pages[NEWS] = NEW
    assert fetches(con) == "1 page fetched again: 1 changed"
    assert texts_read(con, page_id)[-1] == NEW and texts_read(con, page_id)[0] == OLD
    waits = con.execute("SELECT waits FROM marks m JOIN page_texts v ON v.id = m.text_id WHERE v.text_md = ?",
                        (NEW,)).fetchall()
    assert [w[0] for w in waits] == [0]          # the citation is a new one: no yes needed


def test_a_citation_that_waited_is_new_though_a_request_gives_it_its_text(con, web, azure, monkeypatch):
    page_id, _ = waiting(con, web)
    llm(con)
    version(con, "mood", "v2")
    monkeypatch.setitem(config.SCRAPER, "refetch_days", None)            # it waits no more, and the request comes first
    ct.save_brand(con, "tester", "Mossbank", "competitor", ["quiet paths"])
    requested(con, "light")
    assert texts_read(con, page_id) == [OLD, OLD]
    mark = con.execute("SELECT wanted_version, waits FROM marks WHERE text_id = ?",
                       (page(con, page_id)["current_text_id"],)).fetchone()
    assert tuple(mark) == ("v2", 0)                                      # as for any new citation: no yes needed


def test_an_answer_read_again_makes_no_page_due(con, web, monkeypatch):
    """The new reading finds a page that the first one had missed."""
    page_id = read_page(con, web)
    reply_id = ask(con, "Go.", "https://other.example/", collection=collected(con))
    con.execute("UPDATE replies SET raw_json = ? WHERE id = ?", (
        gzip.compress(json.dumps(raw("Go.", NEWS)).encode()), reply_id))
    con.commit()
    newer(monkeypatch, lambda text: text + " Now.")
    requested(con)
    assert len(texts_read(con, page_id)) == 3 and set(texts_read(con, page_id)) == {OLD}   # the first reply's twice
    web.pages["https://other.example/"] = "gone"
    fetches(con)
    assert NEWS not in web.asked


def test_a_page_that_only_requests_found_stays_the_requests(con, web, azure, monkeypatch):
    """Read again twice before the page is fetched: what an earlier request found is owed nothing either."""
    reply_id = ask(con, "Go.", "https://other.example/", collection=collected(con))
    con.execute("UPDATE replies SET raw_json = ? WHERE id = ?", (
        gzip.compress(json.dumps(raw("Go.", NEWS)).encode()), reply_id))
    con.commit()
    for word in (" Now.", " Then."):
        newer(monkeypatch, lambda text, word=word: text + word)
        requested(con)
    web.pages |= {"https://other.example/": "gone", NEWS: NEW}
    fetches(con)
    assert one(con, "SELECT waits FROM marks m JOIN page_texts v ON v.id = m.text_id WHERE v.text_md = ?", NEW) == 1


def test_an_answer_read_again_that_cites_another_address_of_the_page_makes_it_not_due(con, web, monkeypatch):
    """Read with a text through one address: the same citation, whichever address the new reading finds."""
    page_id = read_page(con, web, n=29)
    alias_of(con, page_id)
    reply_id = ask(con, "Go.", "https://old.example/y", collection=collected(con, 2))
    aged(con, page_id, 31)
    con.execute("UPDATE replies SET raw_json = ? WHERE id = ?", (
        gzip.compress(json.dumps(raw("Go.", NEWS)).encode()), reply_id))
    con.commit()
    web.pages[NEWS] = NEW
    fetch_page.refetch(con, [page_id])
    con.commit()
    fetches(con)
    aged(con, page_id, 31)
    web.asked.clear()
    newer(monkeypatch, lambda text: text + " Now.")
    requested(con)
    assert texts_read(con, page_id) == [OLD, OLD, OLD, OLD]
    assert fetches(con) is None and not web.asked
    con.execute("DELETE FROM source_light WHERE source_id = (SELECT MAX(id) FROM sources)")   # as while it is made
    assert light.awaited(con, [page_id]) == set()


def test_an_answer_read_again_keeps_the_text_of_each_address(con, web, monkeypatch):
    """It cites the page through two addresses, one of which was a page with a text of its own."""
    page_id, other = read_page(con, web), read_page(con, web, GUIDE, "The guide's own text.")
    ask(con, "Go.", GUIDE, NEWS, collection=collected(con, 40))
    con.execute("UPDATE pages SET status = 'alias', alias_of = ? WHERE id = ?", (page_id, other))
    con.commit()
    newer(monkeypatch, lambda text: text + " Now.")
    requested(con)
    read = con.execute("SELECT s.page_id, v.text_md FROM sources s JOIN source_light l ON l.source_id = s.id "
                       "JOIN page_texts v ON v.id = l.text_id WHERE s.answer_id = (SELECT MAX(id) FROM answers)")
    assert {tuple(r) for r in read} == {(page_id, OLD), (other, "The guide's own text.")}


# ---- Addresses -------------------------------------------------------------------------------------------------------

def alias_of(con, page_id, url="https://old.example/y"):
    row = fetch_page.page_for(con, url)
    con.execute("UPDATE pages SET status = 'alias', alias_of = ?, last_fetched = ? WHERE id = ?",
                (page_id, at(40), row["id"]))
    con.commit()
    return row["id"]


def test_cited_through_another_address_the_main_one_is_asked_for(con, web, monkeypatch):
    page_id = read_page(con, web)
    alias_of(con, page_id)
    monkeypatch.setitem(config.SCRAPER, "refetch_domains", {"old.example": "never"})   # the main address counts
    ask(con, "Go.", "https://old.example/y", collection=collected(con))
    assert texts_read(con, page_id) == [OLD, None]
    web.pages[NEWS] = NEW
    fetches(con)
    assert web.asked == [NEWS] and texts_read(con, page_id) == [OLD, NEW]


def test_a_new_address_that_leads_to_a_page_due_again_brings_its_text(con, web):
    page_id = read_page(con, web)
    web.pages["https://new.example/z"] = {"status": "ok", "final_url": NEWS, "body": NEW.encode(),
                                          "extracted": extract_as(NEW)}
    ask(con, "Go.", "https://new.example/z", collection=collected(con))
    assert fetches(con) == "1 page fetched again: 1 changed"
    assert web.asked == ["https://new.example/z"] and texts_read(con, page_id) == [OLD, NEW]
    assert fetches(con) is None and len(web.asked) == 1


def test_an_alias_let_go_while_its_citation_waits(con, web, azure):
    page_id = read_page(con, web)
    other = alias_of(con, page_id)
    ask(con, "Go.", "https://old.example/y", collection=collected(con))
    assert fetch_page.refetch(con, [other]) == 1
    con.commit()
    web.pages["https://old.example/y"] = NEW
    jobqueue.sweep(con, "fetch_page")
    jobqueue.work(con, "fetch_page")
    assert web.asked == ["https://old.example/y"] and texts_read(con, other) == [NEW] == texts_read(con, other)
    assert texts_read(con, page_id) == [OLD]


def test_an_alias_with_a_text_of_its_own_let_go(con, web):
    """Its past citations take its text at once; the new one waits for the fetch it was let go for."""
    page_id, other = read_page(con, web), read_page(con, web, GUIDE, "The guide's own text.")
    con.execute("UPDATE pages SET status = 'alias', alias_of = ? WHERE id = ?", (page_id, other))
    con.commit()
    ask(con, "Go.", GUIDE, collection=collected(con))
    assert texts_read(con, page_id) == [OLD, "The guide's own text.", None]
    fetch_page.refetch(con, [other])
    con.commit()
    assert texts_read(con, other) == ["The guide's own text.", None]
    web.pages[GUIDE] = "failed"
    fetches(con)
    assert page(con, other)["next_fetch"] and texts_read(con, other) == ["The guide's own text.", None]   # its retry
    con.execute("UPDATE pages SET next_fetch = ?, last_fetched = ?, attempts = 3 WHERE id = ?", (at(1), at(2), other))
    con.commit()
    fetches(con)
    assert texts_read(con, other) == ["The guide's own text."] * 2


def test_an_alias_let_go_whose_own_text_is_recent_gives_it_to_the_new_citation(con, web):
    page_id, other = read_page(con, web), read_page(con, web, GUIDE, f"{HALL} in the guide." + " Quiet paths." * 60)
    con.execute("UPDATE pages SET status = 'alias', alias_of = ? WHERE id = ?", (page_id, other))
    con.commit()
    ask(con, "Go.", GUIDE, collection=collected(con))
    con.execute("UPDATE pages SET checked_at = ? WHERE id = ?", (at(1), other))
    version(con, "mood", "v2")
    fetch_page.refetch(con, [other])
    con.commit()
    own = page(con, other)["current_text_id"]
    assert None not in texts_read(con, other)
    assert one(con, "SELECT wanted_version FROM marks WHERE text_id = ?", own) == "v2"      # cited anew


def test_a_video_is_read_again_with_its_own_method(con, web, monkeypatch):
    monkeypatch.setattr(config, "secret", lambda name: "key")
    page_id = read_page(con, web, VIDEO)
    clean = one(con, "SELECT id FROM pages WHERE url = ?", VIDEO)
    assert clean == page_id
    web.pages[VIDEO] = NEW
    now = collected(con)
    ask(con, "Go.", "https://youtu.be/abcdefghijk", collection=now)
    ask(con, "Go.", VIDEO + "&t=20", collection=now)
    ask(con, "Go.", VIDEO, collection=now)
    assert sites.find(VIDEO, sites.active())
    fetches(con)
    fetches(con)
    assert web.asked == [VIDEO] and texts_read(con, page_id) == [OLD, NEW, NEW, NEW]


# ---- Every wait ends -------------------------------------------------------------------------------------------------

def waiting(con, web, **more):
    page_id = read_page(con, web, **more)
    reply_id = ask(con, "Go.", NEWS, collection=collected(con))
    assert texts_read(con, page_id) == [OLD, None]
    return page_id, reply_id


@pytest.mark.parametrize("setting", [{"refetch_days": None}, {"refetch_days": 60},
                                     {"refetch_domains": {"news.example": "never"}}, {"since": day(-3)}])
@pytest.mark.parametrize("queued", [False, True])
def test_a_setting_changed_meanwhile(con, web, monkeypatch, setting, queued):
    page_id, _ = waiting(con, web)
    if queued:
        jobqueue.sweep(con, "fetch_page")
    for k, v in setting.items():
        monkeypatch.setitem(config.SCRAPER, k, v)
    assert fetches(con) is None and not web.asked and texts_read(con, page_id) == [OLD, OLD]
    for k in setting:
        monkeypatch.setitem(config.SCRAPER, k, {"refetch_days": 30, "refetch_domains": {}, "since": "1970-01-01"}[k])
    ask(con, "Go.", NEWS, collection=collected(con))                     # and back again
    assert fetches(con) == "1 page fetched again: 1 same" and texts_read(con, page_id) == [OLD] * 3


def test_an_answer_that_no_longer_cites_it(con, web, monkeypatch):
    page_id, reply_id = waiting(con, web)
    con.execute("UPDATE replies SET raw_json = ? WHERE id = ?", (
        gzip.compress(json.dumps(raw("Go.")).encode()), reply_id))
    con.commit()
    newer(monkeypatch, lambda text: text + " Now.")
    requested(con)
    fetches(con)
    assert not web.asked and set(texts_read(con, page_id)) == {OLD}


@pytest.mark.parametrize("how", ["crashes", "killed"])
@pytest.mark.parametrize("by_hand", [False, True])
def test_a_fetch_that_crashes_out_of_its_attempts(con, web, how, by_hand):
    page_id, _ = waiting(con, web)
    if by_hand:
        fetch_page.refetch(con, [page_id])
        con.commit()
    web.pages[NEWS] = ValueError("a page the fetcher can't handle")
    for _ in range(config.TASK_DEFAULTS["max_attempts"] + config.TASKS["fetch_page"].get("max_attempts", 0) + 1):
        con.execute("UPDATE jobs SET run_after = NULL WHERE status = 'queued'")
        con.commit()
        if how == "crashes":
            fetches(con)
        else:
            jobqueue.sweep(con, "fetch_page")
            jobqueue.claim(con, "fetch_page", fetch_page.VERSION, 10)
            con.execute("UPDATE jobs SET locked_until = ? WHERE status = 'running'", (at(1),))
            con.commit()
            jobqueue.release_stale(con, "fetch_page")
    fetches(con)
    assert texts_read(con, page_id) == [OLD, OLD]
    assert [r["what"] for r in retries.failed(con)] == (["fetch"] if by_hand else [])


def test_a_tick_killed_once_only_puts_it_off(con, web):
    page_id, _ = waiting(con, web)
    jobqueue.sweep(con, "fetch_page")
    jobqueue.claim(con, "fetch_page", fetch_page.VERSION, 10)
    fetches(con)
    assert texts_read(con, page_id) == [OLD, None]
    con.execute("UPDATE jobs SET locked_until = ? WHERE status = 'running'", (at(1),))
    con.commit()
    jobqueue.release_stale(con, "fetch_page")
    con.execute("UPDATE jobs SET run_after = NULL")
    con.commit()
    assert fetches(con) == "1 page fetched again: 1 same" and texts_read(con, page_id) == [OLD, OLD]


def test_a_dry_run_changes_nothing(con, web, monkeypatch):
    page_id, _ = waiting(con, web)
    monkeypatch.setitem(config.SCRAPER, "refetch_days", None)
    assert jobqueue.sweep(con, "fetch_page", dry_run=True) == 0 and texts_read(con, page_id) == [OLD, None]


# ---- Oxylabs refuses us, or has no room ------------------------------------------------------------------------------

def refuses(web, monkeypatch):
    """Oxylabs refuses the account, for every page that needs it."""
    def fetched(page, c):
        web.asked.append(page["url"])
        c.oxylabs.rejected = retry.QuotaExceeded("HTTP 429", response=None)
        return {"page_id": page["id"], "route": "direct", "http_status": 403, "cost": 0.0, "final_url": None,
                "extracted": None, "body": None, "tried": ["direct"], "location": None, **c.oxylabs.no_room()}
    web.context = lambda: ctx(FakeDirect(), fetch.OxylabsRoute("key", 10))
    monkeypatch.setattr(fetch_page, "fetch_page", fetched)


def refused_since(con, n):
    keys = alerts.rejected_keys(con)
    keys["oxylabs"]["first"] = at(n)
    alerts._save(con, keys)


def waited(con, n):
    con.execute("UPDATE jobs SET created_at = ? WHERE status = 'queued'",
                ((datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%d %H:%M:%S"),))
    con.commit()


@pytest.mark.parametrize("refusal, wait, paused, given_up", [
    (6.9, 8, False, False), (8, 6.9, False, False), (8, 8, True, False), (7.1, 7.1, False, True)])
def test_a_page_oxylabs_refuses_is_given_up_after_seven_days(con, web, monkeypatch, refusal, wait, paused, given_up):
    page_id, _ = waiting(con, web)
    ask(con, "Go.", GUIDE, collection=collected(con))                    # never read
    unread = one(con, "SELECT id FROM pages WHERE url = ?", GUIDE)
    ct.set_scheduler(con, "tester", True)
    refuses(web, monkeypatch)
    assert fetches(con) is None and retries.failed(con) == [] and texts_read(con, page_id) == [OLD, None]
    refused_since(con, refusal)
    waited(con, wait)
    if paused:
        ct.set_scheduler(con, "tester", False)
    said = fetches(con)
    jobs = {r["status"] for r in con.execute("SELECT status FROM jobs WHERE id > 1")}
    if not given_up:
        assert said is None and jobs == {"queued"} and texts_read(con, page_id) == [OLD, None]
        assert page(con, unread)["status"] is None
        return
    assert said == "1 page fetched again: 1 failed" and jobs == {"done"} and texts_read(con, page_id) == [OLD, OLD]
    assert page(con, page_id)["status"] == "ok"
    p = page(con, unread)
    assert (p["status"], p["next_fetch"]) == ("failed", None) and "Oxylabs has refused us since" in p["last_error"]
    line, = retries.failed(con)
    assert (line["what"], line["item"]) == ("page", GUIDE)
    assert retries.again(con, "tester", [("page", unread)]) == {"page": 1}
    monkeypatch.setattr(fetch_page, "fetch_page", web.fetch)
    web.pages[GUIDE] = NEW
    fetches(con)
    assert page(con, unread)["status"] == "ok"


def test_what_was_fetched_beside_a_refused_page_is_counted(con, web, monkeypatch):
    read_page(con, web)
    other = read_page(con, web, GUIDE)
    now = collected(con)
    ask(con, "Go.", NEWS, collection=now)
    ask(con, "Go.", GUIDE, collection=now)
    refuses(web, monkeypatch)
    refused = fetch_page.fetch_page
    monkeypatch.setattr(fetch_page, "fetch_page", lambda p, c: web.fetch(p, c) if p["url"] == GUIDE else refused(p, c))
    assert fetches(con) == "1 page fetched again: 1 same" and texts_read(con, other) == [OLD, OLD]
    assert {r["status"] for r in con.execute("SELECT status FROM jobs ORDER BY id DESC LIMIT 2")} == {"queued", "done"}


def test_an_allowance_used_up_never_fails_a_page(con, web, monkeypatch):
    page_id, _ = waiting(con, web)
    ct.set_scheduler(con, "tester", True)
    web.context = lambda: ctx(FakeDirect(), fetch.OxylabsRoute("key", 10))
    web.pages[NEWS] = {"status": "deferred", "error": "waits for a run with Oxylabs requests left"}
    for _ in range(5):
        assert fetches(con) is None
        assert fetches(con) is None                                      # not twice in a run
        waited(con, 30)
        con.execute("UPDATE jobs SET run_after = NULL")
        con.commit()
    assert len(web.asked) == 5 and texts_read(con, page_id) == [OLD, None] and page(con, page_id)["next_fetch"] is None
    assert [tuple(r) for r in con.execute("SELECT status, attempts FROM jobs WHERE status <> 'done'")] == [
        ("queued", 0)]
    web.pages[NEWS] = NEW
    assert fetches(con) == "1 page fetched again: 1 changed" and texts_read(con, page_id) == [OLD, NEW]


@pytest.mark.parametrize("setting", [{"max_oxylabs_per_run": 1}, {"site_methods": {"youtube": "off"}}])
def test_a_video_that_no_run_can_read_any_more(con, web, monkeypatch, setting):
    monkeypatch.setattr(config, "secret", lambda name: "key")
    page_id = read_page(con, web, VIDEO)
    for k, v in setting.items():
        monkeypatch.setitem(config.SCRAPER, k, v)
    ask(con, "Go.", VIDEO, collection=collected(con))
    monkeypatch.setattr(fetch_page, "fetch_page", fetch.fetch_page)
    assert fetches(con) == "1 page fetched again: 1 skipped"
    assert texts_read(con, page_id) == [OLD, OLD] and page(con, page_id)["status"] == "ok"


def raises_on(monkeypatch, *page_ids):
    real = light.page

    def page(con, page_id, *args, **more):
        real(con, page_id, *args, **more)
        if page_id in page_ids:
            raise ValueError("a text no one can read")
    monkeypatch.setattr(light, "page", page)
    return real


def ticks(monkeypatch):
    """tick.tick() without what else a tick does."""
    monkeypatch.setattr(tick.replies, "authorize", lambda provider: False)
    monkeypatch.setattr(tick, "open_due", lambda con, now, dry_run: (None, {}))
    monkeypatch.setattr(tick.schedule, "ends_wait", lambda turns: None)
    monkeypatch.setattr(tick, "drain_llm", lambda con, until: None)
    return lambda con: tick.tick(con, False).split("; ")


def test_a_page_whose_text_cannot_be_given_stops_no_other(con, web, azure, monkeypatch):
    good = read_page(con, web, GUIDE)
    bad, _ = waiting(con, web)
    ask(con, "Go.", GUIDE, collection=collected(con))
    crashed = page(con, bad)["last_fetched"]
    con.execute("INSERT INTO jobs (task, item_key, version, status, last_error) VALUES ('fetch_page', ?, ?, 'failed', "
                "'fetch: ValueError')", (fetch_page.again_key(page(con, bad)), fetch_page.VERSION))
    con.commit()
    monkeypatch.setitem(config.SCRAPER, "refetch_domains", {"guide.example": "never"})       # both take what there is
    late = "https://late.example/"
    web.pages[late] = NEW
    ask(con, "Go.", late, collection=collected(con))
    real, run = raises_on(monkeypatch, bad), ticks(monkeypatch)
    summary = run(con)
    assert web.asked == [late] and texts_read(con, good) == [OLD, OLD] and texts_read(con, bad) == [OLD, None]
    assert tick.FAILED == ["fetch_page"] == [t for t in jobqueue.TASKS if any(f"{t}: ERROR" in s for s in summary)]
    p = page(con, bad)
    assert p["last_fetched"] > crashed and p["last_error"] == "fetch: ValueError"   # tried, whatever came after
    assert fetch_page.unsettled(con) == [bad]
    monkeypatch.setattr(light, "page", real)
    run(con)
    assert texts_read(con, bad) == [OLD, OLD] and not tick.FAILED and not fetch_page.unsettled(con)


def test_a_lost_connection_is_no_pages_error(con, web, monkeypatch):
    waiting(con, web)
    monkeypatch.setitem(config.SCRAPER, "refetch_days", None)

    def lost(*args, **more):
        raise db.TransactionLost("gone")
    monkeypatch.setattr(light, "page", lost)
    with pytest.raises(db.TransactionLost):
        fetch_page.settle(con)
    con.rollback()


def test_a_page_that_cannot_be_given_up_stops_no_other(con, web, monkeypatch):
    bad, _ = waiting(con, web)
    ask(con, "Go.", GUIDE, collection=collected(con))
    ct.set_scheduler(con, "tester", True)
    refuses(web, monkeypatch)
    fetches(con)
    refused_since(con, 8)
    waited(con, 8)
    real = raises_on(monkeypatch, bad)
    fetches(con)
    assert one(con, "SELECT status FROM pages WHERE url = ?", GUIDE) == "failed"
    job = con.execute("SELECT * FROM jobs WHERE item_key LIKE ? AND version = ? ORDER BY id DESC LIMIT 1",
                      (f"{bad}:again:%", fetch_page.VERSION)).fetchone()
    assert job["status"] == "failed" and "give up: ValueError" in job["last_error"]
    monkeypatch.setattr(light, "page", real)
    fetches(con)
    assert texts_read(con, bad) == [OLD, OLD]


def test_a_planned_retry_of_a_refetch_by_hand_is_waited_for(con, web):
    page_id = read_page(con, web)
    fetch_page.refetch(con, [page_id])
    con.commit()
    web.pages[NEWS] = "failed"
    fetches(con)
    ask(con, "Go.", NEWS, collection=collected(con))
    for retry in (1, 2, 3):                                              # after 1, 3 and 7 days
        assert page(con, page_id)["next_fetch"] and texts_read(con, page_id) == [OLD, None]
        assert fetches(con) is None and len(web.asked) == retry          # not before
        con.execute("UPDATE pages SET next_fetch = ?, last_fetched = ?", (at(retry), at(retry + 1)))
        con.commit()
        fetches(con)
    p = page(con, page_id)
    assert (p["status"], p["next_fetch"], p["attempts"]) == ("failed", None, 4) and len(web.asked) == 4
    assert texts_read(con, page_id) == [OLD, OLD] and not light.without_text(con)


@pytest.mark.parametrize("said, read", [(NEW, NEW), (ValueError("a page the fetcher can't handle"), OLD)])
def test_what_a_planned_retry_gives(con, web, said, read):
    page_id = read_page(con, web)
    fetch_page.refetch(con, [page_id])
    con.commit()
    web.pages[NEWS] = "failed"
    fetches(con)
    ask(con, "Go.", NEWS, collection=collected(con))
    fetches(con)
    con.execute("UPDATE pages SET next_fetch = ?, last_fetched = ?", (at(1), at(2)))
    con.commit()
    web.pages[NEWS] = said
    for _ in range(config.TASK_DEFAULTS["max_attempts"] + 1):
        assert texts_read(con, page_id)[0] == OLD
        fetches(con)
        con.execute("UPDATE jobs SET run_after = NULL WHERE status = 'queued'")
        con.commit()
    assert texts_read(con, page_id) == [OLD, read] and not light.without_text(con)


# ---- Off -------------------------------------------------------------------------------------------------------------

def test_a_failed_refetch_by_hand_is_tried_again_as_ever(con, web, monkeypatch):
    page_id = read_page(con, web)
    monkeypatch.setitem(config.SCRAPER, "refetch_days", None)
    fetch_page.refetch(con, [page_id])
    con.commit()
    web.pages[NEWS] = "failed"
    assert fetches(con) is None
    p = page(con, page_id)
    assert (p["status"], p["attempts"]) == ("failed", 1) and p["next_fetch"] > at(0)


# ---- The stored pages ------------------------------------------------------------------------------------------------

def rules(monkeypatch, readings, number="next"):
    """Newer extraction rules, which read these stored pages so: {the text the web gave: what they read}."""
    monkeypatch.setattr(extract, "VERSION", number)
    monkeypatch.setattr(extract, "extract", lambda body, url: extract_as(readings.get(body.decode(), body.decode())))


def two_texts(con, web):
    page_id = read_page(con, web)
    web.pages[NEWS] = NEW
    ask(con, "Go.", NEWS, collection=collected(con))
    fetches(con)
    return page_id


def chains_end(con):
    after = {r["id"]: r["replaced_by"] for r in con.execute("SELECT id, replaced_by FROM page_texts")}
    for t in after:
        seen = set()
        while after[t]:
            assert t not in seen
            seen.add(t)
            t = after[t]
    return True


@pytest.mark.parametrize("readings, now", [
    ({OLD: "The old page, read better."}, ["The old page, read better.", NEW]),
    ({NEW: "The new page, read better."}, [OLD, "The new page, read better."]),
    ({OLD: "One reading.", NEW: "Another."}, ["One reading.", "Another."]),
    ({OLD: "Both the same.", NEW: "Both the same."}, ["Both the same."] * 2),
    ({OLD: NEW}, [NEW, NEW]),
    ({NEW: OLD}, [OLD, OLD]),
    ({OLD: NEW, NEW: "Another."}, [NEW, "Another."]),
    ({NEW: OLD, OLD: "Another."}, ["Another.", OLD]),
])
def test_an_older_text_is_read_again_by_newer_rules(con, web, monkeypatch, readings, now):
    page_id = two_texts(con, web)
    rules(monkeypatch, readings)
    requested(con)
    assert texts_read(con, page_id) == now
    assert one(con, "SELECT text_md FROM page_texts WHERE id = ?", page(con, page_id)["current_text_id"]) == now[1]
    assert chains_end(con) and not fetch_page.stale(con)
    assert one(con, "SELECT COUNT(*) FROM page_texts WHERE replaced_by IS NULL AND html_gz IS NULL") == 0
    assert not one(con, "SELECT COUNT(*) FROM source_light l JOIN page_texts v ON v.id = l.text_id "
                        "WHERE v.replaced_by IS NOT NULL")


def test_two_stored_pages_that_give_each_others_text(con, web, monkeypatch):
    page_id = two_texts(con, web)
    rules(monkeypatch, {OLD: NEW, NEW: OLD})
    requested(con)
    assert chains_end(con) and not fetch_page.stale(con) and texts_read(con, page_id) == [NEW, NEW]
    assert one(con, "SELECT text_md FROM page_texts WHERE id = ?", page(con, page_id)["current_text_id"]) == NEW


def test_a_page_that_says_the_same_keeps_the_page_todays_rules_read(con, web, monkeypatch):
    """The stored page of before gives another text by today's rules; the page of today gives this one."""
    page_id, _ = waiting(con, web)
    rules(monkeypatch, {OLD: "What today's rules read of the old page."})
    web.pages[NEWS] = {"status": "ok", "body": NEW.encode(), "extracted": extract_as(OLD)}
    assert fetches(con) == "1 page fetched again: 1 same"
    assert not fetch_page.stale(con)
    assert gzip.decompress(bytes(one(con, "SELECT html_gz FROM page_texts"))).decode() == NEW



# ---- What people see -------------------------------------------------------------------------------------------------

def test_the_ticks_summary(con, web, azure, monkeypatch):
    urls = [f"https://news.example/{i}" for i in range(4)]
    for url in urls:
        read_page(con, web, url)
    now = collected(con)
    for url, said in zip(urls, (OLD, OLD, NEW, "failed")):
        web.pages[url] = said
        ask(con, "Go.", url, collection=now)
    run = ticks(monkeypatch)
    summary = run(con)
    assert "4 pages fetched again: 2 same, 1 changed, 1 failed" in summary
    assert "fetch_page: 4 queued, submitted=4" in summary
    assert not any("fetched again" in line for line in run(con))


def detail(page_id):
    """The page's detail as the dashboard shows it: the text each citation was read with, the texts, the captions."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    st.cache_data.clear()

    def view(page_id, end):
        from dashboard.queries import metrics as m
        from dashboard.views import sources as view
        view.page_detail(m.Filters("oxylabs", end, 4), page_id)
    shown = AppTest.from_function(view, args=(page_id, day()), default_timeout=60).run()
    assert not shown.exception
    tables = [d.value for d in shown.dataframe]
    cited = next(d for d in tables if "read with the text of" in d).sort_values("collected_on", kind="stable")
    texts = next(d for d in tables if "first fetched" in d).to_dict("records")
    return list(cited["read with the text of"]), texts, " ".join(c.value for c in shown.caption)


def test_the_page_shows_its_texts_and_the_one_each_citation_was_read_with(con, web):
    page_id = two_texts(con, web)
    aged(con, page_id, 40)
    con.execute("UPDATE page_texts SET fetched_at = ? WHERE id = ?", (at(2), page(con, page_id)["current_text_id"]))
    ask(con, "Go.", NEWS, collection=collected(con))
    con.commit()
    read_with, texts, _ = detail(page_id)
    assert read_with == [day(40), day(2), "waits for a fetch"]
    assert texts == [
        {"address": NEWS, "first fetched": day(2), "words": len(NEW.split()), "citations read with it": 1,
         "current": True},
        {"address": NEWS, "first fetched": day(40), "words": len(OLD.split()), "citations read with it": 1,
         "current": False}]


def test_the_organic_side_of_the_pages_naming_us_follows_the_current_text_and_says_so(con, web):
    """A past week: the cited page keeps the text it was cited with, the organic result takes the page's new one."""
    from streamlit.testing.v1 import AppTest
    page_id = read_page(con, web, text="No brand here." + " Quiet paths." * 60)
    past = one(con, "SELECT MIN(id) FROM answers")
    con.execute("UPDATE replies SET engine = ? WHERE answer_id = ?", (seo.ENGINE, past))
    builders.organic(con, past, 1, NEWS)
    con.commit()
    then = m.Filters("oxylabs", day(40), 1)

    def naming():
        return list(seo.naming_us(con, then)["naming_us"])
    assert naming() == [0, 0]
    web.pages[NEWS] = NEW
    ask(con, "Go.", NEWS, collection=collected(con))
    fetches(con)
    assert texts_read(con, page_id)[1] == NEW and naming() == [1, 0]

    def view(end):
        from dashboard.queries import metrics as m
        from dashboard.views import seo as view
        view.render(m.Filters("oxylabs", end, 1))
    shown = AppTest.from_function(view, args=(day(40),), default_timeout=60).run()
    assert not shown.exception
    assert any(definitions.tooltip("pages_naming_us") in c.value for c in shown.caption)


def test_a_page_that_moved_shows_the_texts_of_its_earlier_address(con, web):
    old, _ = waiting(con, web)
    web.pages[NEWS] = {"status": "ok", "final_url": GUIDE, "body": NEW.encode(), "extracted": extract_as(NEW)}
    fetches(con)
    read_with, texts, _ = detail(page(con, old)["alias_of"])
    assert read_with == [day(40), day()]
    assert [(t["address"], t["first fetched"], t["citations read with it"], t["current"]) for t in texts] == [
        (GUIDE, day(), 1, True), (NEWS, day(40), 1, False)]


def test_the_page_says_that_its_last_fetch_gave_no_text_only_when_it_did(con, web):
    page_id = read_page(con, web)
    fetch_page.refetch(con, [page_id])
    con.commit()
    web.pages[NEWS] = {"status": "deferred", "error": "waits for a run"}
    fetches(con)
    assert page(con, page_id)["last_error"] == "waits for a run" and "gave no text" not in detail(page_id)[2]
    con.execute("UPDATE pages SET next_fetch = ?", (at(2),))
    con.commit()
    web.pages[NEWS] = "failed"
    fetches(con)
    said = detail(page_id)[2]
    assert f"The last fetch, on {day()}, gave no text" in said and "HTTP failed" in said
    aged(con, page_id, 1)
    web.pages[NEWS] = OLD
    con.execute("UPDATE pages SET next_fetch = ?", (at(1),))
    con.commit()
    fetches(con)
    assert "gave no text" not in detail(page_id)[2]
