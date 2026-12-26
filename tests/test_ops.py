"""Operations: run logs in the database (storage/logs.py), the scheduler switch and the tick's heartbeat (tick.py),
the readiness checks of the Pipeline page (dashboard/queries/ops.py), the export's logs and batches. On a temporary
SQLite database."""
import gzip
import io
import json
import shutil
import sys
import time
import zipfile
from contextlib import contextmanager

import pytest

import config
from dashboard.queries import ops
from storage import config_tables, db, export, logs

sys.path.insert(0, str(config.ROOT / "src"))
import tick  # noqa: E402  (an entry script, imported here to test its main())


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    c = db.connect()
    db.seed(c)
    yield c
    c.close()


def rows(con):
    return [dict(zip(r.keys(), r)) for r in con.execute("SELECT * FROM logs ORDER BY id")]


def test_capture_keeps_the_output_and_the_outcome(con, capsys):
    with logs.capture("collect") as run:
        print("hello")
        print("to stderr", file=sys.stderr)
        run.summary = "1 run"
    assert "hello" in capsys.readouterr().out          # still printed
    with pytest.raises(RuntimeError):
        with logs.capture("scraper"):
            print("before")
            raise RuntimeError("boom")
    with pytest.raises(SystemExit):
        with logs.capture("rebuild"):
            sys.exit("Bad analysis")
    ok, err, exited = rows(con)
    assert (ok["status"], ok["summary"], ok["finished_at"] is not None) == ("ok", "1 run", True)
    assert "hello" in ok["text"] and "to stderr" in ok["text"]
    assert err["status"] == "error" and "RuntimeError: boom" in err["text"] and "before" in err["text"]
    assert exited["status"] == "error" and "Bad analysis" in exited["text"]


def test_capture_cuts_a_huge_log(con, monkeypatch):
    monkeypatch.setattr(logs, "MAX_CHARS", 10)
    with logs.capture("tick"):
        print("x" * 50)
    assert rows(con)[0]["text"].startswith("x" * 10 + "\n[log cut at 10")


def test_a_paused_tick_records_its_heartbeat_and_does_nothing(con, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    monkeypatch.setenv("oxylab_key", "x")
    monkeypatch.setattr(tick, "tick", lambda *a: pytest.fail("a paused tick must not run"))
    tick.main()   # a fresh database: the code version was never recorded, so it re-derives (spends nothing)
    assert "Paused" in capsys.readouterr().out
    beat = config_tables.heartbeat(con)
    assert beat["database"] == db.location() and beat["keys"]["oxylabs"] and beat["enabled"] is False
    assert [r["source"] for r in rows(con)] == ["rebuild"]
    tick.main()
    assert "Paused" in capsys.readouterr().out
    assert [r["source"] for r in rows(con)] == ["rebuild"]   # nothing else logged while paused


def test_a_paused_tick_loads_the_definitions_and_queues_nothing(con, monkeypatch, capsys, tmp_path):
    con.execute("INSERT INTO runs (run_date, provider, started_at) VALUES ('2026-11-02', 'oxylabs', 'x')")
    con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, status, answer_md) "
                "VALUES (1, 1, 'chatgpt', 'US', 'done', 'The Orchard Hall is lovely.')")
    con.commit()
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    current = lambda: con.execute("SELECT name, version FROM analyses WHERE is_current = 1").fetchall()   # noqa: E731
    tick.main()
    first = [tuple(r) for r in current()]
    assert [n for n, _ in first] == ["orchard_hall"] and "Analyses in use" not in capsys.readouterr().out
    # a newer version made in the app: the folder holds an earlier one; and an analysis without a folder
    con.execute("UPDATE analyses SET is_current = 0")
    con.executemany("INSERT INTO analyses (name, version, is_current, config, prompt, schema) "
                    "VALUES (?, 'v9', 1, '{\"applies_to\": [\"answer\"]}', 'p', '{}')", [("orchard_hall",), ("gone",)])
    con.commit()
    tick.main()
    assert ("Analyses in use that differ from the configuration folder: orchard_hall (its folder holds an earlier "
            "version), gone (no folder).") in capsys.readouterr().out
    assert {tuple(r) for r in current()} == {("orchard_hall", "v9"), ("gone", "v9")}
    assert con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_the_paused_load_holds_the_tick_lock(con, monkeypatch):
    """A second process loading at the same moment would race it."""
    held = []

    @contextmanager
    def lock():
        held.append(True)
        yield True
        held.pop()
    loads = []
    monkeypatch.setattr(tick, "tick_lock", lock)
    monkeypatch.setattr(tick, "load_definitions", lambda c: loads.append(bool(held)))
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    tick.main()
    tick.main()          # the second has no past data to bring up to date
    assert loads == [True, True]


