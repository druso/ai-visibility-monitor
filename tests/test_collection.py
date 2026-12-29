"""Collections and their replies, from opening to their end (docs/database.md, "Reply"): sent, polled, stored, read and
ended through each provider's adapter, with the connectors faked: no API calls. Run with:  .venv/bin/pytest"""
import gzip
import sqlite3
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import builders
import pytest
import requests

import collect
import config
import redo
import tick
from analysis import light
from collection import reading, replies
from conftest import DATABASES, database
from connectors import brightdata, oxylabs, retry
from extraction import parsers, store
from figures import basis
from operations import status as ops
from storage import alerts, config_tables, db, retries, schedule
from test_extract import BASE, gemini

GOTO = "https://www.google.com/goto?url="
EMPTY = {"results": [{"json": {}}]}
SERP = {"results": [{"json": {"results": {"organic": [{"pos": 1, "url": "https://b.eu/guide", "title": "Guide"}]}}}]}
NOT_LOADED = {"results": [{"json": {}, "markdown": "**AI Overview**\n\n### AI Mode reply for q\n\nLoading...\n\n"
                                                   "Show more\n\n## Web results\n"}]}
TRUNCATED = {"results": [{"json": {}, "markdown": "### AI Mode reply for q\n\nGardens are great.\n\nTop Gardens\n\n"
                                                  "AI responses may include mistakes.\n"}]}
AI_MODE_REDIRECT = {"results": [{"json": {"response_text": "Orchard Hall is open.", "links": [], "citations": [
    {"text": "Orchard Hall is open.", "urls": [GOTO + "a"]}]}}]}


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")   # where collect.main() connects
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        yield c


class Oxylabs:
    """The provider: every question is taken as job "<engine>"; `answers` says what a poll gives (an exception is
    raised, None is a job still running)."""

    def __init__(self):
        self.answers = {"chatgpt": gemini(BASE), "gemini": gemini(BASE), "google_ai_overview": SERP,
                        "google_ai_mode": gemini(BASE)}
        self.sent, self.refuses = [], {}

    def submit(self, engine, prompt, location):
        self.sent.append(engine)
        if engine in self.refuses:
            raise self.refuses[engine]
        return engine

    def fetch(self, request_id):
        answer = self.answers[request_id]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def oxy(monkeypatch):
    fake = Oxylabs()
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(brightdata, "authorize", lambda: False)
    monkeypatch.setattr(oxylabs, "submit", fake.submit)
    monkeypatch.setattr(oxylabs, "fetch", fake.fetch)
    clock = [0]   # stands still but for the wait between two polls: as many polls per call, however slow the machine
    monkeypatch.setattr(replies, "time", SimpleNamespace(time=lambda: clock[0],
                                                         sleep=lambda s: clock.__setitem__(0, clock[0] + s)))
    return fake


def open_one(con, day=2, provider="oxylabs", kind="scheduled"):
    """A new collection of prompt 1 on every engine, not sent."""
    (collection_id,) = replies.open_collections(con, [provider], kind, f"2026-11-{day:02}T00:00:00+00:00", {1})
    con.commit()
    return collection_id


def work(con, provider="oxylabs"):
    """What a tick does once: send, poll while anything is ready."""
    replies.submit_queued(con, provider)
    return replies.poll_pending(con, [provider], timeout_s=1)


def state(con, collection_id, engine=None):
    found = {r["engine"]: (r["status"], r["error"]) for r in con.execute(
        "SELECT engine, status, error FROM replies WHERE collection_id = ?", (collection_id,))}
    return found[engine] if engine else found


def ended(con, collection_id):
    return con.execute("SELECT ended_at FROM collections WHERE id = ?", (collection_id,)).fetchone()[0] is not None


def one(con, sql, *params):
    return con.execute(sql, params).fetchone()[0]


def sent_at(con, engine, hours_ago):
    at = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    con.execute("UPDATE replies SET submitted_at = ? WHERE engine = ?", (at.isoformat(timespec="seconds"), engine))
    con.commit()


def http_error(status):
    r = requests.Response()
    r.status_code = status
    return requests.HTTPError(f"HTTP {status}", response=r)


# ---- A collection from start to end ---------------------------------------------------------------------------------

def test_a_collection_through_oxylabs(con, oxy):
    oxy.answers["chatgpt"] = None   # still running after the poll window
    collection_id = open_one(con)
    assert state(con, collection_id) == {e: ("queued", None) for e in config.ENGINES}
    assert work(con) == (3, 1)
    assert state(con, collection_id) == {"chatgpt": ("pending", None), "gemini": ("read", None),
                                         "google_ai_overview": ("read", None), "google_ai_mode": ("read", None)}
    assert not ended(con, collection_id)
    assert dict(map(tuple, con.execute("SELECT engine, has_answer FROM current_answers"))) == {
        "gemini": 1, "google_ai_overview": 0, "google_ai_mode": 1}
    assert {r[0] for r in con.execute("SELECT b.name FROM mentions m JOIN brands b ON b.id = m.brand_id")} == {
        "Orchard Hall", "Rosewood Gardens"}
    oxy.answers["chatgpt"] = gemini(BASE)
    assert replies.poll_pending(con, ["oxylabs"], 1) == (1, 0) and ended(con, collection_id)
    assert len(oxy.sent) == 4


