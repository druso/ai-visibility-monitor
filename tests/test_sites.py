"""Site methods (scraping/sites.py): YouTube videos and Reddit threads through Oxylabs, without the network.
Run with:  DATABASE_URL= .venv/bin/pytest"""
import gzip
import json
import re

import pytest

import config
import jobqueue
import scraper
from common import urls
from conftest import DATABASES, database, external
from connectors import oxylabs, retry
from scraping import extract, fetch, sites
from storage import db
from tasks import fetch_page

VIDEO, OTHER, SILENT, LOST = "Orchard_Ha1", "Rosewood-02", "NoWords0003", "Deleted0004"
WATCH = "https://www.youtube.com/watch?v="
THREAD = "https://www.reddit.com/r/VisitingValdoria/comments/1abc23/orchard_hall_or_rosewood/"
BRANDS = [(1, "Orchard Hall", [re.compile(r"orchard hall", re.I)])]
PAGE_PRICE = config.PROVIDER_PRICES["oxylabs"]["page"]


def reply(**kw):
    return {"metadata": {"statuses": {"http_request": {"code": 200, "tag": "HTTP_OK"}}}, **kw}


def words(*lines):
    """A subtitle track: a window event without segments, then per line its words and a line break of its own."""
    events = [{"tStartMs": 0, "id": 1}]
    for line in lines:
        first, *rest = line.split()
        events += [{"segs": [{"utf8": first}, *({"utf8": " " + w} for w in rest)]},
                   {"aAppend": 1, "segs": [{"utf8": "\n"}]}]
    return {"events": events}


def about():
    return reply(json={"results": {
        "title": "A day at Orchard Hall", "upload_date": "20260412", "uploader": "Valdoria Walks",
        "description": "The walled garden in spring.\nTickets: https://www.orchardhall.com/day-visit.",
        "generated_subtitle_languages": ["en"]}})


def unavailable(code=11202):
    failed = {"code": code, "details": "The video is unavailable."}
    return {"json": {}, "metadata": {"statuses": {"video_download": failed}}}


def comment(body, author="gardener_one", replies=""):
    return {"kind": "t1", "data": {"author": author, "author_fullname": "t2_9zz9", "body": body, "replies": replies,
                                   "body_html": f"&lt;p&gt;{body}&lt;/p&gt;", "banned_by": None}}


def listing(*children):
    return {"kind": "Listing", "data": {"children": list(children)}}


def thread(*comments, **post):
    post = {"title": "Orchard Hall &amp; Rosewood: which one?", "selftext": "One afternoon in Ellerton. Which garden?",
            "author": "valdoria_walker", "created_utc": 1775995200.0, "edited": False, "is_self": True,
            "subreddit": "VisitingValdoria", "subreddit_id": "t5_1", "url": THREAD, **post}
    return [listing({"kind": "t3", "data": post}), listing(*comments)]


TALK = thread(
    comment("Orchard Hall, for the [rose walk](https://www.orchardhall.com/rose-walk).",
            replies=listing(comment("Agreed with u/tulip\\_fan, go early.", "second_voice"))),
    comment("[deleted]", "[deleted]", listing(comment("The tea house is better at the other one.", "third_voice"))),
    comment("[removed]"), {"kind": "more", "data": {"count": 3, "children": ["x"]}})


class Oxylabs:
    """The connector's two functions, answering from dicts; what isn't there answers as the default does."""
    def __init__(self, monkeypatch):
        self.asked, self.metadata, self.subtitles, self.threads = [], {}, {}, {}
        monkeypatch.setattr(oxylabs, "youtube", self.youtube)
        monkeypatch.setattr(oxylabs, "scrape", self.scrape)

    def answer(self, name, found):
        external("an Oxylabs page request")
        self.asked.append(name)
        if isinstance(found, Exception):
            raise found
        return found

    def youtube(self, kind, video, timeout):
        default = about() if kind == "metadata" else \
            reply(json={"auto_generated": {"en": words("welcome to orchid hall")}})
        return self.answer((kind, video), getattr(self, kind).get(video, default))

    def scrape(self, url, js, location, timeout):
        assert not js and location == "US"
        found = self.threads.get(url.split("/comments/")[1].split(".json")[0], TALK)
        return self.answer(url, reply(html=json.dumps(found)) if isinstance(found, list) else found)


@pytest.fixture
def oxy(monkeypatch):
    """Both methods on, with a key."""
    monkeypatch.setenv("oxylab_key", "test")
    monkeypatch.setitem(config.SCRAPER, "site_methods", {"youtube": "oxylabs", "reddit": "oxylabs"})
    return Oxylabs(monkeypatch)


