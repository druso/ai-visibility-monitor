"""What the pipeline spends: recorded per answer, page fetch and LLM job, filled in once for older rows, shown on the
Pipeline page, and limited for Azure only (storage/spend.py, tasks/llm.py monthly_limit())."""
import argparse
import sys
from datetime import datetime, timedelta, timezone

import pytest

import config
import connectors
import jobqueue
import tick
from collection import runs
from conftest import DATABASES, database
from connectors import oxylabs
from dashboard.queries import ops
from storage import db, spend
from tasks import llm

BATCH = "gpt-4.1-mini-global-batch"
NOW = datetime.now(timezone.utc).isoformat(timespec="seconds")
LONG_AGO = (datetime.now(timezone.utc) - timedelta(days=62)).isoformat(timespec="seconds")
UNLOADED = {"results": [{"json": {}, "markdown": "**AI Overview**\n\n### AI Mode reply for q\n\nLoading...\n\n"
                                                 "Show more\n\n## Web results\n"}]}


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")   # where tick.main() connects
    with database(request.param, tmp_path / "geo.db") as c:
        db.seed(c)
        yield c


def add_run(con, date, provider="oxylabs"):
    return con.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES (?, ?, ?, 'done') RETURNING id",
                       (date, provider, date)).fetchone()[0]


def add_answer(con, run, engine, status="done", raw=b"x", cost=None, unit=None, at=NOW):
    prompt = con.execute("SELECT MIN(id) FROM prompts").fetchone()[0]
    return con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, status, raw_json, cost, cost_unit, "
                       "completed_at) VALUES (?, ?, ?, 'US', ?, ?, ?, ?, ?) RETURNING id",
                       (run, prompt, engine, status, raw, cost, unit, at)).fetchone()[0]


def add_job(con, key, task="analyse_answer", tokens=(0, 0), cost=0, model=BATCH, at=NOW, status="done"):
    return con.execute("INSERT INTO jobs (task, item_key, version, status, model, input_tokens, output_tokens, cost, "
                       "updated_at) VALUES (?, ?, 'v', ?, ?, ?, ?, ?, ?) RETURNING id",
                       (task, key, status, model, *tokens, cost, at)).fetchone()[0]


def cost_of(con, table, i):
    return con.execute(f"SELECT cost FROM {table} WHERE id = ?", (i,)).fetchone()[0]


def test_every_engine_has_a_price():
    for provider in config.PROVIDERS:
        assert set(connectors.PROVIDERS[provider].ENGINES) <= set(config.PROVIDER_PRICES[provider])


def test_an_answer_costs_what_each_delivered_attempt_cost(con, monkeypatch):
    """A reply costs its price even when it must be collected again; a faulted job costs nothing."""
    replies = {"google_ai_overview": UNLOADED}

    def fetch(request_id):
        if request_id == "google_ai_mode":
            raise RuntimeError("job faulted")
        return replies.get(request_id, {"results": [{"json": {}}]})
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "submit", lambda engine, prompt, location: engine)
    monkeypatch.setattr(oxylabs, "fetch", fetch)
    monkeypatch.setattr(runs, "POLL_EVERY_S", 0)
    args = argparse.Namespace(provider="oxylabs", prompts="1", dry_run=False, force=False, retry_failed=False)
    runs.poll_pending(con, runs.start(con, args), timeout_s=5)
    costs = lambda: {r[0]: (r[1], r[2]) for r in con.execute("SELECT engine, cost, cost_unit FROM responses")}   # noqa: E731
    price = config.PROVIDER_PRICES["oxylabs"]
    assert costs() == {"chatgpt": (price["chatgpt"], "USD"), "gemini": (price["gemini"], "USD"),
                       "google_ai_overview": (price["google_ai_overview"], "USD"), "google_ai_mode": (0, "USD")}
    replies.clear()
    args.retry_failed = True
    runs.poll_pending(con, runs.start(con, args), timeout_s=5)
    assert costs()["google_ai_overview"][0] == pytest.approx(2 * price["google_ai_overview"])


