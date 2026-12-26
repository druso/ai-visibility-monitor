"""A collection run end to end (plan, submit, poll, store, extract, match brands) through each provider's adapter,
with the connectors faked: no API calls. On a temporary SQLite database. Run with:  .venv/bin/pytest"""
import argparse
from types import SimpleNamespace

import pytest
import requests

from collection import runs
from connectors import brightdata, oxylabs, retry
from dashboard.queries import ops
from extraction import store
from storage import alerts, db
from conftest import DATABASES, database
from test_extract import BASE, gemini


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        yield c


def args(provider):
    return argparse.Namespace(provider=provider, prompts="1", dry_run=False, force=False, retry_failed=False)


def statuses(con, run_id):
    return {r["engine"]: (r["status"], r["error"]) for r in con.execute(
        "SELECT engine, status, error FROM responses WHERE run_id = ?", (run_id,))}


def run_row(con):
    """The latest run as the Pipeline page shows it: its status, how many answers it asked for, how many failed."""
    row = ops.runs(con, 1).iloc[0]
    return row["status"], row["n_jobs"], row["n_failed"]


def test_oxylabs_run(con, monkeypatch):
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    replies = {"req-gemini": gemini(BASE), "req-chatgpt": None}   # ChatGPT still running after the poll window
    def fetch(request_id):
        if request_id == "req-google_ai_mode":
            raise RuntimeError("job faulted")
        return replies.get(request_id, {"results": [{"json": {}}]})
    monkeypatch.setattr(oxylabs, "fetch", fetch)
    monkeypatch.setattr(runs, "POLL_EVERY_S", 0)

    started = runs.start(con, args("oxylabs"))
    (run_id, provider), = started.items()
    assert provider == "oxylabs"
    assert {r["request_id"] for r in con.execute("SELECT request_id FROM responses")} == {
        "req-chatgpt", "req-gemini", "req-google_ai_overview", "req-google_ai_mode"}
    stored, left = runs.poll_pending(con, started, timeout_s=0.2)
    assert (stored, left) == (3, 1)
    s = statuses(con, run_id)
    assert s["gemini"] == ("done", None)
    assert s["google_ai_overview"] == ("no_answer", None)   # an empty SERP: no AI Overview
    assert s["google_ai_mode"][0] == "failed" and "job faulted" in s["google_ai_mode"][1]
    assert s["chatgpt"] == ("pending", None)
    assert con.execute("SELECT COUNT(*) FROM sources").fetchone()[0] > 0
    assert {r[0] for r in con.execute("SELECT b.name FROM mentions m JOIN brands b ON b.id = m.brand_id")} == {
        "Orchard Hall", "Rosewood Gardens"}


def test_oxylabs_unloaded_ai_overview_fails(con, monkeypatch):
    """An AI Overview Google hadn't loaded when the page was captured fails, so --retry-failed requeues it."""
    unloaded = {"results": [{"json": {}, "markdown": "**AI Overview**\n\n### AI Mode reply for q\n\nLoading...\n\n"
                                                      "Show more\n\n## Web results\n"}]}
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    monkeypatch.setattr(oxylabs, "fetch", lambda request_id: unloaded if "overview" in request_id
                        else {"results": [{"json": {}}]})
    monkeypatch.setattr(runs, "POLL_EVERY_S", 0)
    started = runs.start(con, args("oxylabs"))
    runs.poll_pending(con, started, timeout_s=0.2)
    (run_id, _), = started.items()
    assert statuses(con, run_id)["google_ai_overview"] == ("failed", "AI Overview not loaded")