@pytest.mark.parametrize("enabled", [False, True])
def test_a_views_file_the_database_refuses_does_not_end_the_tick(con, monkeypatch, capsys, tmp_path, enabled):
    root = shutil.copytree(config.ANALYSES_DIR, tmp_path / "analyses")
    (root / "orchard_hall" / "views.sql").write_text("CREATE VIEW broken AS SELECT FROM;", encoding="utf-8")
    monkeypatch.setattr(tick.analyse.sync_definitions, "__defaults__", (root,))
    if enabled:
        config_tables.set_scheduler(con, "Tester", True)
    for k in SECRETS:                                              # no key: nothing to collect with
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    tick.main()
    out = capsys.readouterr().out
    assert "Bad analysis, definitions not loaded (the previous ones stay in use): OperationalError" in out
    assert con.execute("SELECT status FROM logs ORDER BY id DESC").fetchone()[0] == "ok"   # past data, or the tick


@pytest.fixture
def bad_folder(monkeypatch, tmp_path):
    """A brand with two problems, for a fresh database."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    monkeypatch.setattr(config, "BRANDS_FILE", tmp_path / "brands.json")
    config.BRANDS_FILE.write_text('{"Foo Garden": {"kind": "rival", "patterns": ["foo("]}}', encoding="utf-8")


def test_the_dashboard_shows_the_problems_of_a_bad_folder(bad_folder):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    st.cache_resource.clear()
    try:
        at = AppTest.from_file(str(config.ROOT / "src" / "app.py"), default_timeout=60).run()
    finally:
        st.cache_resource.clear()
    assert not at.exception and "Nothing was loaded" in at.error[0].value
    assert "kind must be one of" in at.code[0].value and "not a valid regular expression" in at.code[0].value
    assert db.connect().execute("SELECT COUNT(*) FROM prompts").fetchone()[0] == 0


def test_a_tick_refuses_a_bad_folder_on_a_fresh_database(bad_folder, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    with pytest.raises(SystemExit) as e:
        tick.main()
    assert "kind must be one of" in str(e.value) and "not a valid regular expression" in str(e.value)   # so exit code 1
    assert db.connect().execute("SELECT COUNT(*) FROM ticks").fetchone()[0] == 0


def test_a_started_tick_runs_and_logs(con, monkeypatch):
    config_tables.set_scheduler(con, "Tester", True)
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    monkeypatch.setattr(tick, "tick", lambda c, dry: (print("working"), "all done")[1])
    tick.main()
    log = rows(con)[0]
    assert (log["source"], log["status"], log["summary"]) == ("tick", "ok", "all done") and "working" in log["text"]
    assert con.execute("SELECT summary FROM ticks").fetchone()[0] == "all done"
    assert con.execute("SELECT editor FROM config_changes WHERE table_name = 'settings' AND key = 'scheduler'"
                       ).fetchone()[0] == "Tester"


def test_checks_gate_the_start(con, monkeypatch):
    names = lambda cs: {c["check"]: c["ok"] for c in cs}   # noqa: E731
    first = names(ops.checks(con))
    assert first["Dashboard reaches the database"] and not first["The database is Postgres"]
    assert not first["Tick service is running (heartbeat in the last 2 hours)"]
    assert first["Configuration seeded"]               # the test configuration's brands, prompts and labels
    assert not first["LLM analyses"]                    # none loaded: a warning only
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    for k in ("oxylab_key", "AZURE_OPENAI_ENDPOINT", "AZURE_API_KEY"):
        monkeypatch.setenv(k, "x")
    tick.main()                                         # paused: heartbeat only
    after = names(ops.checks(con))
    assert after["Tick service is running (heartbeat in the last 2 hours)"]
    assert after["Tick service uses this same database"] and after["Tick service has the Azure OpenAI settings"]
    assert not ops.ready(ops.checks(con))               # SQLite


SECRETS = ("oxylab_key", "brightdata_key", "AZURE_OPENAI_ENDPOINT", "AZURE_API_KEY")


@pytest.mark.parametrize("keys, analysis_on, missing", [
    (["oxylab_key"], False, None),
    (["brightdata_key"], False, None),                  # any one provider
    ([], False, "a collecting provider's key"),
    (["oxylab_key"], True, "the Azure OpenAI settings"),
    (["oxylab_key", "AZURE_API_KEY"], True, "the Azure OpenAI settings"),
    (SECRETS, True, None),
])
def test_the_keys_the_start_requires(con, monkeypatch, keys, analysis_on, missing):
    if not analysis_on:                                 # switches of an inactive prompt don't count
        con.execute("UPDATE prompts SET active = 0 WHERE number > 1")
        con.execute("DELETE FROM prompt_analyses WHERE prompt_id = (SELECT id FROM prompts WHERE number = 1)")
    con.commit()
    for k in SECRETS:
        monkeypatch.delenv(k, raising=False)
    for k in keys:
        monkeypatch.setenv(k, "x")
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    tick.main()
    con.execute("DELETE FROM domain_labels")            # a warning only
    checks = [c for c in ops.checks(con) if c["check"] != "The database is Postgres"]
    assert [c["check"] for c in checks if c["required"] and not c["ok"]] == \
        ([f"Tick service has {missing}"] if missing else [])
    assert ops.ready(checks) is (missing is None)
    detail = {c["check"]: c["detail"] for c in checks}
    collects = [p for p, k in (("oxylabs", "oxylab_key"), ("brightdata", "brightdata_key")) if k in keys]
    assert detail["Tick service has a collecting provider's key"] == (
        f"Collects with: {', '.join(collects)}" if collects else "no key of oxylabs or brightdata on the tick service")
    assert detail["Domains are labelled"].startswith("no domain label")


def test_analyses_are_optional_for_the_start(con):
    """Seeded with brands, prompts and labels is enough; the LLM analyses check only warns (docs/deployment.md)."""
    by_name = lambda: {c["check"]: c for c in ops.checks(con)}   # noqa: E731
    checks = by_name()
    assert checks["Configuration seeded"]["ok"] and checks["Configuration seeded"]["required"]
    llm = checks["LLM analyses"]
    assert not llm["ok"] and not llm["required"] and llm["detail"].startswith("no LLM analysis")
    con.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) "
                "VALUES ('garden_tone', 'v1', 1, '{\"applies_to\": [\"answer\"]}', 'p', '{}')")
    llm = by_name()["LLM analyses"]
    assert not llm["ok"] and "none switched on" in llm["detail"]   # loaded but never runs
    prompt = con.execute("SELECT MIN(id) FROM prompts").fetchone()[0]
    con.execute("INSERT INTO prompt_analyses (prompt_id, analysis, since) VALUES (?, 'garden_tone', '2026-12-01')",
                (prompt,))
    assert by_name()["LLM analyses"]["ok"]


@pytest.mark.parametrize("build, has_db", [(export.build_export, True), (export.build_logs_export, False)])
def test_the_export_carries_logs_and_batches(con, build, has_db):
    """The Pipeline page's zip (build_logs_export) holds the logs and batches only; the CLI's adds geo.db."""
    with logs.capture("tick") as run:
        print("a tick's output")
        run.summary = "done"
    con.execute("INSERT INTO llm_batches (batch_id, task, model, n_jobs, submitted_at, status, input_gz, output_gz) "
                "VALUES ('b1', 'analyse_answer', 'm', 1, '2026-11-11', 'completed', ?, ?)",
                (gzip.compress(b'{"custom_id": "job-1-1"}\n'), gzip.compress(b'{"custom_id": "job-1-1", "ok": 1}\n')))
    con.commit()
    with zipfile.ZipFile(io.BytesIO(build())) as z:
        names = z.namelist()
        log = next(n for n in names if n.startswith("logs/runs/"))
        assert "a tick's output" in z.read(log).decode() and log.endswith(".log")
        assert z.read("batches/b1.input.jsonl") == b'{"custom_id": "job-1-1"}\n'
        assert b'"ok": 1' in z.read("batches/b1.output.jsonl")
        assert ("geo.db" in names) == has_db


def test_a_crashing_task_does_not_stop_the_others_and_the_run_ends_as_an_error(con, monkeypatch):
    """One bad batch reply must not crash every tick before fetch_page's turn: the crash is rolled back and
    logged, the other tasks run, the tick row is closed with the error and the run log says error."""
    config_tables.set_scheduler(con, "Tester", True)
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    monkeypatch.setattr(tick.runs, "start", lambda *a, **k: {})
    monkeypatch.setattr(tick.runs, "pending_runs", lambda *a, **k: {})
    monkeypatch.setattr(tick.analysis, "config_changed", lambda c: False)
    worked, slices = [], {}

    def work(c, name, deadline=None, sync_s=None):
        if name == "analyse_page":
            raise ValueError("PostgreSQL text fields cannot contain NUL (0x00) bytes")
        worked.append(name)
        slices[name] = sync_s
        return {"done": 1}

    monkeypatch.setattr(tick.jobqueue, "sweep", lambda c, name, dry_run=False: 0)
    monkeypatch.setattr(tick.jobqueue, "work", work)
    with pytest.raises(SystemExit):
        tick.main()
    assert worked == ["analyse_answer", "fetch_page"]
    assert slices == {"analyse_answer": config.TICK["llm_sync_s"], "fetch_page": None}   # the LLM tasks' sync slice
    summary = con.execute("SELECT summary FROM ticks").fetchone()[0]
    assert "analyse_page: ERROR ValueError" in summary and "fetch_page: 0 queued, done=1" in summary
    log = rows(con)[0]
    assert log["status"] == "error" and "Traceback" in log["text"] and "Tasks that crashed: analyse_page" in log["text"]


def test_the_tick_drains_llm_batches_while_they_are_out(tmp_path, monkeypatch):
    """Step 6: while jobs are out in a batch, the tick waits, works the LLM tasks again (collect, submit the next),
    and stops when none is waiting; a tick with nothing out returns at once."""
    con = db.connect(tmp_path / "geo.db")
    con.execute("INSERT INTO jobs (task, item_key, version, status) VALUES ('analyse_page', 'a', 'v', 'waiting'), "
                "('analyse_page', 'b', 'v', 'queued')")
    con.commit()
    calls = []

    def work(c, name, deadline=None, sync_s=None):
        calls.append(name)
        if name == "analyse_page":   # 1st round: the batch ends, the queued job goes out; 2nd: that one ends
            n = c.execute("UPDATE jobs SET status = 'done' WHERE status = 'waiting'").rowcount
            c.execute("UPDATE jobs SET status = 'waiting' WHERE status = 'queued'")
            c.commit()
            return {"done": n}
        return {}

    monkeypatch.setattr(tick.jobqueue, "work", work)
    slept = []
    tick.FAILED.clear()
    line = tick.drain_llm(con, time.time() + 3600, sleep=slept.append)
    assert len(slept) == 2 and calls.count("analyse_page") == 2 and "2 rounds" in line and "done=2" in line
    assert con.execute("SELECT COUNT(*) FROM jobs WHERE status = 'done'").fetchone()[0] == 2
    assert tick.drain_llm(con, time.time() + 3600, sleep=slept.append) == "" and len(slept) == 2   # nothing out
    con.execute("INSERT INTO jobs (task, item_key, version, status) VALUES ('analyse_page', 'c', 'v', 'waiting')")
    con.commit()
    assert "still out" in tick.drain_llm(con, time.time() + 30, sleep=slept.append)   # no time left: no wait
    con.close()


def test_the_drain_runs_sync_work_while_jobs_are_queued_and_stops_at_its_deadline(tmp_path, monkeypatch):
    """Step 6 with sync analyses: no batch out, sync jobs queued: rounds run them without waiting, each with at most
    llm_poll_s of sync time; a round where nothing could run ends the drain; no time left: no round."""
    con = db.connect(tmp_path / "geo.db")
    con.executemany("INSERT INTO jobs (task, item_key, version, status) VALUES ('analyse_answer', ?, 's', 'queued')",
                    [(k,) for k in "abc"])
    con.commit()
    monkeypatch.setattr(tick, "queued_sync", lambda c, tasks: c.execute(
        "SELECT COUNT(*) FROM jobs WHERE status = 'queued'").fetchone()[0])
    slices = []

    def work(c, name, deadline=None, sync_s=None):
        slices.append(sync_s)
        if name != "analyse_answer":
            return {}
        n = c.execute("UPDATE jobs SET status = 'done' WHERE id = (SELECT MIN(id) FROM jobs WHERE status = 'queued')"
                      ).rowcount
        c.commit()
        return {"done": n, "pool lowest": 4} if n else {}

    monkeypatch.setattr(tick.jobqueue, "work", work)
    slept = []
    tick.FAILED.clear()
    line = tick.drain_llm(con, time.time() + 3600, sleep=slept.append)
    assert not slept and "3 rounds" in line and "done=3" in line and "pool lowest=4" in line
    assert all(0 <= s <= config.TICK["llm_poll_s"] for s in slices)
    con.execute("INSERT INTO jobs (task, item_key, version, status) VALUES ('analyse_answer', 'd', 's', 'queued')")
    con.commit()
    assert "1 sync queued" in tick.drain_llm(con, time.time() - 1, sleep=slept.append)   # deadline passed
    monkeypatch.setattr(tick.jobqueue, "work", lambda c, name, deadline=None, sync_s=None: {"stopped": 1})
    line = tick.drain_llm(con, time.time() + 3600, sleep=slept.append)
    assert "1 rounds" in line and "1 sync queued" in line and not slept   # nothing could run: no spinning
    con.close()


def test_the_tick_collects_on_the_interval_set_in_the_app(con, monkeypatch):
    from datetime import datetime, timedelta, timezone
    started = []
    monkeypatch.setattr(tick.runs, "start", lambda c, a: started.append(a.retry_failed) or {})
    monkeypatch.setattr(tick.runs, "pending_runs", lambda c, p: {})
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    tick.mark_collection(con, datetime.now(timezone.utc) - timedelta(days=4))
    tick.tick(con, False)
    assert started == [True]                     # weekly default: not due after 4 days, only retries
    config_tables.set_collect_every_days(con, "tester", 3)
    tick.tick(con, False)
    assert started == [True, False]              # every 3 days: due
    assert ops.status(con)["collect_every_days"] == 3


def test_the_schedule_keeps_its_slot():
    """P8: due SLACK before the slot; the slot moves by whole intervals, whatever time the tick starts."""
    from datetime import datetime, timedelta, timezone
    slot, week = datetime(2026, 11, 11, 17, 49, tzinfo=timezone.utc), timedelta(days=7)
    assert tick.is_due(None, week, slot)
    assert tick.is_due(slot, week, slot + week - timedelta(minutes=9))
    assert not tick.is_due(slot, week, slot + week - timedelta(minutes=11))
    assert tick.next_slot(None, week, slot) == slot
    assert tick.next_slot(slot, week, slot + week - timedelta(minutes=9)) == slot + week     # a tick a bit early
    assert tick.next_slot(slot, week, slot + week + timedelta(hours=5)) == slot + week      # a late one
    assert tick.next_slot(slot, week, slot + 3 * week + timedelta(hours=2)) == slot + 3 * week   # paused 3 weeks


def test_a_collection_that_did_not_start_keeps_the_slot_due(con, monkeypatch):
    """P9: the slot is used only once a run exists for the day."""
    from datetime import datetime, timedelta, timezone
    monkeypatch.setattr(tick.runs, "pending_runs", lambda c, p: {})
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    slot = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=7, hours=1)
    tick.mark_collection(con, slot)
    monkeypatch.setattr(tick.runs, "start", lambda c, a: {})   # no key, key rejected
    tick.tick(con, False)
    assert tick.last_collection(con) == slot

    def start(c, a):
        run = c.execute("INSERT INTO runs (run_date, provider, started_at) VALUES (?, 'oxylabs', ?) RETURNING id",
                        (datetime.now(timezone.utc).date().isoformat(), tick.jobqueue.now())).fetchone()[0]
        c.commit()
        return {run: "oxylabs"}
    monkeypatch.setattr(tick.runs, "start", start)
    tick.tick(con, False)
    assert tick.last_collection(con) == slot + timedelta(days=7)


def test_a_run_whose_submits_all_failed_is_finished(con, monkeypatch):
    """P17: every run the tick touched is finished, not only those with jobs pending."""
    run = con.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES "
                      "('2026-11-18', 'oxylabs', '2026-11-18T17:49:00+00:00', 'running') RETURNING id").fetchone()[0]
    prompt = con.execute("SELECT id FROM prompts LIMIT 1").fetchone()[0]
    con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, status, attempts) "
                "VALUES (?, ?, 'chatgpt', 'US', 'failed', 1)", (run, prompt))
    con.commit()
    monkeypatch.setattr(tick.runs, "start", lambda c, a: {run: "oxylabs"})
    monkeypatch.setattr(tick.runs, "pending_runs", lambda c, p: {})
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    tick.tick(con, False)
    assert con.execute("SELECT status, n_failed FROM runs WHERE id = ?", (run,)).fetchone()[:] == ("partial", 1)


def test_collect_waits_for_a_running_tick(con, monkeypatch, capsys):
    """P13: collect.py takes the tick lock, so it can't submit the rows a tick is submitting."""
    import collect
    from storage.lock import tick_lock
    called = []
    monkeypatch.setattr(collect, "collect", called.append)
    monkeypatch.setattr(sys, "argv", ["collect.py", "--retry-failed"])
    with tick_lock() as got:
        assert got
        collect.main()
    assert called == [] and "A tick is running" in capsys.readouterr().out
    collect.main()
    assert len(called) == 1