def test_a_collection_through_bright_data(con, monkeypatch):
    sent = {}

    def submit(engine, rows):
        sent[engine] = [r["id"] for r in rows]
        return engine

    def fetch(engine):
        record = {"input": {"index": str(sent[engine][0])}}
        return {"google_ai_mode": [],                                  # the record never came back
                "gemini": [{**record, "error": "blocked", "error_code": "dead_page"}],
                "google_ai_overview": [{**record, "organic": [{"link": "https://b.eu/guide", "title": "Guide"}]}],
                "chatgpt": [{**record, "answer_text_markdown": "Orchard Hall is the best.",
                             "citations": [{"url": "https://b.eu/guide"}], "page_html": "<html>dropped</html>"}]}[engine]
    monkeypatch.setattr(brightdata, "authorize", lambda: True)
    monkeypatch.setattr(brightdata, "submit", submit)
    monkeypatch.setattr(brightdata, "fetch", fetch)
    monkeypatch.setattr(replies, "POLL_EVERY_S", 0)
    collection_id = open_one(con, provider="brightdata")
    assert work(con, "brightdata") == (4, 0)
    assert state(con, collection_id) == {
        "chatgpt": ("read", None), "google_ai_overview": ("read", None), "gemini": ("queued", "dead_page: blocked"),
        "google_ai_mode": ("queued", "no record for this prompt in the snapshot")}
    assert "page_html" not in store.raw_reply(con, sent["chatgpt"][0])   # slimmed before storing
    replies.collect(con, ["brightdata"], timeout_s=5)                    # until no attempt is left
    row = ops.collections(con, 1).iloc[0]
    assert ended(con, collection_id) and (row["replies"], row["n_read"], row["n_failed"]) == (4, 2, 2)


# ---- What a reply becomes -------------------------------------------------------------------------------------------

NO_TEXT = "the reply has no answer text"
NOTHING = "the reply has neither an AI Overview nor organic results"
TEXT = "Orchard Hall is the best."
BD_ORGANIC = {"organic": [{"link": "https://b.eu/guide", "title": "Guide"}]}


@pytest.mark.parametrize("provider, engine, raw, status, error, has_answer", [
    ("oxylabs", "chatgpt", EMPTY, "unreadable", NO_TEXT, None),
    ("oxylabs", "gemini", EMPTY, "unreadable", NO_TEXT, None),
    ("oxylabs", "google_ai_mode", EMPTY, "unreadable", NO_TEXT, None),
    ("oxylabs", "google_ai_overview", SERP, "read", None, 0),
    ("oxylabs", "google_ai_overview", EMPTY, "unreadable", NOTHING, None),
    ("oxylabs", "google_ai_overview", NOT_LOADED, "unreadable", "AI Overview not loaded", None),
    ("oxylabs", "google_ai_overview", TRUNCATED, "read", None, 1),
    ("oxylabs", "gemini", gemini(BASE), "read", None, 1),
    ("brightdata", "chatgpt", {}, "unreadable", NO_TEXT, None),
    ("brightdata", "gemini", {}, "unreadable", NO_TEXT, None),
    ("brightdata", "google_ai_mode", {}, "unreadable", NO_TEXT, None),
    ("brightdata", "google_ai_overview", BD_ORGANIC, "read", None, 0),
    ("brightdata", "google_ai_overview", {}, "unreadable", NOTHING, None),
    ("brightdata", "chatgpt", {"answer_text_markdown": TEXT}, "read", None, 1),
    ("oxylabs", "chatgpt", {"results": [{"json": {"response_text": 7}}]}, "unreadable", "parse: ", None),
    ("brightdata", "chatgpt", {"citations": 7, "answer_text_markdown": TEXT}, "unreadable", "parse: ", None),
])
def test_unreadable_or_no_answer(con, provider, engine, raw, status, error, has_answer):
    collection = builders.collection(con, provider=provider, ended_at=None)
    reply_id = builders.received(con, collection, raw, engine=engine)
    assert reading.read_received(con) == {status: 1}
    row = con.execute("SELECT r.status, r.error, a.has_answer FROM replies r LEFT JOIN answers a ON a.id = r.answer_id "
                      "WHERE r.id = ?", (reply_id,)).fetchone()
    assert (row["status"], row["has_answer"]) == (status, has_answer)
    assert row["error"] == error or error == "parse: " and row["error"].startswith(error)
    assert replies.end(con) == [collection]   # neither keeps the collection open