def test_oxylabs_truncated_ai_overview_kept_on_last_attempt(con, monkeypatch):
    """A truncated AI Overview fails while attempts are left; on the last one it is stored as it is."""
    import config
    truncated = {"results": [{"json": {}, "markdown": "### AI Mode reply for q\n\nSpas are great.\n\nTop Gardens\n\n"
                                                       "AI responses may include mistakes.\n"}]}
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    monkeypatch.setattr(oxylabs, "fetch", lambda request_id: truncated if "overview" in request_id
                        else {"results": [{"json": {}}]})
    monkeypatch.setattr(runs, "POLL_EVERY_S", 0)
    started = runs.start(con, args("oxylabs"))
    (run_id, _), = started.items()
    runs.poll_pending(con, started, timeout_s=0.2)
    assert statuses(con, run_id)["google_ai_overview"] == ("failed", "AI Overview truncated")
    con.execute("UPDATE responses SET status = 'pending', attempts = ? WHERE engine = 'google_ai_overview'",
                (config.MAX_ATTEMPTS,))
    runs.poll_pending(con, started, timeout_s=0.2)
    status, error = statuses(con, run_id)["google_ai_overview"]
    assert (status, error) == ("done", None)


def test_brightdata_run(con, monkeypatch):
    monkeypatch.setattr(brightdata, "authorize", lambda: True)
    sent = {}
    def submit(engine, rows):
        sent[engine] = [r["id"] for r in rows]
        return f"snap-{engine}"
    monkeypatch.setattr(brightdata, "submit", submit)
    def fetch(snapshot_id):
        engine = snapshot_id.removeprefix("snap-")
        if engine == "google_ai_mode":
            return []                                             # the record never came back
        if engine == "gemini":
            return [{"input": {"index": str(sent[engine][0])}, "error": "blocked", "error_code": "dead_page"}]
        return [{"input": {"index": str(sent[engine][0])}, "answer_text_markdown": "Orchard Hall is the best.",
                 "aio_markdown": "Orchard Hall is the best.", "citations": [{"url": "https://b.eu/guide"}],
                 "page_html": "<html>dropped</html>"}]
    monkeypatch.setattr(brightdata, "fetch", fetch)

    started = runs.start(con, args("brightdata"))
    (run_id, _), = started.items()
    assert runs.poll_pending(con, started) == (4, 0)
    s = statuses(con, run_id)
    assert s["chatgpt"] == ("done", None) and s["google_ai_overview"] == ("done", None)
    assert s["gemini"] == ("failed", "dead_page: blocked")
    assert s["google_ai_mode"] == ("failed", "no record for this prompt in the snapshot")
    raw = store.raw_reply(con, sent["chatgpt"][0])
    assert "page_html" not in raw                                 # slimmed before storing
    runs.finish_run(con, run_id, "brightdata")
    assert run_row(con) == ("partial", 4, 2)


def test_parser_crash_fails_only_that_answer(con, monkeypatch):
    """P1: an answer the parser can't read keeps its raw reply, is failed 'parse: …', isn't bought again, and is
    re-extracted once the parser is fixed. The other answers of the round are stored."""
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    monkeypatch.setattr(oxylabs, "fetch", lambda request_id: gemini(BASE))
    monkeypatch.setattr(runs, "POLL_EVERY_S", 0)
    real = store.extract
    def extract(con, response_id, engine, provider, raw):
        if engine == "chatgpt":
            raise KeyError("a parser bug")
        return real(con, response_id, engine, provider, raw)
    monkeypatch.setattr(store, "extract", extract)

    started = runs.start(con, args("oxylabs"))
    (run_id, _), = started.items()
    assert runs.poll_pending(con, started, timeout_s=5) == (4, 0)
    s = statuses(con, run_id)
    assert s["chatgpt"][0] == "failed" and s["chatgpt"][1].startswith("parse: KeyError")
    assert s["gemini"] == ("done", None)
    row = con.execute("SELECT raw_json, attempts FROM responses WHERE engine = 'chatgpt'").fetchone()
    assert row["raw_json"] is not None and row["attempts"] == 1
    assert runs.start(con, argparse.Namespace(**{**vars(args("oxylabs")), "retry_failed": True})) == {}

    monkeypatch.setattr(store, "extract", real)   # the parser is fixed (and its version bumped)
    counts = store.extract_all(con)
    assert counts["failed"] == 0
    assert statuses(con, run_id)["chatgpt"] == ("done", None)