def test_no_amount_spent_stops_a_collection(con, monkeypatch):
    add_answer(con, add_run(con, "2026-11-02"), "gemini", cost=1_000_000, unit="USD")
    monkeypatch.setattr(oxylabs, "authorize", lambda: True)
    monkeypatch.setattr(oxylabs, "submit", lambda engine, prompt, location: engine)
    args = argparse.Namespace(provider="oxylabs", prompts="1", dry_run=False, force=False, retry_failed=False)
    assert runs.start(con, args)
    assert not any("budget" in c["check"].lower() for c in ops.checks(con))


def test_older_rows_get_their_cost_once(con, monkeypatch):
    oxy, bright = add_run(con, "2026-11-02"), add_run(con, "2026-11-02", "brightdata")
    done = add_answer(con, oxy, "chatgpt")
    unparsed = add_answer(con, oxy, "gemini", "failed")                       # delivered, so paid
    faulted = add_answer(con, oxy, "google_ai_mode", "failed", raw=None)
    pending = add_answer(con, oxy, "google_ai_overview", "pending", raw=None)
    record = add_answer(con, bright, "chatgpt")
    tokens = add_job(con, "a", tokens=(1_000_000, 500_000), cost=1_500_000)   # as stored when cost was in tokens
    unpriced = add_job(con, "b", tokens=(1000, 10), cost=1010, model="new-model")
    page = add_job(con, "c", task="fetch_page", cost=0.002, model=None)
    con.commit()
    assert spend.due(con) and spend.fill(con) == 6 and not spend.due(con)
    price = config.PROVIDER_PRICES["oxylabs"]
    assert [cost_of(con, "responses", i) for i in (done, unparsed, faulted, pending, record)] == [
        price["chatgpt"], price["gemini"], 0, None, 1]
    assert con.execute("SELECT cost_unit FROM responses WHERE id = ?", (record,)).fetchone()[0] == "credits"
    assert [cost_of(con, "jobs", i) for i in (tokens, unpriced, page)] == [pytest.approx(0.6), 0, 0.002]
    monkeypatch.setitem(config.PROVIDER_PRICES, "oxylabs", {**price, "chatgpt": 9})
    monkeypatch.setitem(config.LLM_PRICES, BATCH, {"input": 9, "output": 9})
    assert not spend.due(con) and spend.fill(con) == 0                       # a new price doesn't rewrite the past
    monkeypatch.setitem(config.LLM_PRICES, "new-model", {"input": 1, "output": 1})
    assert spend.due(con) and spend.fill(con) == 1                           # but a price that was missing is applied
    assert cost_of(con, "jobs", unpriced) == pytest.approx(0.00101)


def test_a_paused_tick_fills_the_costs(con, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    answer = add_answer(con, add_run(con, "2026-11-02"), "chatgpt", raw=None)
    con.commit()
    monkeypatch.setattr(tick.derived, "due", lambda c: False)
    tick.main()
    assert cost_of(con, "responses", answer) == config.PROVIDER_PRICES["oxylabs"]["chatgpt"]


def test_the_monthly_limit_holds_both_llm_tasks_and_nothing_else(con, monkeypatch, capsys):
    add_job(con, "old", tokens=(1, 1), cost=50, at=LONG_AGO)
    add_job(con, "page", task="fetch_page", cost=50, model=None)
    add_job(con, "a", tokens=(1, 1), cost=4)
    add_job(con, "b", task="analyse_page", tokens=(1, 1), cost=5)
    queued = add_job(con, "q", status="queued")
    con.commit()
    assert llm.monthly_limit(con) is None                                    # no limit set
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 10)
    assert llm.monthly_limit(con) is None                                    # this month's LLM jobs only: $9
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 9)
    assert "$9.00 of $9.00" in llm.monthly_limit(con)
    assert ops.azure_month(con) == {"spent": 9, "limit": 9, "reached": True}
    assert {n for n, t in jobqueue.TASKS.items() if t["hold"]} == {"analyse_answer", "analyse_page"}
    for name in ("analyse_answer", "analyse_page"):
        assert jobqueue._room(con, name, None, None, []) == 0
    assert "LLM work waits for next month" in capsys.readouterr().out
    assert jobqueue._room(con, "fetch_page", None, None, [])
    job = con.execute("SELECT status, attempts FROM jobs WHERE id = ?", (queued,)).fetchone()
    assert tuple(job) == ("queued", 0)