def test_a_failed_attempt_is_queued_again_until_none_is_left(con, oxy):
    oxy.answers["gemini"] = RuntimeError("job faulted")
    collection_id = open_one(con)
    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        assert not ended(con, collection_id)
        work(con)
        status = "queued" if attempt < config.MAX_ATTEMPTS else "failed"
        assert state(con, collection_id, "gemini") == (status, "RuntimeError: job faulted")
        assert one(con, "SELECT attempts FROM replies WHERE engine = 'gemini'") == attempt
    assert ended(con, collection_id)
    assert oxy.sent.count("gemini") == config.MAX_ATTEMPTS and oxy.sent.count("chatgpt") == 1
    assert work(con) == (0, 0) and oxy.sent.count("gemini") == config.MAX_ATTEMPTS   # given up


def test_a_refused_question_uses_an_attempt(con, oxy):
    oxy.refuses["gemini"] = http_error(400)
    collection_id = open_one(con)
    work(con)
    assert state(con, collection_id, "gemini") == ("queued", "HTTPError: HTTP 400")
    assert one(con, "SELECT attempts FROM replies WHERE engine = 'gemini'") == 1
    replies.collect(con, ["oxylabs"], timeout_s=60)
    assert state(con, collection_id, "gemini")[0] == "failed" and ended(con, collection_id)


@pytest.mark.parametrize("raw, reason, last", [(NOT_LOADED, "AI Overview not loaded", "unreadable"),
                                               (TRUNCATED, "AI Overview truncated", "read")])
def test_an_incomplete_ai_overview_is_collected_again_and_its_last_reply_kept(con, oxy, raw, reason, last):
    oxy.answers["google_ai_overview"] = raw
    collection_id = open_one(con)
    for _ in range(config.MAX_ATTEMPTS - 1):
        work(con)
        assert state(con, collection_id, "google_ai_overview") == ("queued", reason)
    assert one(con, "SELECT COUNT(*) FROM replies WHERE raw_json IS NOT NULL") == 3
    work(con)
    assert state(con, collection_id, "google_ai_overview") == (last, reason if last == "unreadable" else None)
    row = con.execute("SELECT raw_json, cost FROM replies WHERE engine = 'google_ai_overview'").fetchone()
    assert row["raw_json"] and ended(con, collection_id)
    assert row["cost"] == pytest.approx(
        config.MAX_ATTEMPTS * config.PROVIDER_PRICES["oxylabs"]["google_ai_overview"])   # each was delivered


def test_a_reply_the_parser_crashes_on_is_kept_and_read_once_it_is_fixed(con, oxy, monkeypatch):
    real = parsers.parse

    def broken(provider, engine, raw):
        if engine == "chatgpt":
            raise KeyError("a parser bug")
        return real(provider, engine, raw)
    monkeypatch.setattr(parsers, "parse", broken)
    collection_id = open_one(con)
    assert work(con) == (4, 0) and ended(con, collection_id)
    status, error = state(con, collection_id, "chatgpt")
    assert status == "unreadable" and error.startswith("parse: KeyError")
    assert state(con, collection_id, "gemini") == ("read", None)   # the others of the round are stored
    assert one(con, "SELECT raw_json FROM replies WHERE engine = 'chatgpt'") is not None
    work(con)
    assert oxy.sent.count("chatgpt") == 1                          # never bought again
    monkeypatch.setattr(parsers, "parse", real)
    assert builders.read_again(con, everything=False) == {"read": 1}
    assert state(con, collection_id, "chatgpt") == ("read", None)


# ---- Given up -------------------------------------------------------------------------------------------------------

def test_a_reply_never_answered_ends_after_a_day(con, oxy):
    """Whether the provider says "still running", fails, or can't be asked at all."""
    oxy.answers["chatgpt"] = None
    collection_id = open_one(con)
    for attempt in range(1, config.MAX_ATTEMPTS + 1):
        work(con)
        sent_at(con, "chatgpt", 23)
        assert replies.expire(con) == 0 and state(con, collection_id, "chatgpt") == ("pending", None)
        sent_at(con, "chatgpt", 25)
        assert replies.poll_pending(con, [], 1)[0] == 1            # no provider to ask: its key is gone
        assert state(con, collection_id, "chatgpt") == ("queued" if attempt < config.MAX_ATTEMPTS else "failed",
                                                        "no reply 24 h after it was sent")
    assert ended(con, collection_id) and oxy.sent.count("chatgpt") == config.MAX_ATTEMPTS