class NoDirect:
    """The direct route: these pages must never reach it."""
    resolve = None

    def get(self, url, max_bytes=None):
        raise AssertionError(f"fetched directly: {url}")


def context(allowance=20, key="test"):
    c = fetch.Context(None, key, allowance, direct=NoDirect())
    c.brands = BRANDS
    return c


def read(url, ctx=None):
    return fetch.fetch_page({"id": 1, "url": url}, ctx or context())


# ---- Which pages, and when ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    WATCH + VIDEO, f"https://m.youtube.com/watch?app=desktop&v={VIDEO}&t=93", f"https://youtu.be/{VIDEO}?t=5",
    f"https://www.youtube.com/shorts/{VIDEO}", f"https://youtube.com/embed/{VIDEO}?start=4",
    f"https://www.youtube.com/live/{VIDEO}/", f"https://www.youtube.com/v/{VIDEO}",
    f"https://consent.youtube.com/m?continue=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3D{VIDEO}%26cbrd%3D1&gl=VA",
])
def test_every_address_of_a_video_is_the_same_one(oxy, url):
    assert sites.find(url, sites.active()).address == WATCH + VIDEO


@pytest.mark.parametrize("url", [
    THREAD, "https://old.reddit.com/r/VisitingValdoria/comments/1ABC23", "https://redd.it/1abc23",
    "https://www.reddit.com/comments/1abc23/", THREAD + "k9x8y7/?context=3",
    "https://www.reddit.com/user/valdoria_walker/comments/1abc23/title/", "https://www.reddit.com/gallery/1abc23",
])
def test_every_address_of_a_thread_is_the_same_one(oxy, url):
    assert sites.find(url, sites.active()).address == "https://www.reddit.com/comments/1abc23"


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/@valdoriawalks", "https://www.youtube.com/", "https://www.youtube.com/watch?v=short",
    "https://www.youtube.com/playlist?list=PL123", "https://www.youtube.com/embed/videoseries?list=PL123",
    "https://consent.youtube.com/m?continue=https%3A%2F%2Fconsent.youtube.com%2Fm", "https://consent.youtube.com/m",
    "https://www.reddit.com/", "https://www.reddit.com/r/VisitingValdoria/", "https://i.redd.it/1abc23",
    "https://www.reddit.com/r/VisitingValdoria/comments/", "https://www.reddit.com/r/VisitingValdoria/s/AbC123",
    f"https://notyoutube.com/watch?v={VIDEO}", f"https://guide.example/?u=youtu.be/{VIDEO}", "https://[broken/watch",
])
def test_other_pages_are_not_the_methods(oxy, url):
    assert sites.find(url, sites.active()) is None


def test_the_core_reads_youtube_and_leaves_reddit(monkeypatch):
    monkeypatch.setenv("oxylab_key", "test")
    assert [m.route for m in sites.active()] == ["oxylabs_youtube"]


@pytest.mark.parametrize("setting, value", [
    ("site_methods", {"youtube": "off", "reddit": False}), ("proxy", "never"), ("max_oxylabs_per_run", 0)])
def test_a_method_that_is_off_or_cannot_ask_is_no_method(oxy, monkeypatch, setting, value):
    monkeypatch.setitem(config.SCRAPER, setting, value)
    assert sites.active() == []
    assert read(WATCH + VIDEO)["status"] == "skipped:social" and not oxy.asked


def test_without_a_key_the_pages_are_as_before(oxy, monkeypatch):
    monkeypatch.setenv("oxylab_key", "off")
    assert read(WATCH + VIDEO)["status"] == "skipped:social" and not oxy.asked


def test_reddit_off_obeys_robots(oxy, monkeypatch):
    monkeypatch.setitem(config.SCRAPER, "site_methods", {"youtube": "oxylabs", "reddit": "off"})
    ctx = context()
    ctx.direct.resolve = lambda host, port: [(2, 1, 6, "", ("93.184.216.34", 0))]
    ctx.robots.allowed = lambda url: False
    assert read(THREAD, ctx)["status"] == "skipped:robots" and not oxy.asked


def test_the_settings_know_every_method():
    assert {(s, p) for s, providers in config.SITE_METHODS.items() for p in providers} == set(sites.METHODS)


# ---- YouTube -------------------------------------------------------------------------------------------------------

