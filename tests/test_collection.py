"""Collections and their replies, from opening to their end (docs/database.md, "Reply"): sent, polled, stored, read and
ended through each provider's adapter, with the connectors faked: no API calls. Run with:  .venv/bin/pytest"""
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import builders
import pytest
import requests

import collect
import config
from collection import reading, replies
from connectors import brightdata, oxylabs, retry
from conftest import DATABASES, database
from dashboard.queries import metrics, ops
from extraction import store
from storage import alerts, config_tables, db, retries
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
    real = store.read

    def broken(provider, engine, raw):
        if engine == "chatgpt":
            raise KeyError("a parser bug")
        return real(provider, engine, raw)
    monkeypatch.setattr(store, "read", broken)
    collection_id = open_one(con)
    assert work(con) == (4, 0) and ended(con, collection_id)
    status, error = state(con, collection_id, "chatgpt")
    assert status == "unreadable" and error.startswith("parse: KeyError")
    assert state(con, collection_id, "gemini") == ("read", None)   # the others of the round are stored
    assert one(con, "SELECT raw_json FROM replies WHERE engine = 'chatgpt'") is not None
    work(con)
    assert oxy.sent.count("chatgpt") == 1                          # never bought again
    monkeypatch.setattr(store, "read", real)
    assert reading.read_again(con) == {"read": 1}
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
    (failed,) = retries.failed_replies(con)
    assert (failed["engine"], failed["attempts"], failed["reason"]) == ("gemini", config.MAX_ATTEMPTS,
                                                                        "RuntimeError: job faulted")
    f = metrics.Filters("oxylabs", "2026-11-02", 1)
    read = lambda: len(metrics.answers(con, f, branded=None))   # noqa: E731
    before = read()

    oxy.answers["gemini"] = gemini(BASE)
    assert retries.retry_replies(con, "Sam", [failed["id"]]) == 1
    assert state(con, collection_id, "gemini") == ("queued", "RuntimeError: job faulted")   # the reason stays
    assert ended(con, collection_id) and read() == before
    assert one(con, "SELECT editor FROM config_changes WHERE table_name = 'replies'") == "Sam"
    work(con)
    assert state(con, collection_id, "gemini") == ("read", None) and read() == before + 1
    assert one(con, "SELECT ended_at FROM collections") == ended_at
    assert retries.retry_replies(con, "Sam", [failed["id"]]) == 0   # nothing failed any more


def test_a_failed_reply_of_an_older_collection_is_refused(con, oxy):
    first = open_one(con)
    open_one(con, 9)
    ids = [r[0] for r in con.execute("SELECT id FROM replies WHERE collection_id = ?", (first,))]
    assert retries.failed_replies(con) == []
    with pytest.raises(config_tables.ConfigError, match="oxylabs collection of 2026-11-02.*a later one has started"):
        retries.retry_replies(con, "Sam", ids)
    assert {s for s, _ in state(con, first).values()} == {"failed"}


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
    f = metrics.Filters("oxylabs", now.date().isoformat(), 1)
    assert len(metrics.answers(con, f, branded=None)) == 6 and len(oxy.sent) == 8   # an AI Overview has no answer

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
