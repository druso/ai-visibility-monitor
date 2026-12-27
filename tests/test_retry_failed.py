"""Failed work tried again: what a backfill takes, the retry by hand (storage/retries.py, llm_analysis.py --retry,
the Pipeline page), Azure's content filter. On SQLite, and on Postgres with TEST_DATABASE_URL."""
import copy
import json
import shutil
import sys

import openai
import builders
import pytest

import config
import jobqueue
import llm_analysis
from dashboard.queries import configuration as qc
from storage import config_tables, db, retries
from tasks import analyse, fetch_page, llm
from test_analyse import (ANALYSES, REPLY, TEXT, H, add_answer, add_page, con, fake, status_error,  # noqa: F401
                          due, switch_on, swept)

__all__ = ["con", "fake"]

ANSWER = "analyse_answer"
BAD = copy.deepcopy(REPLY)
BAD["values"]["nature"]["quote"] = "It was built by monks in the year 900 as a royal herb garden."
ZERO = {"new": 0, "failed": 0, "older": 0}


def the(con):
    return analyse.definition(con, "orchard_hall")


def answers(con, n, date="2026-11-12", text=TEXT):
    run = builders.collection(con, date)
    ids = [add_answer(con, run, i + 1, f"{text}\n\nItem {date} {i}.") for i in range(n)]
    switch_on(con, range(1, n + 1), "2026-11-10")
    return ids


def jobs(con, task=ANSWER):
    return con.execute("SELECT * FROM jobs WHERE task = ? ORDER BY id", (task,)).fetchall()


def fail_all(con, error="boom"):
    con.execute("UPDATE jobs SET status = 'failed', attempts = 3, last_error = ?", (error,))
    con.commit()


def new_version(con, tmp_path):
    """orchard_hall with its prompt changed, loaded as the current version."""
    folder = tmp_path / "v2" / "orchard_hall"
    shutil.copytree(ANALYSES / "orchard_hall", folder)
    with open(folder / "prompt.md", "a") as f:
        f.write("\nBe brief.\n")
    assert analyse.sync_definitions(con, tmp_path / "v2") == {"orchard_hall": "new"}


# ---- Backfill -------------------------------------------------------------------------------------------------------

def test_a_backfill_takes_new_failed_and_older_version_items_and_never_a_current_one_twice(con, fake, tmp_path):
    old = answers(con, 3, "2026-10-25")          # before the switch: only a backfill takes them
    analyse.backfill(con, the(con), prompt_ids=None)
    con.commit()
    assert jobqueue.work(con, ANSWER, mode="sync")["done"] == 3
    new_version(con, tmp_path)
    done_now, failed_now, _ = old
    # One analysed by the current version, one whose job of it failed, one left with the old version's result; one new.
    d = the(con)
    key = lambda i: con.execute("SELECT item_key FROM jobs WHERE item_key LIKE ?", (f"orchard_hall:{i}:%",)
                                ).fetchone()[0]   # noqa: E731
    jobqueue.enqueue(con, ANSWER, [key(done_now), key(failed_now)], d["version"])
    con.execute("UPDATE jobs SET status = 'done' WHERE version = ? AND item_key = ?", (d["version"], key(done_now)))
    con.execute("UPDATE jobs SET status = 'failed', attempts = 3, last_error = ? WHERE version = ? AND item_key = ?",
                (llm.REJECTED + "the quote", d["version"], key(failed_now)))
    con.commit()
    run = builders.collection(con, "2026-10-26")
    add_answer(con, run, 1, TEXT + "\n\nNever analysed.")

    expected = {ANSWER: {"new": 1, "failed": 1, "older": 1}, "analyse_page": ZERO}
    assert analyse.backfill(con, d, dry_run=True) == expected
    assert analyse.backfill(con, d) == expected
    con.commit()
    queued = [j for j in jobs(con) if j["status"] == "queued"]
    assert len(queued) == 3 and {j["version"] for j in queued} == {d["version"]}
    revived = next(j for j in queued if j["item_key"] == key(failed_now))
    assert revived["attempts"] == 0 and revived["last_error"] == llm.REJECTED + "the quote"
    assert analyse.backfill(con, d) == {ANSWER: ZERO, "analyse_page": ZERO}   # asked again: nothing
    assert jobqueue.work(con, ANSWER, mode="sync")["done"] == 3
    assert analyse.backfill(con, d) == {ANSWER: ZERO, "analyse_page": ZERO}