def test_a_video_is_title_description_and_transcript(oxy):
    oxy.subtitles[VIDEO] = reply(json={"auto_generated": {"en": words("welcome to orchid hall", "it is spring")}})
    ctx = context()
    out = read(f"https://youtu.be/{VIDEO}", ctx)
    ex = out["extracted"]
    assert (out["status"], out["route"], out["final_url"]) == ("ok", "oxylabs_youtube", WATCH + VIDEO)
    assert ex["text_md"] == ("# A day at Orchard Hall\n\nThe walled garden in spring.\n"
                             "Tickets: https://www.orchardhall.com/day-visit.\n\nwelcome to orchid hall it is spring")
    assert (ex["title"], ex["published"], ex["lang"]) == ("A day at Orchard Hall", "2026-04-12", "en")
    assert ex["links"] == [{"url": "https://www.orchardhall.com/day-visit", "text": ""}]
    assert [m["brand"] for m in ex["mentions"]] == ["Orchard Hall"]      # the captions misspell it, the title doesn't
    assert oxy.asked == [("metadata", VIDEO), ("subtitles", VIDEO)] and ctx.oxylabs.used == 2
    assert out["cost"] == pytest.approx(2 * PAGE_PRICE) and out["location"] is None


@pytest.mark.parametrize("tracks, spoken, expected", [
    ({"uploader_provided": {"en-GB": "own"}, "auto_generated": {"en": "auto"}}, ["en"], ("en-GB", "own")),
    ({"uploader_provided": {"fr": "translated"}, "auto_generated": {"en": "auto"}}, ["en"], ("en", "auto")),
    ({"uploader_provided": {"fr": "translated", "en": "own"}, "auto_generated": {"en": "auto"}}, [], ("en", "own")),
    ({"uploader_provided": {"fr": "translated"}}, ["en"], ("fr", "translated")),
    ({"uploader_provided": {"en": ""}, "auto_generated": {"en": "auto"}}, ["en"], ("en", "auto")),
    ({}, ["en"], (None, "")),
])
def test_which_track_is_the_transcript(tracks, spoken, expected):
    tracks = {o: {lang: words(t) if t else {"events": []} for lang, t in found.items()} for o, found in tracks.items()}
    assert sites.track(tracks, spoken) == expected


def test_a_video_without_subtitles_keeps_title_and_description(oxy):
    oxy.subtitles[SILENT] = reply(json={})
    out = read(WATCH + SILENT)
    ex = out["extracted"]
    assert out["status"] == "ok" and ex["text_md"].endswith("day-visit.") and ex["lang"] is None


@pytest.mark.parametrize("code", [11201, 11202, 11203])
def test_a_video_that_is_gone_costs_one_request(oxy, code):
    oxy.metadata[LOST] = unavailable(code)
    ctx = context()
    out = read(WATCH + LOST, ctx)
    assert (out["status"], out["cost"], ctx.oxylabs.used) == ("gone", PAGE_PRICE, 1) and str(code) in out["error"]


@pytest.mark.parametrize("failure, cost", [
    (oxylabs.ScrapeError("Oxylabs HTTP 500"), PAGE_PRICE), (oxylabs.BadReply("no results"), 2 * PAGE_PRICE),
    (retry.requests.Timeout("slow"), PAGE_PRICE),
    ({"json": {}, "metadata": {"statuses": {"http_request": {"code": 613}}}}, 2 * PAGE_PRICE),
])
def test_half_a_video_is_a_failure_to_retry(oxy, failure, cost):
    oxy.subtitles[VIDEO] = failure
    out = read(WATCH + VIDEO)
    assert out["status"] == "failed" and out["extracted"] is None and out["cost"] == pytest.approx(cost)


def test_no_metadata_asks_for_no_subtitles(oxy):
    oxy.metadata[VIDEO] = reply(json={"results": {}})
    assert read(WATCH + VIDEO)["status"] == "failed" and len(oxy.asked) == 1


def test_an_unexpected_reply_fails_its_page_only(oxy):
    oxy.subtitles[VIDEO] = reply(json=["not", "tracks"])
    out = read(WATCH + VIDEO)
    assert out["status"] == "failed" and out["error"].startswith("oxylabs_youtube reply: ")


def test_one_request_left_is_not_spent_on_half_a_video(oxy):
    ctx = context(allowance=3)
    assert read(WATCH + VIDEO, ctx)["status"] == "ok"
    assert read(WATCH + OTHER, ctx)["status"] == "deferred"
    assert len(oxy.asked) == 2 and ctx.oxylabs.used == 2
    assert read(THREAD, ctx)["status"] == "ok"                           # which takes one


# ---- Reddit --------------------------------------------------------------------------------------------------------