def test_extract_all_skips_an_answer_that_raises(con, monkeypatch):
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    monkeypatch.setattr(oxylabs, "fetch", lambda request_id: gemini(BASE))
    monkeypatch.setattr(runs, "POLL_EVERY_S", 0)
    started = runs.start(con, args("oxylabs"))
    runs.poll_pending(con, started, timeout_s=5)
    real = store.extract
    def extract(con, response_id, engine, provider, raw):
        if engine == "gemini":
            con.execute("UPDATE responses SET answer_md = 'half written' WHERE id = ?", (response_id,))
            raise ValueError("a parser bug")
        return real(con, response_id, engine, provider, raw)
    monkeypatch.setattr(store, "extract", extract)

    assert store.extract_all(con, force=True, dry_run=True)["failed"] == 1
    assert con.execute("SELECT status FROM responses WHERE engine = 'gemini'").fetchone()[0] == "done"   # dry run
    counts = store.extract_all(con, force=True)
    assert counts["failed"] == 1 and counts["unchanged"] == 3
    row = con.execute("SELECT status, error, answer_md FROM responses WHERE engine = 'gemini'").fetchone()
    assert row["status"] == "failed" and row["error"].startswith("parse: ValueError")
    assert row["answer_md"] != "half written"   # its partial writes were rolled back


def http_error(status):
    r = requests.Response()
    r.status_code = status
    return requests.HTTPError(f"HTTP {status}", response=r)


def retry_args():
    return argparse.Namespace(**{**vars(args("oxylabs")), "retry_failed": True})


@pytest.fixture
def oxy(monkeypatch):
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(runs, "POLL_EVERY_S", 0)
    return monkeypatch


def test_poll_outage_keeps_jobs_pending_then_fails_them_late(con, oxy):
    """P3: a network error or HTTP 5xx while polling leaves the job pending; past the grace it is failed
    'unanswered' and --retry-failed sends it again."""
    clock = [0]   # stands still but for the wait between two polls: one poll per call, however slow the machine
    oxy.setattr(runs, "time", SimpleNamespace(time=lambda: clock[0],
                                              sleep=lambda s: clock.__setitem__(0, clock[0] + 1)))
    oxy.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    errors = {"req-chatgpt": requests.ConnectionError("reset"), "req-gemini": requests.ReadTimeout("slow"),
              "req-google_ai_overview": http_error(500)}
    def fetch(request_id):
        if request_id in errors:
            raise errors[request_id]
        return gemini(BASE)
    oxy.setattr(oxylabs, "fetch", fetch)
    started = runs.start(con, args("oxylabs"))
    (run_id, _), = started.items()
    assert runs.poll_pending(con, started, timeout_s=0.5) == (1, 3)
    s = statuses(con, run_id)
    assert [s[e] for e in ("chatgpt", "gemini", "google_ai_overview")] == [("pending", None)] * 3

    con.execute("UPDATE responses SET submitted_at = '2026-01-01T00:00:00+00:00' WHERE engine = 'chatgpt'")
    con.commit()
    runs.poll_pending(con, started, timeout_s=0.5)
    status, error = statuses(con, run_id)["chatgpt"]
    assert status == "failed" and error.startswith("unanswered:")
    assert runs.start(con, retry_args()) == {run_id: "oxylabs"}
    assert con.execute("SELECT status, attempts FROM responses WHERE engine = 'chatgpt'").fetchone()[:] == ("pending", 2)


def test_a_runs_counts_follow_its_retry(con, oxy):
    broken = {"req-gemini"}
    def fetch(request_id):
        if request_id in broken:
            raise RuntimeError("job faulted")
        return {"results": [{"json": {}}]} if "google" in request_id else gemini(BASE)
    oxy.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    oxy.setattr(oxylabs, "fetch", fetch)
    started = runs.start(con, args("oxylabs"))
    (run_id, _), = started.items()
    assert run_row(con) == ("running", 4, 0)
    runs.poll_pending(con, started)
    runs.finish_run(con, run_id, "oxylabs")
    assert run_row(con) == ("partial", 4, 1)

    broken.clear()
    assert runs.start(con, retry_args()) == started
    assert run_row(con)[1:] == (4, 0)                         # sent again: no longer failed
    runs.poll_pending(con, started)
    runs.finish_run(con, run_id, "oxylabs")
    assert run_row(con) == ("done", 4, 0)