def test_a_backfill_takes_a_job_that_failed_under_an_older_version_and_a_skipped_one(con, tmp_path):
    answers(con, 1)
    assert swept(con)
    first = the(con)
    fail_all(con)
    new_version(con, tmp_path)
    assert analyse.backfill(con, the(con), dry_run=True)[ANSWER] == {"new": 0, "failed": 1, "older": 0}
    # Queued, skipped when another version became current, then this version again: enqueue() adds nothing for it.
    con.execute("UPDATE jobs SET status = 'skipped'")
    config_tables.save_analysis(con, "t", "orchard_hall", first["version"], first["config"], first["prompt"], first["schema"])
    con.commit()
    jobqueue.sweep(con, ANSWER)
    assert [j["status"] for j in jobs(con)] == ["skipped"]
    assert analyse.backfill(con, the(con))[ANSWER]["new"] == 1
    assert [j["status"] for j in jobs(con)] == ["queued"]


def test_a_requested_backfill_stores_how_many_of_each_kind(con):
    answers(con, 2, "2026-10-25")
    rid = config_tables.request_backfill(con, "editor", "orchard_hall")
    assert analyse.run_backfills(con, dry_run=True) == {rid: {"new": 2, "failed": 0, "older": 0}}
    assert not jobs(con)
    assert analyse.run_backfills(con) == {rid: {"new": 2, "failed": 0, "older": 0}}
    row = qc.backfills(con).iloc[0]
    assert (row["n_queued"], row["new"], row["failed"], row["older_version"]) == (2, 2, 0, 0)
    pending = config_tables.request_backfill(con, "editor", "orchard_hall")
    assert qc.backfills(con).set_index("id").loc[pending, ["new", "failed", "older_version"]].isna().all()


# ---- Retry by hand ----------------------------------------------------------------------------------------------------

def test_retry_queues_only_jobs_of_the_current_version_and_item_and_logs_them(con, tmp_path):
    a, b, c = answers(con, 3)
    swept(con)
    fail_all(con)
    builders.read(con, con.execute("SELECT reply_id FROM answers WHERE id = ?", (b,)).fetchone()[0], TEXT)   # b is replaced
    con.execute("UPDATE jobs SET version = 'gone' WHERE item_key LIKE ?", (f"orchard_hall:{c}:%",))
    con.commit()
    found = retries.failed_jobs(con)
    assert [(j["item"], j["analysis"], j["reason"]) for j in found] == [(f"answer {a}", "orchard_hall", "boom")]
    ids = [j["id"] for j in jobs(con)]
    assert retries.retry_jobs(con, "editor", [found[0]["id"]]) == 1
    assert [j["status"] for j in jobs(con)] == ["queued", "failed", "failed"]
    assert (jobs(con)[0]["attempts"], jobs(con)[0]["last_error"]) == (0, "boom")
    assert retries.retry_jobs(con, "editor", [ids[0]]) == 0          # queued already
    log = con.execute("SELECT editor, table_name, old, new FROM config_changes WHERE table_name = 'jobs'").fetchall()
    assert len(log) == 1 and log[0]["editor"] == "editor" and '"failed"' in log[0]["old"]


def test_failed_page_analyses_are_listed_while_the_version_is_current(con):
    rid = answers(con, 1)[0]
    vid = add_page(con, "https://a.eu/x", TEXT, rid)
    swept(con, "analyse_page")
    fail_all(con)
    assert [j["item"] for j in retries.failed_jobs(con)] == ["https://a.eu/x"]
    con.execute("UPDATE pages SET current_text_id = ? WHERE url = 'https://a.eu/x'", (vid + 1,))
    assert retries.failed_jobs(con) == []


@pytest.mark.parametrize("mode", ["sync", "batch"])
def test_the_retry_by_hand_tells_the_model_what_was_refused(con, fake, mode):
    answers(con, 1)
    swept(con)
    fake.reply = lambda body: BAD
    for _ in range(6 if mode == "batch" else 3):                    # batch: a run sends, the next collects
        jobqueue.work(con, ANSWER, mode=mode, limit=1)
        due(con)
    assert jobs(con)[0]["status"] == "failed"
    assert len(fake.bodies[0]["messages"]) == 2                     # the first request is the plain one
    fake.reply = lambda body: REPLY if len(body["messages"]) == 3 else BAD
    assert retries.retry_jobs(con, "editor", [jobs(con)[0]["id"]]) == 1
    jobqueue.work(con, ANSWER, mode=mode, limit=1)
    if mode == "batch":
        jobqueue.work(con, ANSWER, mode=mode, limit=1)
    assert jobs(con)[0]["status"] == "done"
    assert "values.nature.quote" in fake.bodies[-1]["messages"][2]["content"]