def test_a_thread_is_its_post_and_comments_in_order(oxy):
    out = read(THREAD)
    ex = out["extracted"]
    assert oxy.asked == ["https://www.reddit.com/comments/1abc23.json?limit=500"]
    assert (out["status"], out["route"], out["location"], out["cost"]) == ("ok", "oxylabs_reddit", "US", PAGE_PRICE)
    assert ex["text_md"].split("\n\n") == [
        "# Orchard Hall & Rosewood: which one?", "One afternoon in Ellerton. Which garden?",
        "Orchard Hall, for the [rose walk](https://www.orchardhall.com/rose-walk).", "Agreed with , go early.",
        "The tea house is better at the other one."]
    assert ex["links"] == [{"url": "https://www.orchardhall.com/rose-walk", "text": "rose walk"}]
    assert (ex["published"], ex["modified"]) == ("2026-04-12", None)


def test_a_link_post_lists_its_link(oxy):
    oxy.threads["1abc23"] = thread(is_self=False, url="https://guide.example/gardens", selftext="", edited=1776081600.0)
    ex = read(THREAD)["extracted"]
    assert ex["links"] == [{"url": "https://guide.example/gardens", "text": ""}] and ex["modified"] == "2026-04-13"


def test_a_crosspost_has_the_original_text_and_its_link(oxy):
    original = {"title": "Which garden?", "selftext": "Orchard Hall has the older trees.", "author": "first_poster"}
    oxy.threads["1abc23"] = thread(is_self=False, selftext="", url="/r/ValdoriaGardens/comments/9zz/which_garden/",
                                   crosspost_parent_list=[original])
    ex = read(THREAD)["extracted"]
    assert ex["text_md"].endswith("Orchard Hall has the older trees.") and len(ex["mentions"]) == 1
    assert ex["links"] == [{"url": "https://www.reddit.com/r/ValdoriaGardens/comments/9zz/which_garden/", "text": ""}]


def test_nothing_stored_names_a_user(oxy):
    shared = {"author": "first_poster", "author_flair_text": "first_poster of Ellerton", "subreddit": "u_first_poster",
              "subreddit_id": "t5_77", "subreddit_name_prefixed": "u/first_poster",
              "permalink": "/r/u_first_poster/comments/9zz/x/",
              "url": "https://www.reddit.com/user/first_poster/comments/9zz/x/"}
    oxy.threads["1abc23"] = thread(
        comment("Thanks /u/tulip_fan and U/Tulip-Fan2! See [them](https://www.reddit.com/u/tulip_fan), or "
                "https://old.reddit.com/user/tulip_fan/."),
        crosspost_parent_list=[shared], user_reports=[["spam", "strict_mod"]], approved_by="strict_mod",
        selftext_html="&lt;a href=&quot;/u/tulip_fan&quot;&gt;u/tulip_fan&lt;/a&gt;")
    out = read(THREAD)
    for kept in (out["body"].decode(), out["extracted"]["text_md"]):
        assert not re.search(r"tulip|first_poster|strict_mod|valdoria_walker|gardener_one|t2_|t5_77", kept, re.I)
    assert "VisitingValdoria" in out["body"].decode()


@pytest.mark.parametrize("text", [
    "r/u\\_tulip_fan", "https://www.reddit.com/r/u\\_tulip\\_fan/", "u_tulip_fan", "self.u_tulip_fan",
    "https://www.reddit.com/message/compose/?to=tulip_fan&amp;subject=tulips",
    "/message/compose?to=/u/tulip_fan",
    "https://www.reddit.com/login?dest=https%3A%2F%2Fwww.reddit.com%2Fuser%2Ftulip_fan",
    "https://guide.example/go?to=https://www.reddit.com/user/tulip_fan/comments/",
    "https://guide.example/go?x=1&u=https%3A%2F%2Fold.reddit.com%2Fu%2Ftulip_fan%2F",
    "https://guide.example/go?to=https%253A%252F%252Fwww.reddit.com%252Fuser%252Ftulip_fan",
    "https://guide.example/go?to=https%3A%2F%2Fwww.reddit.com%2Fr%2Fu_tulip_fan"])
def test_every_way_to_name_a_user_is_cut(text):
    assert "tulip" not in sites.without_users({"x": text})["x"]


def test_a_message_link_is_cut_out_of_its_markup():
    markup = "&lt;a href=&quot;https://www.reddit.com{}&quot;&gt;write to me&lt;/a&gt; today"
    assert sites.without_users(markup.format("/message/compose/?to=tulip_fan")) == markup.format("")


@pytest.mark.parametrize("text", [
    "you/me and/or his/hers", "the menu/list", "https://guide.example/u/gardens and https://guide.example/user/guide",
    "r/VisitingValdoria"])
def test_what_is_no_username_stays(text):
    assert sites.without_users({"body": text}) == {"body": text}