def test_a_model_without_a_price_is_reported(con):
    check = lambda: {c["check"]: c for c in ops.checks(con)}["Every LLM model in use has a price"]   # noqa: E731
    con.execute("UPDATE analyses SET is_current = 0")
    con.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) VALUES ('garden_tone', 'v1', 1, "
                "'{\"applies_to\": [\"answer\"], \"models\": {\"sync\": [\"new-model\"]}}', 'p', '{}')")
    assert check()["ok"]                                                     # not switched on: it spends nothing
    prompt = con.execute("SELECT MIN(id) FROM prompts").fetchone()[0]
    con.execute("INSERT INTO prompt_analyses (prompt_id, analysis, since) VALUES (?, 'garden_tone', '2026-12-01')",
                (prompt,))
    assert not check()["ok"] and "new-model" in check()["detail"] and not check()["required"]
    con.execute("DELETE FROM prompt_analyses")
    add_job(con, "x", tokens=(10, 10), model="gone-model")
    assert ops.unpriced_models(con) == ["gone-model"]


def test_costs_per_month_and_per_collection(con):
    assert all(t.empty for t in ops.costs(con))
    first, second = add_run(con, "2026-10-28"), add_run(con, "2026-11-04")
    bright = add_run(con, "2026-11-04", "brightdata")
    add_answer(con, first, "chatgpt", cost=1, unit="USD", at="2026-11-05T01:00:00+00:00")     # late: its own collection
    add_answer(con, second, "chatgpt", cost=2, unit="USD", at="2026-11-04T10:00:00+00:00")
    add_answer(con, bright, "chatgpt", cost=3, unit="credits", at="2026-11-04T10:00:00+00:00")
    add_job(con, "p", task="fetch_page", cost=0.5, model=None, at="2026-10-30T10:00:00+00:00")
    add_job(con, "l", tokens=(1, 1), cost=0.25, at="2026-11-10T10:00:00+00:00")
    add_job(con, "e", tokens=(1, 1), cost=0.125, at="2026-10-01T10:00:00+00:00")
    per_month, per_collection = ops.costs(con)
    assert per_month.to_dict("index") == {
        "2026-11": {"azure USD": 0.25, "brightdata credits": 3, "oxylabs USD": 3},
        "2026-10": {"azure USD": 0.125, "brightdata credits": 0, "oxylabs USD": 0.5}}
    assert per_collection.to_dict("index") == {
        "2026-11-04": {"azure USD": 0.25, "brightdata credits": 3, "oxylabs USD": 2},
        "2026-10-28": {"azure USD": 0, "brightdata credits": 0, "oxylabs USD": 1.5},
        "before the first": {"azure USD": 0.125, "brightdata credits": 0, "oxylabs USD": 0}}


@pytest.mark.parametrize("limit, shown", [(None, "no limit set"), (10, "of 10.00"), (0.1, "of 0.10")])
def test_the_pipeline_page_shows_azure_against_its_limit(tmp_path, monkeypatch, limit, shown):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", limit)
    c = db.connect()
    db.seed(c)
    add_run(c, "2026-11-04")
    add_job(c, "l", tokens=(1, 1), cost=0.25)
    c.commit()
    c.close()
    at = AppTest.from_string("from dashboard.views import pipeline\npipeline.render()\n").run(timeout=60)
    assert not at.exception
    metric = next(m for m in at.metric if m.label == "Azure this month")
    assert metric.value.startswith("0.25 USD") and shown in metric.value
    assert any("monthly limit is reached" in w.value for w in at.warning) == (limit == 0.1)