def test_a_rejected_key_shows_on_the_pipeline_page(con):
    from storage import alerts
    check = lambda: next(x for x in ops.checks(con) if x["check"] == "Every provider takes our key and can be reached")  # noqa: E731
    assert check()["ok"]
    alerts.key_rejected(con, "oxylabs", "HTTP 401: bad key")
    assert not check()["ok"] and "oxylabs" in check()["detail"] and not check()["required"]
    assert ops.status(con)["rejected_keys"]["oxylabs"]["error"] == "HTTP 401: bad key"
    alerts.key_ok(con, "oxylabs")
    assert check()["ok"]


def test_a_provider_that_cannot_be_reached_shows_since_when(con, monkeypatch):
    from storage import alerts
    from streamlit.testing.v1 import AppTest
    alerts.key_rejected(con, "azure", "HTTP 401: bad key")
    con.execute("UPDATE scheduler_state SET version = REPLACE(version, ?, '2026-11-01') WHERE task = ?",
                (alerts.rejected_keys(con)["azure"]["since"][:10], alerts.TASK))
    con.commit()
    alerts.not_reachable(con, "azure", "APITimeoutError: Request timed out.")
    con.execute("UPDATE scheduler_state SET version = ? WHERE task = ?", (json.dumps(
        {"azure": {**alerts.rejected_keys(con)["azure"], "last": "2026-12-24T09:30:00+00:00"}}), alerts.TASK))
    con.commit()
    since = alerts.rejected_keys(con)["azure"]["since"][:16]
    assert not since.startswith("2026-11-01")                    # another reason: another start
    check = next(x for x in ops.checks(con) if x["check"] == "Every provider takes our key and can be reached")
    assert not check["ok"] and not check["required"] and f"azure: not reachable since {since}" in check["detail"]

    monkeypatch.setattr(tick.runs, "start", lambda c, a: {})
    monkeypatch.setattr(tick.runs, "pending_runs", lambda c, p: {})
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    assert f"azure not reachable (since {since})" in tick.tick(con, False)

    def page():
        from dashboard.views import pipeline
        pipeline.render()
    at = AppTest.from_function(page, default_timeout=30).run()
    assert not at.exception
    text = next(w.value for w in at.warning if "azure" in w.value)
    assert "can't be reached" in text and since in text and "last met 2026-12-24T09:30 UTC" in text
    assert "nothing to fix on our side" in text and "clears at the next call that works" in text
    assert "Queued work is tried again by itself" in text and "must be queued again under Failed work" in text
    assert not any("rejected its key" in e.value for e in at.error)