@pytest.mark.parametrize("found, status", [
    (reply(html='{"message": "Not Found", "error": 404}'), "gone"),
    (reply(html='{"reason": "private", "message": "Forbidden", "error": 403}'), "blocked"),
    (reply(html="<html><title>Blocked</title></html>"), "failed"), (reply(html=""), "failed"),
    (reply(html="[]"), "failed"), (oxylabs.ScrapeError("Oxylabs HTTP 500"), "failed"),
])
def test_a_reply_that_is_no_thread(oxy, found, status):
    oxy.threads["1abc23"] = found
    assert read(THREAD)["status"] == status


# ---- The connector ------------------------------------------------------------------------------------------------

def test_the_youtube_request(monkeypatch):
    sent = []

    class Response:
        status_code = 200

        def json(self):
            return {"results": [{"json": {}}]}
    monkeypatch.setattr(oxylabs, "request", lambda method, path, **kw: sent.append((method, path, kw)) or Response())
    assert oxylabs.youtube("subtitles", VIDEO, 9) == {"json": {}}
    assert sent == [("POST", "/v1/scrape/media/youtube/subtitles",
                     {"retries": 0, "timeout": 9, "json": {"query": VIDEO}})]


# ---- In the queue: one read per video, what is stored, what is due ------------------------------------------------

@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        yield c


def cite(con, *addresses):
    """Pages cited by one answer each. Returns their ids."""
    ids = []
    for url in addresses:
        run = con.execute("INSERT INTO runs (run_date, started_at, status) VALUES ('2026-11-12', '2026-11-12', 'done') "
                          "RETURNING id").fetchone()[0]
        rid = con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, status) SELECT ?, MIN(id), "
                          "'chatgpt', 'US', 'done' FROM prompts RETURNING id", (run,)).fetchone()[0]
        ids.append(fetch_page.page_for(con, url)["id"])
        con.execute("INSERT INTO sources (response_id, role, page_id, rank) VALUES (?, 'cited', ?, 1)", (rid, ids[-1]))
    con.commit()
    return ids


def work(con, monkeypatch, allowance=20, key="test", limit=None):
    """One run of the task."""
    ctx = context(allowance, key)
    monkeypatch.setitem(jobqueue.TASKS["fetch_page"], "setup", lambda: {"ctx": ctx})
    jobqueue.sweep(con, "fetch_page")
    return jobqueue.work(con, "fetch_page", limit=limit)


def state(con, page_id):
    return con.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone()


def page_at(con, url):
    return con.execute("SELECT * FROM pages WHERE url_key = ?", (urls.url_key(url),)).fetchone()


def due(con):
    return [r["id"] for r in fetch_page.scrape_list(con)]


def spent(con):
    return con.execute("SELECT SUM(cost) FROM jobs").fetchone()[0]


def test_a_video_is_read_once_whatever_its_addresses(con, oxy, monkeypatch):
    ids = cite(con, WATCH + VIDEO + "&t=10", f"https://youtu.be/{VIDEO}", WATCH + VIDEO + "&t=20", WATCH + OTHER)
    work(con, monkeypatch)
    main = page_at(con, WATCH + VIDEO)
    assert [(state(con, i)["status"], state(con, i)["alias_of"]) for i in ids[:3]] == [("alias", main["id"])] * 3
    assert main["status"] == "ok" and main["url"] == WATCH + VIDEO and state(con, ids[3])["status"] == "ok"
    assert len(oxy.asked) == 4 and spent(con) == pytest.approx(4 * PAGE_PRICE)
    assert con.execute("SELECT COUNT(*) FROM page_versions").fetchone()[0] == 2
    late, = cite(con, WATCH + VIDEO + "&t=30")                    # cited later: known, no request
    work(con, monkeypatch)
    assert state(con, late)["alias_of"] == main["id"] and len(oxy.asked) == 4 and due(con) == []


def test_the_clean_address_among_its_others(con, oxy, monkeypatch):
    timed, clean = cite(con, WATCH + VIDEO + "&t=10", WATCH + VIDEO)
    work(con, monkeypatch)
    assert state(con, timed)["alias_of"] == clean and state(con, clean)["status"] == "ok"
    assert len(oxy.asked) == 2 and con.execute("SELECT COUNT(*) FROM page_versions").fetchone()[0] == 1


def test_a_video_kept_under_another_address_stays_there(con, oxy, monkeypatch):
    """Its clean address became an alias before (a redirect, when no method read the site)."""
    kept, clean, new = cite(con, THREAD, "https://www.reddit.com/comments/1abc23", "https://redd.it/1abc23")
    out = read(THREAD) | {"final_url": THREAD}
    fetch_page.store(con, state(con, kept), out)
    con.execute("UPDATE pages SET status = 'alias', alias_of = ? WHERE id = ?", (kept, clean))
    fetch_page.refetch(con, [kept])
    con.commit()
    work(con, monkeypatch)
    assert state(con, new)["alias_of"] == kept and state(con, clean)["alias_of"] == kept
    assert (state(con, kept)["status"], state(con, kept)["alias_of"]) == ("ok", None)