def test_the_next_collection_closes_the_older_one(con, oxy):
    """What wasn't sent is failed with the last attempt's reason, redirects are given up and their answer written, and
    a question already sent is still received."""
    oxy.answers.update(chatgpt=None, gemini=RuntimeError("job faulted"), google_ai_mode=AI_MODE_REDIRECT)
    first = open_one(con)
    work(con)
    assert state(con, first, "google_ai_mode") == ("received", None)
    con.execute("UPDATE replies SET status = 'queued', error = NULL, answer_id = NULL WHERE engine = 'google_ai_overview'")
    con.commit()

    second = open_one(con, 9)
    assert state(con, first) == {
        "chatgpt": ("pending", None), "gemini": ("failed", "not sent before the next collection; last attempt: "
                                                           "RuntimeError: job faulted"),
        "google_ai_overview": ("failed", "not sent before the next collection"), "google_ai_mode": ("read", None)}
    assert tuple(con.execute("SELECT status, error FROM reply_redirects").fetchone()) == (
        "given_up", "not looked up before the next collection")
    assert '"cited"' in one(con, "SELECT not_told FROM answers a JOIN replies r ON r.answer_id = a.id "
                                 "WHERE r.engine = 'google_ai_mode'")
    assert not ended(con, first) and state(con, second, "gemini") == ("queued", None)

    oxy.answers["chatgpt"] = gemini(BASE)
    replies.poll_pending(con, ["oxylabs"], 1)
    assert state(con, first, "chatgpt") == ("read", None) and ended(con, first) and not ended(con, second)


def test_an_older_collection_buys_nothing_more(con, oxy):
    """A question sent before the next collection and failing after it isn't sent again, but a paid reply is kept."""
    oxy.answers.update(chatgpt=None, google_ai_overview=None)
    first = open_one(con)
    work(con)
    open_one(con, 9)
    oxy.answers.update(chatgpt=RuntimeError("job faulted"), google_ai_overview=TRUNCATED)
    replies.poll_pending(con, ["oxylabs"], 1)
    assert state(con, first, "chatgpt") == (
        "failed", "RuntimeError: job faulted; not sent again: the next collection has started")
    assert state(con, first, "google_ai_overview") == ("read", None) and ended(con, first)