def test_the_ticks_summary_names_what_its_own_queue_work_met(con, monkeypatch):
    from storage import alerts
    monkeypatch.setattr(tick.runs, "start", lambda c, a: {})
    monkeypatch.setattr(tick.runs, "pending_runs", lambda c, p: {})
    monkeypatch.setattr(tick.jobqueue, "TASKS", {"analyse_answer": {}})
    monkeypatch.setattr(tick.jobqueue, "sweep", lambda *a, **kw: 0)
    monkeypatch.setattr(tick, "drain_llm", lambda c, until: "")
    monkeypatch.setattr(tick.jobqueue, "work", lambda c, name, **kw: alerts.not_reachable(c, "azure", "HTTP 503") or {})
    assert "azure not reachable (since" in tick.tick(con, False)


def test_the_tick_looks_up_redirects_and_survives_their_crash(con, monkeypatch):
    monkeypatch.setattr(tick.runs, "start", lambda c, a: {})
    monkeypatch.setattr(tick.runs, "pending_runs", lambda c, p: {})
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    monkeypatch.setattr(tick.redirects, "resolve", lambda c, seconds: {"resolved": seconds})
    assert f"source redirects (resolved {tick.config.TICK['redirects_s']})" in tick.tick(con, False)

    def crash(c, seconds):
        raise ValueError("a bug")
    monkeypatch.setattr(tick.redirects, "resolve", crash)
    assert "redirects: ERROR ValueError: a bug" in tick.tick(con, False) and tick.FAILED == ["redirects"]
    tick.FAILED.clear()
    monkeypatch.setattr(tick.redirects, "resolve", lambda *a: pytest.fail("a dry run must not look anything up"))
    tick.tick(con, True)