def test_a_page_that_becomes_an_alias_takes_its_aliases_along(con, oxy, monkeypatch):
    kept, other = cite(con, THREAD, "https://guide.example/thread")
    out = read(THREAD) | {"final_url": THREAD}
    fetch_page.store(con, state(con, kept), out)
    con.execute("UPDATE pages SET status = 'alias', alias_of = ? WHERE id = ?", (kept, other))
    fetch_page.refetch(con, [kept])
    con.commit()
    work(con, monkeypatch)
    main = page_at(con, "https://www.reddit.com/comments/1abc23")["id"]
    assert state(con, kept)["alias_of"] == main and state(con, other)["alias_of"] == main


@pytest.mark.parametrize("on", [True, False])
def test_a_read_page_is_refetched_through_any_of_its_addresses(con, oxy, monkeypatch, on):
    timed, = cite(con, WATCH + VIDEO + "&t=10")
    work(con, monkeypatch)
    main = page_at(con, WATCH + VIDEO)
    if not on:
        monkeypatch.setitem(config.SCRAPER, "site_methods", {"youtube": "off", "reddit": "off"})
        assert fetch_page.refetch(con, [timed]) == 1 and state(con, timed)["alias_of"] == main["id"]
        return
    assert fetch_page.refetch(con, [timed]) == 1 and due(con) == [main["id"]]
    con.commit()
    oxy.subtitles[VIDEO] = reply(json={"auto_generated": {"en": words("the roses are out")}})
    work(con, monkeypatch)
    current = state(con, main["id"])["current_version_id"]
    v = con.execute("SELECT * FROM page_versions WHERE id = ?", (current,)).fetchone()
    assert v["text_md"].endswith("the roses are out") and len(oxy.asked) == 4


def test_what_a_run_cannot_ask_waits_without_an_attempt(con, oxy, monkeypatch):
    first, second = cite(con, WATCH + VIDEO, WATCH + OTHER)
    work(con, monkeypatch, allowance=3)
    done, waits = sorted((state(con, i) for i in (first, second)), key=lambda p: p["status"] != "ok")
    assert (done["status"], waits["status"], waits["attempts"]) == ("ok", None, 0) and len(oxy.asked) == 2
    fetch_page.refetch(con, [done["id"]])
    con.commit()
    work(con, monkeypatch, key=None)                              # --direct-only
    assert (state(con, done["id"])["status"], state(con, done["id"])["attempts"]) == ("ok", 0) and len(oxy.asked) == 2
    con.execute("UPDATE pages SET next_fetch = '2026-11-13T00:00:00+00:00' WHERE next_fetch IS NOT NULL")   # later
    con.commit()
    assert sorted(due(con)) == sorted([first, second])
    work(con, monkeypatch)
    assert {state(con, i)["status"] for i in (first, second)} == {"ok"} and len(oxy.asked) == 6


def test_a_failed_read_is_retried_like_any_page(con, oxy, monkeypatch):
    oxy.subtitles[VIDEO] = oxylabs.ScrapeError("Oxylabs HTTP 500")
    ids = cite(con, WATCH + VIDEO, WATCH + VIDEO + "&t=10")
    work(con, monkeypatch)
    for p in (state(con, i) for i in ids):
        assert (p["status"], p["attempts"], p["alias_of"]) == ("failed", 1, None) and p["next_fetch"]
    assert len(oxy.asked) == 2 and spent(con) == pytest.approx(PAGE_PRICE)


def test_a_video_asked_for_in_vain_is_not_asked_again_in_the_run(con, oxy, monkeypatch):
    oxy.metadata[LOST] = unavailable()
    ids = cite(con, WATCH + LOST, WATCH + LOST + "&t=10", f"https://youtu.be/{LOST}")
    monkeypatch.setitem(config.TASKS["fetch_page"], "batch_size", 1)     # each address in a claim of its own
    work(con, monkeypatch)
    assert [state(con, i)["status"] for i in ids] == ["gone"] * 3
    assert len(oxy.asked) == 1 and spent(con) == pytest.approx(PAGE_PRICE)