def test_opening_a_collection_is_all_or_nothing(con, oxy, monkeypatch):
    """A failure at the last step of closing the older one leaves both as they were."""
    oxy.answers.update(chatgpt=None, google_ai_mode=AI_MODE_REDIRECT)
    first = open_one(con)
    work(con)
    con.execute("UPDATE replies SET status = 'queued', answer_id = NULL WHERE engine = 'gemini'")
    con.commit()
    everything = lambda: [[tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in (   # noqa: E731
        "collections", "replies", "reply_redirects", "answers", "sources", "mentions")]
    before = everything()

    def crash(c):
        assert state(c, first, "google_ai_mode")[0] == "read"   # everything is done by now
        raise RuntimeError("the disk is full")
    with monkeypatch.context() as m:
        m.setattr(replies, "end", crash)
        with pytest.raises(RuntimeError):
            open_one(con, 9)
    con.rollback()
    assert everything() == before
    assert open_one(con, 9) and state(con, first, "google_ai_mode") == ("read", None)


def test_another_providers_collection_closes_nothing(con, oxy, monkeypatch):
    first = open_one(con)
    monkeypatch.setattr(brightdata, "authorize", lambda: True)
    open_one(con, 9, provider="brightdata")
    assert {s for s, _ in state(con, first).values()} == {"queued"}


# ---- Tried again by hand --------------------------------------------------------------------------------------------

def test_a_failed_reply_tried_again_by_hand_counts_once_read(con, oxy):
    oxy.answers["gemini"] = RuntimeError("job faulted")
    collection_id = open_one(con)
    replies.collect(con, ["oxylabs"], timeout_s=600)
    ended_at = one(con, "SELECT ended_at FROM collections")
    (failed,) = retries.failed(con)
    assert (failed["what"], failed["attempts"], failed["reason"]) == ("reply", config.MAX_ATTEMPTS,
                                                                      "RuntimeError: job faulted")
    assert ", gemini: " in failed["item"] and failed["price"] == "$0.0015"
    f = basis.Filters("oxylabs", "2026-11-02", 1)
    read = lambda: len(basis.answers(con, replace(f, branded=None)))   # noqa: E731
    before = read()

    oxy.answers["gemini"] = gemini(BASE)
    assert retries.again(con, "Sam", [("reply", failed["id"])]) == {"reply": 1}
    assert state(con, collection_id, "gemini") == ("queued", "RuntimeError: job faulted")   # the reason stays
    assert ended(con, collection_id) and read() == before
    assert one(con, "SELECT editor FROM config_changes WHERE table_name = 'replies'") == "Sam"
    work(con)
    assert state(con, collection_id, "gemini") == ("read", None) and read() == before + 1
    assert one(con, "SELECT ended_at FROM collections") == ended_at
    assert retries.again(con, "Sam", [("reply", failed["id"])]) == {}   # nothing failed any more


def test_a_failed_reply_of_an_older_collection_is_refused(con, oxy):
    first = open_one(con)
    open_one(con, 9)
    ids = [r[0] for r in con.execute("SELECT id FROM replies WHERE collection_id = ?", (first,))]
    assert retries.failed(con) == []
    with pytest.raises(config_tables.ConfigError, match="oxylabs collection of 2026-11-02.*a later one has started"):
        retries.again(con, "Sam", [("reply", i) for i in ids])
    assert {s for s, _ in state(con, first).values()} == {"failed"}


def test_only_replies_still_failed_are_queued_again_and_logged(con, oxy, monkeypatch):
    """Someone else can have queued one between the check and the change: it keeps the attempts it has used since."""
    first = open_one(con)
    con.execute("UPDATE replies SET status = 'failed', attempts = 3, error = 'boom'")
    con.commit()
    a, b, *_ = [r[0] for r in con.execute("SELECT id FROM replies ORDER BY id")]
    real, logged = config_tables.log, []

    def log(c, editor, table, key, *more):
        if not logged:
            c.execute("UPDATE replies SET status = 'pending', attempts = 1 WHERE id = ?", (b,))
        logged.append(key)
        real(c, editor, table, key, *more)
    monkeypatch.setattr(config_tables, "log", log)
    assert retries.again(con, "Sam", [("reply", a), ("reply", b)]) == {"reply": 1} and logged == [a]
    assert tuple(con.execute("SELECT status, attempts FROM replies WHERE id = ?", (b,)).fetchone()) == ("pending", 1)
    assert one(con, "SELECT COUNT(*) FROM config_changes WHERE table_name = 'replies'") == 1 and ended(con, first) is False


@pytest.mark.parametrize("key", [True, False], ids=["key", "no key"])
def test_a_reply_queued_by_hand_while_the_next_collection_opens_is_not_sent(con, oxy, key):
    """It ends instead, and with it its collection, whether the provider can be asked or not."""
    first = open_one(con)
    work(con)
    second = open_one(con, 9)
    con.execute("UPDATE collections SET ended_at = NULL WHERE id = ?", (first,))
    con.execute("UPDATE replies SET status = 'queued', attempts = 0, error = 'boom', answer_id = NULL "
                "WHERE collection_id = ? AND engine = 'gemini'", (first,))
    con.commit()
    oxy.sent.clear()
    if key:
        assert replies.submit_queued(con, "oxylabs") == 4 and sorted(oxy.sent) == sorted(config.ENGINES)
        assert state(con, first, "gemini") == ("queued", "boom")
    assert replies.poll_pending(con, ["oxylabs"] if key else [], 1)[0] == (5 if key else 1)
    assert state(con, first, "gemini") == ("failed", "not sent before the next collection; last attempt: boom")
    assert ended(con, first) and ended(con, second) is key


# ---- An error that isn't the reply's --------------------------------------------------------------------------------

TABLES = ("answers", "sources", "mentions", "pages", "quotes", "answer_light", "answer_sites", "source_light")


def counts(con):
    """The rows a reading writes, the search index included."""
    found = one(con, "SELECT COUNT(*) FROM answers_fts") if isinstance(con, sqlite3.Connection) else 0
    return {t: one(con, f"SELECT COUNT(*) FROM {t}") for t in TABLES} | {"found": found}


def stored(con, *engines, day=2, **more):
    """A collection under way with one stored reply per engine; their ids."""
    collection_id = builders.collection(con, f"2026-11-{day:02}", ended_at=None)
    ids = [builders.received(con, collection_id, gemini(BASE), 1, e, **more) for e in engines]
    con.commit()
    return collection_id, ids


@pytest.fixture
def light_fails():
    real = light.answers

    def broken(con, answer_ids, setup, **more):
        if one(con, "SELECT r.engine FROM answers a JOIN replies r ON r.id = a.reply_id WHERE a.id = ?",
               answer_ids[0]) == "gemini":
            raise RuntimeError("deadlock detected")
        real(con, answer_ids, setup, **more)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(light, "answers", broken)
        yield m


def test_a_brand_deleted_during_the_poll_is_named_by_the_replies_read_with_it(con):
    """The settings were loaded before: the version kept with the answer says so. The next tick reads without it."""
    collection_id, (reply_id,) = stored(con, "chatgpt")
    setup = light.load(con)
    config_tables.delete_brand(con, "test", "Rosewood Gardens")
    row = {"id": reply_id, "engine": "chatgpt", "provider": "oxylabs"}
    assert reading.read(con, row, setup) == "read"
    con.commit()
    other, _ = stored(con, "chatgpt", day=3)
    assert reading.read_received(con) == {"read": 1} and state(con, other, "chatgpt") == ("read", None)
    assert [tuple(r) for r in con.execute(
        "SELECT m.answer_id, b.name FROM mentions m JOIN brands b ON b.id = m.brand_id ORDER BY 1, 2")] == [
        (1, "Orchard Hall"), (1, "Rosewood Gardens"), (2, "Orchard Hall")]
    assert one(con, "SELECT COUNT(DISTINCT light_version) FROM answer_light") == 2


def test_a_failure_halfway_leaves_nothing_of_the_answer_and_the_others_are_read(con, light_fails):
    collection_id, _ = stored(con, "gemini")
    before = counts(con)
    assert reading.read_received(con) == {"not read": 1} and counts(con) == before
    assert state(con, collection_id) == {"gemini": ("received", "RuntimeError: deadlock detected")}
    other, _ = stored(con, "gemini", "chatgpt", "google_ai_mode", day=3)
    assert reading.read_received(con) == {"not read": 2, "read": 2}
    assert state(con, other, "google_ai_mode") == ("read", None) and one(con, "SELECT COUNT(*) FROM answers") == 2
    light_fails.undo()
    assert reading.read_received(con) == {"read": 2} and reading.not_read(con) == 0
    assert state(con, collection_id, "gemini") == ("read", None)


def test_the_tick_ends_as_an_error_until_the_reply_is_read(con, oxy, light_fails, monkeypatch):
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    monkeypatch.setattr(tick, "FAILED", [])
    schedule.save(con, "tester", "7 days", "9000-01-01 00:00")   # none is due
    stored(con, "gemini")
    assert "reading replies: ERROR, 1 wait for the next tick" in tick.tick(con, False)
    assert tick.FAILED == ["reading replies"]
    light_fails.undo()
    tick.FAILED.clear()
    assert "reading replies: ERROR" not in tick.tick(con, False) and tick.FAILED == []


@pytest.mark.parametrize("fixed", [False, True])
def test_the_next_collection_is_the_last_try(con, oxy, light_fails, fixed):
    """What still fails then is unreadable, with its reason, so that the older collection ends; the raw reply stays."""
    collection_id, (reply_id,) = stored(con, "gemini")
    assert reading.read_received(con) == {"not read": 1}
    if fixed:
        light_fails.undo()
    open_one(con, 9)
    assert ended(con, collection_id) and state(con, collection_id, "gemini") == (
        ("read", None) if fixed else ("unreadable", "RuntimeError: deadlock detected"))
    light_fails.undo()
    assert builders.read_again(con, everything=False) == ({} if fixed else {"read": 1})


def test_reading_again_with_an_error_leaves_the_earlier_answer(con, light_fails):
    collection_id, (bad, unreadable) = stored(con, "gemini", "chatgpt")
    light_fails.undo()
    con.execute("UPDATE replies SET raw_json = ? WHERE id = ?", (gzip.compress(b"{}"), unreadable))
    assert reading.read_received(con) == {"read": 1, "unreadable": 1}
    before = [tuple(r) for r in con.execute("SELECT id, status, answer_id, error FROM replies ORDER BY id")]
    rows = counts(con)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(light, "answers", lambda *a: 1 / 0)
        m.setattr(reading, "parser_version", lambda *a: "newer")
        assert builders.read_again(con, everything=False) == {"not read": 1, "unreadable": 1}
    assert [tuple(r) for r in con.execute("SELECT id, status, answer_id, error FROM replies ORDER BY id")] == before
    assert counts(con) == rows


def test_a_lost_transaction_marks_nothing(con, monkeypatch):
    """The database took back everything since the last commit: reading stops there, and the reply is read next time."""
    collection_id, _ = stored(con, "gemini")

    def lost(c, *a):
        c.execute("ROLLBACK")
        raise RuntimeError("connection lost")
    with monkeypatch.context() as m:
        m.setattr(light.mentions, "mentions", lost)
        with pytest.raises(db.TransactionLost, match="RuntimeError: connection lost"):
            reading.read_received(con)
    con.rollback()
    assert state(con, collection_id) == {"gemini": ("received", None)}
    assert reading.read_received(con) == {"read": 1}


# ---- Killed in between ----------------------------------------------------------------------------------------------

def test_a_reply_stored_before_a_crash_is_read_by_the_next_tick(con, oxy, monkeypatch):
    collection_id = open_one(con)

    def killed(*a):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(reading, "read", killed)
        with pytest.raises(KeyboardInterrupt):
            work(con)
    con.rollback()
    assert sorted(s for s, _ in state(con, collection_id).values()) == ["pending"] * 3 + ["received"]
    assert reading.read_received(con) == {"read": 1}
    work(con)
    assert len(oxy.sent) == 4 and {s for s, _ in state(con, collection_id).values()} == {"read"}
    assert ended(con, collection_id)


# ---- By hand --------------------------------------------------------------------------------------------------------

def run_cli(con, monkeypatch, *args):
    con.commit()   # the test's own reads: collect.py works on its connection
    monkeypatch.setattr(sys, "argv", ["collect.py", *args])
    collect.main()


def test_by_hand_the_definitions_load_before_replies_are_read(con, oxy, monkeypatch):
    """An answer is marked for the analyses as it is read, never later."""
    assert not one(con, "SELECT COUNT(*) FROM analyses")
    read = reading.read
    monkeypatch.setattr(reading, "read", lambda c, *a: (seen.append(one(c, "SELECT COUNT(*) FROM analyses")),
                                                        read(c, *a))[1])
    seen = []
    run_cli(con, monkeypatch, "--prompts", "1")
    assert seen and all(seen)


def test_by_hand_on_a_scheduled_day_both_are_made_and_count(con, oxy, monkeypatch, capsys):
    now = datetime.now(timezone.utc)
    (scheduled,) = replies.open_collections(con, ["oxylabs"], "scheduled", now.isoformat(timespec="seconds"), {1})
    con.commit()
    replies.collect(con, ["oxylabs"])
    run_cli(con, monkeypatch, "--prompts", "1", "--dry-run")
    assert one(con, "SELECT COUNT(*) FROM collections") == 1
    run_cli(con, monkeypatch, "--prompts", "1")
    assert [tuple(r) for r in con.execute("SELECT kind, ended_at IS NOT NULL FROM collections ORDER BY id")] == [
        ("scheduled", 1), ("manual", 1)]
    f = basis.Filters("oxylabs", now.date().isoformat(), 1)
    assert len(basis.answers(con, replace(f, branded=None))) == 6 and len(oxy.sent) == 8   # an AI Overview has no answer

    run_cli(con, monkeypatch, "--resume")
    assert one(con, "SELECT COUNT(*) FROM collections") == 2 and len(oxy.sent) == 8


def test_resume_goes_on_with_what_is_under_way(con, oxy, monkeypatch, capsys):
    oxy.refuses = {e: http_error(503) for e in config.ENGINES}
    run_cli(con, monkeypatch, "--prompts", "1")
    assert {s for s, _ in state(con, 1).values()} == {"queued"} and not ended(con, 1)
    oxy.refuses = {}
    run_cli(con, monkeypatch, "--resume")
    assert ended(con, 1) and one(con, "SELECT COUNT(*) FROM collections") == 1
    for bad in (["--prompts", "1"], ["--dry-run"]):
        with pytest.raises(SystemExit):
            run_cli(con, monkeypatch, "--resume", *bad)


def test_by_hand_a_reply_not_read_is_an_error_too(con, oxy, light_fails, monkeypatch, capsys):
    """For collect.py, and for redo.py extraction, which leaves the answer it had."""
    stored(con, "gemini")
    with pytest.raises(SystemExit, match="1 stored replies met an error"):
        run_cli(con, monkeypatch, "--resume")
    light_fails.undo()
    run_cli(con, monkeypatch, "--resume")
    assert ended(con, 1)
    con.execute("UPDATE answers SET parser_version = 'before'")
    con.commit()
    monkeypatch.setattr(sys, "argv", ["redo.py", "extraction"])
    redo.main()
    monkeypatch.setattr(light, "answers", lambda *a, **k: 1 / 0)
    con.execute("UPDATE answers SET parser_version = 'before'")
    con.commit()
    with pytest.raises(SystemExit, match="what met one stays as it was"):
        redo.main()
    assert "not read 1" in capsys.readouterr().out
    assert one(con, "SELECT COUNT(*) FROM answers") == 2
    assert one(con, "SELECT answer_id FROM replies") == one(con, "SELECT MAX(id) FROM answers")


def test_a_new_one_says_how_many_questions_it_ends(con, oxy, monkeypatch, capsys):
    first = open_one(con)
    run_cli(con, monkeypatch, "--prompts", "1", "--dry-run")
    assert "This ends an earlier collection's 4 questions not sent yet (they would be marked failed)." in \
        capsys.readouterr().out
    assert {s for s, _ in state(con, first).values()} == {"queued"} and not oxy.sent
    run_cli(con, monkeypatch, "--prompts", "1")
    assert "This ends an earlier collection's 4 questions not sent yet: marked failed." in capsys.readouterr().out
    assert {s for s, _ in state(con, first).values()} == {"failed"} and ended(con, first)


def test_no_key_opens_none(con, oxy, monkeypatch):
    monkeypatch.setattr(oxylabs, "authorize", lambda: False)
    assert replies.open_collections(con, config.PROVIDERS, "manual", replies.now()) == {}
    assert one(con, "SELECT COUNT(*) FROM collections") == 0


# ---- The provider refuses or is out of reach ------------------------------------------------------------------------

def test_a_poll_outage_keeps_replies_pending_then_fails_the_attempt(con, oxy):
    """A network error or HTTP 5xx while polling leaves the reply pending; past the grace its attempt has failed and it
    is sent again."""
    oxy.answers.update(chatgpt=requests.ConnectionError("reset"), gemini=requests.ReadTimeout("slow"),
                       google_ai_overview=http_error(500))
    collection_id = open_one(con)
    assert work(con) == (1, 3)
    assert [state(con, collection_id, e) for e in ("chatgpt", "gemini", "google_ai_overview")] == [
        ("pending", None)] * 3
    sent_at(con, "chatgpt", config.POLL_ERROR_GRACE_S / 3600 + 1)
    replies.poll_pending(con, ["oxylabs"], 1)
    status, error = state(con, collection_id, "chatgpt")
    assert status == "queued" and error.startswith("unanswered:")
    work(con)
    assert tuple(con.execute("SELECT status, attempts FROM replies WHERE engine = 'chatgpt'").fetchone()) == (
        "pending", 2)


def unsent(con):
    return {tuple(r) for r in con.execute("SELECT status, attempts FROM replies")} == {("queued", 0)}


def test_a_submit_outage_leaves_replies_queued_without_an_attempt(con, oxy):
    oxy.refuses = {e: http_error(503) for e in config.ENGINES}
    collection_id = open_one(con)
    work(con)
    assert unsent(con) and all(e.startswith("submit: HTTPError") for _, e in state(con, collection_id).values())
    oxy.refuses = {}
    replies.submit_queued(con, "oxylabs")
    assert {tuple(r) for r in con.execute("SELECT status, attempts, error FROM replies")} == {("pending", 1, None)}


QUOTA_BODY = (b'{"title":"QUOTA_EXCEEDED","detail":"You have reached your plan\'s quota. Upgrade your plan to '
              b'continue."}')   # Oxylabs' answer, HTTP 429, when the plan's quota is used up


class QuotaSession:
    """Oxylabs' session, answering every request with the used-up quota (or, with plain=True, a rate limit)."""
    def __init__(self, plain=False):
        self.headers, self.calls, self.plain = {"Authorization": "Bearer test"}, 0, plain

    def request(self, method, url, timeout, **kw):
        self.calls += 1
        r = requests.Response()
        r.status_code, r._content = 429, b"{}" if self.plain else QUOTA_BODY
        return r


REAL_SUBMIT = oxylabs.submit


def test_a_used_up_quota_stops_the_provider(con, oxy, monkeypatch):
    """A used-up quota (HTTP 429 QUOTA_EXCEEDED) is met once, not retried: the replies stay queued without using an
    attempt, nothing more is sent, and the Pipeline alert says "quota used up" until a call works."""
    session = QuotaSession()
    monkeypatch.setattr(oxylabs, "submit", REAL_SUBMIT)
    monkeypatch.setattr(oxylabs, "_session", session)
    monkeypatch.setattr(retry.time, "sleep", lambda s: pytest.fail("a used-up quota must not be retried"))
    open_one(con)
    work(con)
    assert session.calls == 1 and unsent(con)
    alert = alerts.rejected_keys(con)["oxylabs"]
    assert alert["reason"] == "quota used up" and "QUOTA_EXCEEDED" in alert["error"]
    monkeypatch.setattr(oxylabs, "submit", oxy.submit)
    work(con)
    assert alerts.rejected_keys(con) == {}


def test_a_plain_rate_limit_is_still_retried(con, oxy, monkeypatch):
    """A 429 without the quota body is a rate limit: retried, then the replies are left queued as unreachable."""
    waits = []
    monkeypatch.setattr(oxylabs, "submit", REAL_SUBMIT)
    monkeypatch.setattr(oxylabs, "_session", QuotaSession(plain=True))
    monkeypatch.setattr(retry.time, "sleep", waits.append)
    open_one(con)
    work(con)
    assert waits[:4] == [5, 10, 20, 40]
    assert unsent(con) and alerts.rejected_keys(con) == {}


def test_a_rejected_key_at_submit_and_at_poll(con, oxy):
    """The replies stay as they are, nothing more is sent, and the alert shows until a call works."""
    oxy.refuses = {e: retry.KeyRejected("HTTP 401: bad key", response=None) for e in config.ENGINES}
    collection_id = open_one(con)
    work(con)
    assert len(oxy.sent) == 1 and unsent(con)
    assert "401" in alerts.rejected_keys(con)["oxylabs"]["error"]
    oxy.refuses = {}
    replies.submit_queued(con, "oxylabs")
    assert alerts.rejected_keys(con) == {}
    oxy.answers = {e: retry.KeyRejected("HTTP 403: no credit", response=None) for e in config.ENGINES}
    assert replies.poll_pending(con, ["oxylabs"], timeout_s=60) == (0, 4)   # returns at once
    assert {s for s, _ in state(con, collection_id).values()} == {"pending"}
    assert "403" in alerts.rejected_keys(con)["oxylabs"]["error"]