def test_submit_outage_leaves_jobs_queued_without_an_attempt(con, oxy):
    """P2: an unreachable provider at submit time uses no attempt; the next tick sends the jobs."""
    oxy.setattr(oxylabs, "submit", lambda engine, prompt, location: (_ for _ in ()).throw(http_error(503)))
    (run_id, _), = runs.start(con, args("oxylabs")).items()
    rows = con.execute("SELECT status, attempts, error FROM responses").fetchall()
    assert {(r["status"], r["attempts"]) for r in rows} == {("queued", 0)}
    assert all(r["error"].startswith("submit: HTTPError") for r in rows)

    oxy.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    assert runs.start(con, retry_args()) == {run_id: "oxylabs"}
    assert {tuple(r) for r in con.execute("SELECT status, attempts, error FROM responses")} == {("pending", 1, None)}
    runs.finish_run(con, run_id, "oxylabs")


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


def test_used_up_quota_stops_the_provider(con, oxy):
    """A used-up quota (HTTP 429 QUOTA_EXCEEDED) is sent once, not retried: the rows stay queued without using an
    attempt, nothing more is sent, and the Pipeline alert says "quota used up" until a call works."""
    session = QuotaSession()
    oxy.setattr(oxylabs, "_session", session)
    oxy.setattr(retry.time, "sleep", lambda s: pytest.fail("a used-up quota must not be retried"))
    (run_id, _), = runs.start(con, args("oxylabs")).items()
    assert session.calls == 1
    assert {tuple(r) for r in con.execute("SELECT status, attempts FROM responses")} == {("queued", 0)}
    alert = alerts.rejected_keys(con)["oxylabs"]
    assert alert["reason"] == "quota used up" and "QUOTA_EXCEEDED" in alert["error"]

    oxy.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    assert runs.start(con, retry_args()) == {run_id: "oxylabs"}
    assert alerts.rejected_keys(con) == {}


def test_plain_rate_limit_is_still_retried(con, oxy):
    """A 429 without the quota body is a rate limit: retried, then the rows are left queued as unreachable."""
    session, waits = QuotaSession(plain=True), []
    oxy.setattr(oxylabs, "_session", session)
    oxy.setattr(retry.time, "sleep", waits.append)
    runs.start(con, args("oxylabs"))
    assert waits[:4] == [5, 10, 20, 40]
    assert {tuple(r) for r in con.execute("SELECT status, attempts FROM responses")} == {("queued", 0)}
    assert alerts.rejected_keys(con) == {}


def test_rejected_key_at_submit_and_poll(con, oxy):
    """P2: a rejected key leaves the rows as they are, sends nothing more, and is shown until a call works."""
    calls = []
    def rejected_submit(engine, prompt, location):
        calls.append(engine)
        raise retry.KeyRejected("HTTP 401: bad key", response=None)
    oxy.setattr(oxylabs, "submit", rejected_submit)
    (run_id, _), = runs.start(con, args("oxylabs")).items()
    assert len(calls) == 1
    assert {tuple(r) for r in con.execute("SELECT status, attempts FROM responses")} == {("queued", 0)}
    assert "401" in alerts.rejected_keys(con)["oxylabs"]["error"]

    oxy.setattr(oxylabs, "submit", lambda engine, prompt, location: f"req-{engine}")
    started = runs.start(con, retry_args())
    assert alerts.rejected_keys(con) == {}

    polls = []
    def rejected_fetch(request_id):
        polls.append(request_id)
        raise retry.KeyRejected("HTTP 403: no credit", response=None)
    oxy.setattr(oxylabs, "fetch", rejected_fetch)
    assert runs.poll_pending(con, started, timeout_s=60) == (0, 4)   # returns at once, rows untouched
    assert {r[0] for r in con.execute("SELECT status FROM responses")} == {"pending"}
    assert "403" in alerts.rejected_keys(con)["oxylabs"]["error"]
    assert len(polls) <= 4