def test_a_shared_read_that_raises_fails_only_its_own_pages(con, oxy, monkeypatch):
    a, b, good = cite(con, WATCH + VIDEO + "&t=10", WATCH + VIDEO + "&t=20", WATCH + OTHER)
    real = fetch_page.fetch_page

    def fails(page, ctx):
        if VIDEO in page["url"]:
            raise ValueError("a bug")
        return real(page, ctx)
    monkeypatch.setattr(fetch_page, "fetch_page", fails)
    assert not work(con, monkeypatch, limit=3)["stopped"]
    jobs = {int(r["item_key"].split(":")[0]): r for r in con.execute("SELECT * FROM jobs")}
    assert [jobs[i]["last_error"] for i in (a, b)] == ["fetch: ValueError: a bug"] * 2
    assert jobs[good]["status"] == "done" and jobs[good]["cost"] == pytest.approx(2 * PAGE_PRICE)


def test_two_jobs_of_one_page_in_a_claim_are_one_read(con, oxy, monkeypatch):
    """A job left queued, and the one of a later due date."""
    a, b = cite(con, WATCH + VIDEO, WATCH + OTHER)
    con.execute("INSERT INTO jobs (task, item_key, version, priority) VALUES ('fetch_page', ?, ?, 1)",
                (f"{a}:2026-11-13T00:00:00+00:00", fetch_page.VERSION))
    con.commit()
    work(con, monkeypatch)
    assert [r[0] for r in con.execute("SELECT status FROM jobs")] == ["done"] * 3
    kept = {r[0]: r[1] for r in con.execute("SELECT page_id, final_url FROM page_versions")}
    assert kept == {a: WATCH + VIDEO, b: WATCH + OTHER}
    assert len(oxy.asked) == 4 and spent(con) == pytest.approx(4 * PAGE_PRICE)


def test_the_clean_address_in_a_later_claim_is_not_read_again(con, oxy, monkeypatch):
    monkeypatch.setitem(config.TASKS["fetch_page"], "batch_size", 1)
    videos = [VIDEO, OTHER, SILENT]
    timed = skipped(con, *(WATCH + v + "&t=10" for v in videos))
    clean = skipped(con, *(WATCH + v for v in videos))
    counts = fetch_page.retry_skipped(con)["oxylabs_youtube"]
    con.commit()
    work(con, monkeypatch, limit=4)                                    # the last two stay queued for the next run
    assert con.execute("SELECT COUNT(*) FROM jobs WHERE status = 'queued'").fetchone()[0] == 2
    monkeypatch.setitem(oxy.subtitles, VIDEO, reply(json={"auto_generated": {"en": words("another take")}}))
    work(con, monkeypatch)
    assert len(oxy.asked) == counts["requests"] == 6 and spent(con) == pytest.approx(counts["cost"])
    assert [state(con, i)["alias_of"] for i in timed] == clean and due(con) == []
    assert {state(con, i)["status"] for i in clean} == {"ok"}
    assert con.execute("SELECT COUNT(*) FROM page_versions").fetchone()[0] == 3
    assert {r[0] for r in con.execute("SELECT status FROM jobs")} == {"done"}
    fetch_page.refetch(con, clean[:1])                                 # by hand: read again
    con.execute("UPDATE pages SET next_fetch = '2026-11-13T00:00:00+00:00' WHERE next_fetch IS NOT NULL")   # later
    con.commit()
    work(con, monkeypatch)
    assert len(oxy.asked) == 8


def test_a_refused_account_gives_the_pages_back_and_records_what_was_paid(con, oxy, monkeypatch):
    oxy.subtitles[VIDEO] = retry.QuotaExceeded("HTTP 429", response=None)
    a, b = cite(con, WATCH + VIDEO, WATCH + VIDEO + "&t=10")
    assert work(con, monkeypatch)["stopped"] == 1
    assert [tuple(j) for j in con.execute("SELECT status, attempts FROM jobs")] == [("queued", 0)] * 2
    assert state(con, a)["status"] is None and spent(con) == pytest.approx(PAGE_PRICE)


def test_the_stored_reply_is_read_again_by_its_method(con, oxy, monkeypatch):
    cite(con, WATCH + VIDEO, THREAD)
    work(con, monkeypatch)
    before = {r["id"]: r["text_md"] for r in con.execute("SELECT id, text_md FROM page_versions")}
    con.execute("UPDATE page_versions SET text_md = 'old', content_hash = 'old' || id, extractor_version = NULL")
    con.commit()
    monkeypatch.setitem(config.SCRAPER, "site_methods", {"youtube": "off", "reddit": "off"})   # reading needs none on
    monkeypatch.setattr(extract, "extract", lambda *a: pytest.fail("read as HTML"))
    counts = fetch_page.reextract(con)
    assert counts["read"] == counts["changed"] == 2 and not fetch_page.reextract_due(con)
    assert {r["id"]: r["text_md"] for r in con.execute("SELECT id, text_md FROM page_versions")} == before
    stored = {r["route"]: json.loads(gzip.decompress(bytes(r["html_gz"])))
              for r in con.execute("SELECT route, html_gz FROM page_versions")}
    assert set(stored["oxylabs_youtube"]) == {"metadata", "subtitles"} and len(stored["oxylabs_reddit"]) == 2