def test_a_done_item_is_run_again_by_its_key_and_its_result_replaced(con, fake, monkeypatch, capsys):
    answers(con, 2)
    swept(con)
    assert jobqueue.work(con, ANSWER, mode="sync")["done"] == 2
    key, other = [j["item_key"] for j in jobs(con)]
    retry = lambda keys, dry: llm_analysis.retry(con, None, keys, "editor", dry)   # noqa: E731
    retry([], False)                                               # nothing failed: done jobs are left alone
    assert "0 jobs queued again" in capsys.readouterr().out
    retry([key, "orchard_hall:0:nothing"], True)
    out = capsys.readouterr().out
    assert "1 jobs would be queued" in out and "Not queued: orchard_hall:0:nothing" in out
    assert [j["status"] for j in jobs(con)] == ["done", "done"]
    fake.reply = lambda body: {**REPLY, "false_matches": ["Orchard Hall"]}
    retry([key], False)
    assert [j["status"] for j in jobs(con)] == ["queued", "done"]
    assert jobqueue.work(con, ANSWER, mode="sync")["done"] == 1
    results = [r[0] for r in con.execute("SELECT output FROM analysis_results ORDER BY answer_id")]
    assert len(results) == 2 and [json.loads(o)["false_matches"] for o in results] == [["Orchard Hall"], []]


def test_exhausted_pages_are_made_due_once_more(con):
    rid = answers(con, 1)[0]
    for url in ("https://a.eu/blocked", "https://a.eu/waiting", "https://a.eu/ok"):
        add_page(con, url, TEXT, rid)
    con.execute("UPDATE pages SET status = 'ok' WHERE url = 'https://a.eu/ok'")
    con.execute("UPDATE pages SET status = 'blocked', attempts = 4 WHERE url = 'https://a.eu/blocked'")
    con.execute("UPDATE pages SET status = 'failed', attempts = 1, next_fetch = '2100-01-01' "
                "WHERE url = 'https://a.eu/waiting'")
    con.commit()
    pages = retries.exhausted_pages(con)
    assert [p["url"] for p in pages] == ["https://a.eu/blocked"]
    assert fetch_page.scrape_list(con) == []
    assert retries.retry_pages(con, "editor", [pages[0]["id"]]) == 1
    assert [p["url"] for p in fetch_page.scrape_list(con)] == ["https://a.eu/blocked"]
    assert con.execute("SELECT attempts FROM pages WHERE id = ?", (pages[0]["id"],)).fetchone()[0] == 4
    assert retries.retry_pages(con, "editor", [pages[0]["id"]]) == 0
    assert con.execute("SELECT COUNT(*) FROM config_changes WHERE table_name = 'pages'").fetchone()[0] == 1


def test_a_crashed_page_fetch_is_listed_until_a_newer_job_has_its_key(con):
    rid = answers(con, 1)[0]
    add_page(con, "https://a.eu/x", TEXT, rid)
    pid = con.execute("SELECT id FROM pages").fetchone()[0]
    jobqueue.enqueue(con, "fetch_page", [f"{pid}:new"], "1")
    fail_all(con, "fetch: KeyError")
    assert [(j["task"], j["item"]) for j in retries.failed_jobs(con)] == [("fetch_page", "https://a.eu/x")]
    jobqueue.enqueue(con, "fetch_page", [f"{pid}:new"], "2")
    assert retries.failed_jobs(con) == []


# ---- Content filter ---------------------------------------------------------------------------------------------------

def filtered_request(body):
    e = status_error(openai.BadRequestError, 400)
    e.code = "content_filter"
    raise e


