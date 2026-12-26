"""A whole tick on fakes at the transport (requests, the Azure client, time.sleep), so the code runs down to its
last line before the network: no transaction may be open while it waits, and another process can still start.
Run with:  .venv/bin/pytest"""
import functools
import io
import json
import shutil
import threading
import time
from collections import Counter
from urllib.parse import urlsplit

import pytest
import requests
from builders import FakeAzure

import config
import scraper
import tick
from collection import oxylabs as submitter
from connectors import azure_openai, oxylabs, retry, web
from conftest import DATABASES, database, external, needs_postgres, postgres
from llm import definitions
from storage import db
from tasks import analyse
from test_analyse import REPLY, TEXT

GOTO = "https://www.google.com/goto?url="
PAGE = "<html><head><title>Gardens</title></head><body><article>" + f"<p>{TEXT}</p>" * 8 + "</article></body></html>"


def response(request, status, body=b"", **headers):
    r = requests.Response()
    r.status_code, r.request, r.url = status, request, request.url
    r.raw = io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
    r.headers.update({k.replace("_", "-"): v for k, v in headers.items()})
    return r


class Web:
    """Everything requests sends: Oxylabs (a job is running at its first poll), Google's redirects, the pages."""
    def __init__(self):
        self.polls, self.jobs, self.seen = Counter(), 0, Counter()

    def send(self, request, **kw):
        u, host = urlsplit(request.url), request.headers.get("Host")
        what = ("submit" if request.method == "POST" else "poll") if u.netloc == "webapi.oxylabs.io" else \
            "robots" if u.path == "/robots.txt" else "redirect" if host == "www.google.com" else "page"
        external(what)
        self.seen[what] += 1
        if what == "submit":
            self.jobs += 1
            return response(request, 200, {"metadata": {"request_id": f"job-{self.jobs}"}})
        if what == "poll":
            job = u.path.rsplit("-", 1)[1]
            self.polls[job] += 1
            if self.polls[job] == 1:
                return response(request, 200, {"state": "pending"})
            return response(request, 200, {"state": "done", "results": [{"json": {
                "response_text": TEXT, "links": [],
                "citations": [{"text": TEXT, "urls": [GOTO + job, f"https://garden{job}.example/"]}]}}]})
        if what == "robots":
            return response(request, 404)
        if what == "redirect":
            return response(request, 302, Location=f"https://target.example/{u.query}")
        return response(request, 200, PAGE.encode(), Content_Type="text/html")


@pytest.fixture
def world(monkeypatch):
    net = Web()
    monkeypatch.setattr(requests.Session, "send", lambda self, request, **kw: net.send(request, **kw))
    monkeypatch.setattr(time, "sleep", lambda s: external("sleep"))
    monkeypatch.setattr(tick, "drain_llm", functools.partial(tick.drain_llm, sleep=time.sleep))
    monkeypatch.setattr(web, "unsafe", lambda url, resolve=None: (None, None, ["192.0.2.1"]))
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", False)
    monkeypatch.setenv(oxylabs.KEY, "k")
    return net


@pytest.mark.parametrize("mode", ["batch", "sync"])
@pytest.mark.parametrize("kind", DATABASES)
def test_a_tick_waits_on_nothing_with_a_transaction_open(kind, mode, world, tmp_path, monkeypatch):
    azure = FakeAzure(lambda body: REPLY)
    monkeypatch.setattr(azure_openai, "client", lambda: azure)
    for name in analyse.ITEM_TASKS.values():
        monkeypatch.setitem(tick.jobqueue.TASKS[name], "setup", lambda: azure)
    if mode == "sync":
        root = tmp_path / "analyses"
        shutil.copytree(definitions.ROOT, root)
        f = root / "orchard_hall" / "analysis.yaml"
        f.write_text(f.read_text().replace("  batch: [gpt-4.1-mini-global-batch]\n", ""))
        monkeypatch.setattr(analyse, "sync_definitions", functools.partial(analyse.sync_definitions, root=root))
    with database(kind, tmp_path / "t.db") as con:
        db.seed(con)
        con.execute("UPDATE prompts SET active = 0 WHERE number > 4")
        con.commit()
        tick.tick(con, False)
        assert not tick.FAILED
        assert con.execute("SELECT COUNT(*) FROM analysis_results").fetchone()[0]
    assert all(world.seen[k] for k in ("submit", "poll", "redirect", "robots", "page")), world.seen
    # conftest's no_transaction_while_waiting fails the test if any of these waits found a transaction open