# ---- Skipped pages, by hand ---------------------------------------------------------------------------------------

def skipped(con, *addresses, status="skipped:social"):
    ids = cite(con, *addresses)
    for i in ids:
        con.execute("UPDATE pages SET status = ? WHERE id = ?", (status, i))
        con.execute("INSERT INTO jobs (task, item_key, version, status, created_at, updated_at) VALUES "
                    "('fetch_page', ?, ?, 'done', '2026-11-12', '2026-11-12')", (f"{i}:new", fetch_page.VERSION))
    con.commit()
    return ids


def test_skipped_pages_are_read_only_when_asked(con, oxy, monkeypatch):
    videos = skipped(con, WATCH + VIDEO, WATCH + VIDEO + "&t=10", WATCH + OTHER)
    threads = skipped(con, THREAD, status="skipped:robots")
    others = skipped(con, "https://www.youtube.com/@valdoriawalks", "https://www.facebook.com/orchardhall")
    assert due(con) == []
    counts = fetch_page.retry_skipped(con, dry_run=True)
    con.commit()
    assert counts == {
        "oxylabs_youtube": {"pages": 3, "reads": 2, "requests": 4, "cost": pytest.approx(4 * PAGE_PRICE)},
        "oxylabs_reddit": {"pages": 1, "reads": 1, "requests": 1, "cost": pytest.approx(PAGE_PRICE)}}
    assert due(con) == [] and not oxy.asked
    assert fetch_page.retry_skipped(con) == counts
    con.commit()
    assert sorted(due(con)) == sorted(videos + threads)
    work(con, monkeypatch)
    assert len(oxy.asked) == 5 and spent(con) == pytest.approx(5 * PAGE_PRICE) and due(con) == []
    assert {state(con, i)["status"] for i in videos + threads} == {"ok", "alias"}
    assert {state(con, i)["status"] for i in others} == {"skipped:social"}
    assert fetch_page.retry_skipped(con, dry_run=True) == {}


def test_a_method_that_is_off_makes_no_page_due(con, oxy, monkeypatch):
    skipped(con, THREAD, status="skipped:robots")
    monkeypatch.setitem(config.SCRAPER, "site_methods", {"youtube": "oxylabs", "reddit": "off"})
    assert fetch_page.retry_skipped(con) == {} and due(con) == []


def test_the_list_says_what_a_method_reads(con, oxy, monkeypatch, capsys):
    cite(con, WATCH + VIDEO, "https://www.youtube.com/@valdoriawalks", THREAD)
    assert sorted((r["skip"] or "", bool(r["hit"])) for r in fetch_page.scrape_list(con)) == [
        ("", True), ("", True), ("skipped:social", False)]
    scraper.print_list(con)
    out = capsys.readouterr().out
    assert "skipped:social 1; 2 to fetch" in out and "oxylabs_youtube 1" in out and "oxylabs_reddit 1" in out


@pytest.mark.parametrize("key, start", [("test", "oxylabs_js"), ("off", "direct")])
def test_the_list_says_where_a_site_starts(con, oxy, monkeypatch, capsys, key, start):
    monkeypatch.setenv("oxylab_key", key)
    cite(con, "https://guide.example/best-gardens")
    con.execute("INSERT INTO domains (domain, route) VALUES ('guide.example', 'oxylabs_js') "
                "ON CONFLICT (domain) DO UPDATE SET route = excluded.route")
    scraper.print_list(con)
    assert f"Starting route: {start} 1" in capsys.readouterr().out


def test_the_command_line_dry_run_writes_nothing(tmp_path, oxy, monkeypatch, capsys):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    con = db.connect()
    db.seed(con)
    page, = skipped(con, WATCH + VIDEO)
    before = tuple(state(con, page))
    monkeypatch.setattr("sys.argv", ["scraper.py", "--retry-skipped", "--dry-run"])
    scraper.main()
    assert "oxylabs_youtube: 1 pages, 1 distinct reads, up to 2 requests, about $0.002" in capsys.readouterr().out
    assert tuple(state(con, page)) == before and not oxy.asked
    monkeypatch.setattr("sys.argv", ["scraper.py", "--retry-skipped", "--direct-only"])
    with pytest.raises(SystemExit):
        scraper.main()