@pytest.mark.parametrize("how", ["refused request", "cut reply", "batch line"])
def test_the_content_filter_fails_a_job_at_once_and_only_a_retry_by_hand_sends_it_again(con, fake, monkeypatch, how):
    answers(con, 1)
    swept(con)
    if how == "refused request":
        fake.chat.completions.create = lambda **body: filtered_request(body)
    elif how == "cut reply":
        create = fake.chat.completions.create

        def cut(**body):
            out = create(**body).model_dump()
            out["choices"][0]["finish_reason"] = "content_filter"
            return type("C", (), {"model_dump": lambda self: out})()
        fake.chat.completions.create = cut
    else:
        monkeypatch.setattr(llm.azure_openai, "parse_lines", lambda text: {
            f"job-{jobs(con)[0]['id']}-1": {"response": {"status_code": 400, "body": {"error": {
                "code": "content_filter", "message": "filtered"}}}}} if text else {})
    mode = "batch" if how == "batch line" else "sync"
    jobqueue.work(con, ANSWER, mode=mode)
    if mode == "batch":
        jobqueue.work(con, ANSWER, mode=mode)
    job = jobs(con)[0]
    assert (job["status"], job["attempts"]) == ("failed", 1)
    assert ("HTTP 400" if how == "refused request" else "filter") in job["last_error"]
    assert retries.retry_jobs(con, "editor", [job["id"]]) == 1


# ---- CLI ------------------------------------------------------------------------------------------------------------

@pytest.fixture
def cli(tmp_path, monkeypatch):
    """A database llm_analysis.main() connects to, and a way to run it."""
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "cli.db")
    c = db.connect()
    db.seed(c)
    c.execute("DELETE FROM prompt_analyses")
    analyse.sync_definitions(c)

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["llm_analysis.py", "--analysis", "orchard_hall", "--editor", "cli", *args])
        llm_analysis.main()
    yield c, run
    c.close()


def test_cli_backfill_request_switch_and_retry(cli, capsys):
    con, run = cli
    add_answer(con, builders.collection(con, "2026-10-25"), 1, TEXT)
    run("--switch", "on", "--prompts", "1")
    assert con.execute("SELECT editor FROM config_changes WHERE table_name = 'prompt_analyses'").fetchone()[0] == "cli"

    for bad in (("--request",), ("--backfill", "--request", "--to", "2026-11-01")):
        with pytest.raises(SystemExit):
            run(*bad)
    run("--backfill", "--request", "--dry-run")
    assert not config_tables.pending_backfills(con) and not jobs(con)
    run("--backfill", "--request", "--from", "2026-10-01")
    assert "1 (new 1, failed 0, older version 0) items would be queued" in capsys.readouterr().out
    assert len(config_tables.pending_backfills(con)) == 1 and not jobs(con)

    run("--backfill", "--to", "2026-10-31")                        # no Azure credentials: it only queues
    assert [j["status"] for j in jobs(con)] == ["queued"]
    assert con.execute("SELECT new FROM config_changes WHERE key = 'cli'").fetchone()[0].count('"new": 1') == 1

    fail_all(con)
    run("--retry", "--dry-run")
    assert f"orchard_hall:" in capsys.readouterr().out and jobs(con)[0]["status"] == "failed"
    run("--retry")
    assert jobs(con)[0]["status"] == "queued"


# ---- Pipeline page ----------------------------------------------------------------------------------------------------

def test_the_pipeline_page_retries_only_once_editing_is_unlocked(tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    monkeypatch.setenv("admin_password", "secret")
    c = db.connect()
    db.seed(c)
    c.execute("DELETE FROM prompt_analyses")
    analyse.sync_definitions(c)
    answers(c, 1)
    swept(c)
    latest = c.execute("SELECT MAX(id) FROM collections").fetchone()[0]
    lost = builders.reply(c, latest, engine="gemini", status="failed", error="job faulted", attempts=5)
    fail_all(c, "reply rejected: the quote")
    st.cache_data.clear()

    def page():
        from dashboard.views import pipeline
        pipeline.render()
    at = AppTest.from_function(page, default_timeout=30).run()
    assert not at.exception
    assert [b.disabled for b in at.button if b.label.startswith("Retry all")] == [True, True]   # replies, then jobs
    at.session_state["editor"] = "Sam"
    at.run()
    next(b for b in at.button if b.label == "Retry all jobs (1)").click().run()
    assert not at.exception and "1 jobs queued" in at.success[-1].value
    assert [j["status"] for j in jobs(c)] == ["queued"]
    next(b for b in at.button if b.label == "Retry all replies (1)").click().run()
    assert not at.exception and "1 replies queued" in at.success[-1].value
    assert tuple(c.execute("SELECT status, attempts FROM replies WHERE id = ?", (lost,)).fetchone()) == ("queued", 0)
    assert {tuple(r) for r in c.execute("SELECT table_name, editor FROM config_changes WHERE editor = 'Sam'")} == {
        ("jobs", "Sam"), ("replies", "Sam")}
    c.close()