@needs_postgres
def test_a_process_applies_the_schema_while_a_provider_blocks(world, monkeypatch):
    """A tick stuck in a submit doesn't stop another process that starts and has to apply the schema."""
    blocked, go = threading.Event(), threading.Event()
    send = world.send

    def stuck(request, **kw):
        blocked.set()
        assert go.wait(30)
        return send(request, **kw)
    monkeypatch.setattr(world, "send", stuck)
    with postgres() as url:
        con = db.connect()
        db.seed(con)
        tick.replies.open_collections(con, ["oxylabs"], "manual", tick.replies.now(), {1})
        con.commit()
        t = threading.Thread(target=tick.replies.submit_queued, args=(con, "oxylabs"))
        t.start()
        try:
            assert blocked.wait(30)
            other = db.connect()
            other.execute("DELETE FROM schema_version")   # as before a release that changes the schema
            other.commit()
            db._schema_done.discard(url)
            monkeypatch.setattr(db, "LOCK_TRIES", 1)
            db.connect().close()   # raises SchemaBusy if the tick holds a lock
            assert db.schema_version(other) == db.SCHEMA_VERSION
            other.close()
        finally:
            go.set()
            t.join(60)
        con.close()


@pytest.mark.parametrize("kind", DATABASES)
def test_scraper_url_waits_on_nothing_with_a_transaction_open(kind, world, tmp_path, capsys):
    """scraper.py --url: one page fetched and printed, nothing stored."""
    with database(kind, tmp_path / "t.db") as con:
        db.seed(con)
        scraper.fetch_one_url(con, "https://garden1.example/", direct_only=True)
        assert not con.execute("SELECT COUNT(*) FROM pages").fetchone()[0]
    assert "status=ok route=direct" in capsys.readouterr().out and world.seen["page"] == 1


# ---- A provider that refuses every submit ------------------------------------------------------------------------

def refusal(status):
    return requests.HTTPError(str(status), response=response(requests.Request("POST", "https://x.example").prepare(),
                                                             status))


def test_a_provider_refusing_every_submit_is_given_up(monkeypatch):
    """200 answers against a provider that answers 429: a few rows' retries, not all of them."""
    sent = []

    def submit(*args):
        sent.append(args)
        raise refusal(429)
    monkeypatch.setattr(oxylabs, "submit", submit)
    results = submitter.submit([{"id": i, "engine": "gemini", "text": "q", "location": "US"} for i in range(200)])
    assert submitter.GIVE_UP_AFTER <= len(sent) <= submitter.GIVE_UP_AFTER + 7   # those in flight finish
    assert [r[0] for r in results] == list(range(200)) and all(retry.transient(r[2]) for r in results)


def test_rows_refused_among_accepted_ones_stop_nothing(monkeypatch):
    def submit(engine, text, location):
        if engine == "chatgpt":
            raise refusal(503)
        return "id"
    monkeypatch.setattr(oxylabs, "submit", submit)
    results = submitter.submit([{"id": i, "engine": "chatgpt" if i % 4 == 0 else "gemini", "text": "q",
                                 "location": "US"} for i in range(200)])
    assert sum(1 for r in results if r[1]) == 150
    assert all((r[1] is None) == (r[0] % 4 == 0) for r in results)


def test_a_refused_request_is_no_reason_to_give_up(monkeypatch):
    """HTTP 400 is about the row, not the provider: every row is tried."""
    sent = []

    def submit(*args):
        sent.append(args)
        raise refusal(400)
    monkeypatch.setattr(oxylabs, "submit", submit)
    submitter.submit([{"id": i, "engine": "gemini", "text": "q", "location": "US"} for i in range(30)])
    assert len(sent) == 30
