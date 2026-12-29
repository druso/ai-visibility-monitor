"""The jobs of the marks (storage/marks.py, tasks/analyse.py, tasks/llm.py): none lost, made twice or paid twice; what
is stored when the record changed while its request was out; when work is given up; and every reader counting the same
marks (docs/llm_analysis.md, "On the queue"). On SQLite and Postgres."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import builders
import openai
import pytest
from tool_calls import call
from test_analyse import (TEXT, add_answer, add_page, azure_refusal, con, fake, status_error, statuses,  # noqa: F401
                          swept, switch_on)
from test_marks import STATES

import config
import jobqueue
from analysis import light
from connectors import azure_openai
from dashboard.views import common
from figures import basis, metrics
from figures import analyses as qa
from operations import quality
from storage import alerts, config_tables, false_matches, marks, redo_requests, retries
from tasks import analyse, llm

__all__ = ["con", "fake"]

ED, ANSWER, PAGE = "tester", "analyse_answer", "analyse_page"
LONG = TEXT + "\n\n" + "More words here. " * 20


def ask(con, n=1):
    """n answers, one per prompt, with a queued job each; their ids."""
    switch_on(con, range(1, n + 1))
    run = builders.collection(con, "2026-11-12")
    ids = [add_answer(con, run, i + 1, f"{TEXT}\n\nItem {i}.") for i in range(n)]
    assert swept(con) == ids
    return ids


def sent(con, fake, n=1, task=ANSWER):
    """The queued jobs sent as a batch that isn't ready yet."""
    fake.status = "in_progress"
    assert jobqueue.work(con, task, mode="batch")["submitted"] == n
    fake.status = "completed"


def collect(con, task=ANSWER):
    return jobqueue.work(con, task, mode="batch")


def the_output(con):
    return con.execute("SELECT * FROM outputs").fetchone()


# ---- The record changes while its request is out ---------------------------------------------------------------------

def another_brand(con):
    """The text names one more brand from now on, also in what was read before."""
    config_tables.save_brand(con, ED, "Zeta Arboretum", "competitor", ["more words here", r"item \d"])
    builders.light_again(con)


@pytest.mark.parametrize("task", [ANSWER, PAGE])
def test_a_light_analysis_that_changes_while_a_batch_is_out_puts_its_output_out_of_step(con, fake, task):
    a = ask(con)[0]
    if task == PAGE:
        add_page(con, "https://a.eu/1", LONG, a)
        swept(con, PAGE)
    sent(con, fake, task=task)
    before = con.execute("SELECT light_version, input_hash FROM jobs WHERE task = ?", (task,)).fetchone()
    another_brand(con)
    assert collect(con, task)["done"] == 1
    out = the_output(con)
    assert (out["out_of_step"], out["light_version"], out["input_hash"]) == (1, *before)
    assert before["light_version"] != light.version(con)
    assert con.execute("SELECT out_of_step FROM current_outputs").fetchone()[0] == 1       # it counts all the same
    config_tables.delete_brand(con, ED, "Zeta Arboretum")
    builders.light_again(con)
    assert the_output(con)["out_of_step"] == 0                                             # what was sent is right again


def test_a_light_analysis_that_changes_during_a_sync_call(con, fake, monkeypatch):
    ask(con)
    add_usage = llm.add_usage
    monkeypatch.setattr(llm, "add_usage", lambda *a: (add_usage(*a), another_brand(con)))   # as the reply arrives
    assert jobqueue.work(con, ANSWER, mode="sync")["done"] == 1
    assert the_output(con)["out_of_step"] == 1 and the_output(con)["light_version"] != light.version(con)


def test_an_output_that_changes_nothing_is_in_step(con, fake):
    """And it says which light analysis it was made from, not the one of today."""
    ask(con)
    sent(con, fake)
    before = light.version(con)
    config_tables.save_brand(con, ED, "Zeta Arboretum", "competitor", ["named nowhere"])
    builders.light_again(con)
    assert collect(con)["done"] == 1 and the_output(con)["out_of_step"] == 0
    assert the_output(con)["light_version"] == before != light.version(con)


def test_a_reply_is_checked_against_the_text_that_was_sent(con, fake):
    """A page typed over meanwhile: the paid reply quotes the text it was given, so it is kept."""
    vid = add_page(con, "https://a.eu/1", LONG, ask(con)[0])
    swept(con, PAGE)
    sent(con, fake, task=PAGE)
    con.execute("UPDATE page_texts SET text_md = 'Orchard Hall, in other words.' WHERE id = ?", (vid,))
    light.texts(con, [vid], light.load(con))
    assert collect(con, PAGE)["done"] == 1 and the_output(con)["out_of_step"] == 1


@pytest.mark.parametrize("mode", ["sync", "batch"])
def test_a_false_match_confirmed_while_the_request_is_out(con, fake, monkeypatch, mode):
    a = ask(con)[0]

    def confirm():
        false_matches.confirm(con, ED, "answer", a, "Orchard Hall")
    if mode == "batch":
        sent(con, fake)
        confirm()
        collect(con)
    else:
        add_usage = llm.add_usage
        monkeypatch.setattr(llm, "add_usage", lambda *args: (add_usage(*args), confirm()))
        jobqueue.work(con, ANSWER, mode="sync")
    assert the_output(con)["out_of_step"] == 1                                             # stored: it was paid
    assert not con.execute("SELECT 1 FROM current_outputs").fetchone()
    false_matches.confirm(con, ED, "answer", a, "Orchard Hall", confirmed_=False)
    assert tuple(con.execute("SELECT out_of_step FROM current_outputs").fetchone()) == (0,)
    assert swept(con) == []


def test_storing_an_output_holds_the_record_first(con, fake, monkeypatch):
    ask(con)
    held, input_hash = [], marks.input_hash
    lock = false_matches.lock
    monkeypatch.setattr(false_matches, "lock", lambda c, t, keys: (held.append((t, list(keys))), lock(c, t, keys))[1])
    monkeypatch.setattr(marks, "input_hash", lambda *a: (held.append("read"), input_hash(*a))[1])
    jobqueue.work(con, ANSWER, mode="sync")
    reply = con.execute("SELECT reply_id FROM answers").fetchone()[0]
    assert held == ["read", ("answer", [reply]), "read"]       # for the request; then held, and read again


# ---- No job lost, made twice or paid twice ---------------------------------------------------------------------------

class Killed(BaseException):
    pass


def test_a_run_killed_while_it_collects_a_batch_keeps_what_it_stored(con, fake, monkeypatch):
    ask(con, 3)
    sent(con, fake, 3)
    task, stored = llm.TASKS[ANSWER], []
    store = task["store"]

    def killed(c, job, *a):
        if len(stored) == 1:
            raise Killed
        stored.append(job["id"])
        return store(c, job, *a)
    with monkeypatch.context() as patch:
        patch.setitem(task, "store", killed)
        with pytest.raises(Killed):
            collect(con)
    con.rollback()
    assert statuses(con) == [("done", 1), ("waiting", 1), ("waiting", 1)]
    assert collect(con)["done"] == 2 and fake.n_batches == 1
    assert statuses(con) == [("done", 1)] * 3
    assert {r[0] for r in con.execute("SELECT input_tokens FROM jobs")} == {100}               # each counted once


@pytest.mark.parametrize("ended", ["completed", "expired", "refused", "gone"])
def test_two_processes_that_collect_one_batch_count_it_once(con, fake, ended):
    ask(con, 2)
    sent(con, fake, 2)
    task = llm.TASKS[ANSWER]
    seen = con.execute("SELECT * FROM jobs ORDER BY id").fetchall()       # as both processes read them
    if ended == "expired":
        fake.status = "expired"
    elif ended == "refused":
        fake.status, fake.batch_errors = "failed", SimpleNamespace(
            data=[SimpleNamespace(code="token_limit_exceeded", message="x")])
    elif ended == "gone":
        fake.batches.retrieve = lambda batch_id: (_ for _ in ()).throw(status_error(openai.NotFoundError, 404))
    con.commit()
    llm.poll_batch(con, fake, task, "batch-1", seen)
    after = [tuple(r) for r in con.execute("SELECT status, attempts, input_tokens FROM jobs ORDER BY id")]
    assert after == [{"completed": ("done", 1, 100), "expired": ("queued", 1, 0)}.get(ended, ("queued", 0, 0))] * 2
    con.commit()
    llm.poll_batch(con, fake, task, "batch-1", seen)
    assert [tuple(r) for r in con.execute("SELECT status, attempts, input_tokens FROM jobs ORDER BY id")] == after


def test_a_mark_has_one_job_per_version_however_often_the_sweep_runs(con, fake):
    ask(con)
    pairs = [(r["item_key"], r["version"]) for r in con.execute("SELECT * FROM jobs")]
    jobqueue.enqueue(con, ANSWER, pairs)                                   # a second process that read them as due
    assert statuses(con) == [("queued", 0)]
    jobqueue.work(con, ANSWER, mode="sync")
    jobqueue.enqueue(con, ANSWER, pairs)
    assert swept(con) == [] and statuses(con) == [("done", 1)]


def test_a_failed_job_is_not_made_again_by_itself(con):
    ask(con)
    con.execute("UPDATE jobs SET status = 'failed', attempts = 3")
    assert swept(con) == [] and statuses(con) == [("failed", 3)]


def test_a_job_whose_mark_is_no_longer_needed_is_skipped_and_queued_again_once_it_is(con, fake):
    a = ask(con)[0]
    con.execute("UPDATE jobs SET attempts = 2, last_error = 'x', created_at = '2026-11-01 00:00:00'")
    false_matches.confirm(con, ED, "answer", a, "Orchard Hall")
    assert not jobqueue.work(con, ANSWER, mode="sync") and not fake.bodies         # not even before the next sweep
    assert swept(con) == [] and [s for s, _ in statuses(con)] == ["skipped"]
    false_matches.confirm(con, ED, "answer", a, "Orchard Hall", confirmed_=False)
    assert swept(con) == [a]
    job = con.execute("SELECT * FROM jobs").fetchone()
    assert (job["attempts"], job["last_error"]) == (0, None) and str(job["created_at"])[:10] > "2026-11-01"


def test_a_job_of_a_version_the_mark_no_longer_wants_is_skipped(con):
    """The page is cited again by a new collection, after a change of the analysis, before its job was sent."""
    vid = add_page(con, "https://a.eu/1", LONG, ask(con)[0])
    assert swept(con, PAGE) == [vid]
    d = analyse.definition(con, "orchard_hall")
    config_tables.save_analysis(con, ED, "orchard_hall", "next", d["config"], d["prompt"] + " Be brief.", d["schema"])
    builders.source(con, add_answer(con, builders.collection(con, "2026-11-13"), 1, "No brand."), 1)
    assert swept(con, PAGE) == [vid]
    assert {r["version"]: r["status"] for r in con.execute("SELECT * FROM jobs WHERE task = ?", (PAGE,))} == \
        {d["version"]: "skipped", "next": "queued"}


def test_the_marks_of_a_request_are_worked_after_the_new_records(con, fake):
    first, second, third = ask(con, 3)
    con.execute("DELETE FROM jobs")
    con.execute("INSERT INTO redo_requests (kind, editor, requested_at, approved_at) VALUES ('llm', ?, ?, ?)",
                (ED, config_tables.now(), config_tables.now()))
    con.execute("UPDATE marks SET request_id = (SELECT id FROM redo_requests) WHERE answer_id = ?", (first,))
    swept(con)
    con.execute("UPDATE jobs SET id = -id WHERE item_key = (SELECT CAST(id AS TEXT) FROM marks WHERE answer_id = ?)",
                (first,))                                                  # queued before the others
    order = []
    for _ in range(3):
        jobqueue.work(con, ANSWER, mode="sync", limit=1)
        order += [r[0] for r in con.execute("SELECT m.answer_id FROM outputs o JOIN marks m ON m.id = o.mark_id")
                  if r[0] not in order]
    assert order == [second, third, first]


# ---- Giving up --------------------------------------------------------------------------------------------------------

def ago(days):
    return datetime.now(timezone.utc) - timedelta(days=days)


def aged(con, *days):
    """The queued jobs, in order, are this many days old."""
    for (job_id,), d in zip(con.execute("SELECT id FROM jobs ORDER BY id").fetchall(), days, strict=True):
        con.execute("UPDATE jobs SET created_at = ? WHERE id = ?", (ago(d).strftime("%Y-%m-%d %H:%M:%S"), job_id))
    con.commit()


def refused_since(con, days):
    """The refusals recorded so far began this many days ago."""
    keys = alerts.rejected_keys(con)
    keys["azure"]["first"] = ago(days).isoformat(timespec="seconds")
    con.execute("UPDATE scheduler_state SET version = ? WHERE task = ?", (json.dumps(keys), alerts.TASK))
    con.commit()


REFUSALS = {"key rejected": lambda: status_error(openai.AuthenticationError, 401),
            "not reachable": lambda: status_error(openai.InternalServerError, 503),
            "no room": lambda: azure_refusal('{"errors": {"data": [{"code": "token_limit_exceeded"}]}}')}


@pytest.fixture
def running(con):
    config_tables.set_scheduler(con, ED, True)
    return con


def refused_run(con, fake, reason):
    fake.create_error = REFUSALS[reason]()
    jobqueue.work(con, ANSWER, mode="batch")
    assert alerts.rejected_keys(con)["azure"]["reason"] == reason


@pytest.mark.parametrize("reason", REFUSALS)
def test_work_as_old_as_the_refusals_is_given_up_after_seven_days(running, fake, reason):
    con = running
    ask(con, 2)
    refused_run(con, fake, reason)
    aged(con, 8, 2)
    refused_since(con, 6.9)
    refused_run(con, fake, reason)
    assert statuses(con) == [("queued", 0)] * 2
    refused_since(con, 7.1)
    refused_run(con, fake, reason)
    old, young = con.execute("SELECT * FROM jobs ORDER BY id").fetchall()
    assert (old["status"], young["status"]) == ("failed", "queued")
    assert old["last_error"].startswith("Azure has refused us since") and reason in old["last_error"]
    assert retries.again(con, ED, [("analysis", old["id"])]) == {"analysis": 1}                       # by hand it gets seven days more
    refused_run(con, fake, reason)
    assert statuses(con) == [("queued", 0)] * 2


def test_the_seven_days_run_on_when_the_reason_changes_and_start_again_with_a_call_that_works(running, fake):
    con = running
    ask(con, 2)
    refused_run(con, fake, "not reachable")
    aged(con, 9, 9)
    refused_since(con, 5)
    refused_run(con, fake, "key rejected")
    assert timedelta(days=5) <= alerts.refused_for(con, "azure") < timedelta(days=5.1)
    refused_since(con, 8)
    fake.create_error = None
    assert jobqueue.work(con, ANSWER, mode="batch", limit=1)["submitted"] == 1
    assert alerts.rejected_keys(con) == {}
    fake.status = "in_progress"
    refused_run(con, fake, "key rejected")
    assert ("queued", 0) in statuses(con) and "failed" not in dict(statuses(con))


@pytest.mark.parametrize("why", ["monthly limit", "pause", "missing key"])
def test_work_that_nobody_refused_is_never_given_up(running, fake, monkeypatch, why):
    con = running
    ask(con)
    refused_run(con, fake, "key rejected")
    aged(con, 30)
    refused_since(con, 30)
    if why == "monthly limit":
        monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 0.0)
        jobqueue.work(con, ANSWER, mode="batch")
        fake.status = "in_progress"
        llm.TASKS[ANSWER]["said"]["rejected"] = "HTTP 401"       # as a poll of an earlier batch would say
        llm.record_access(con, llm.TASKS[ANSWER])
    elif why == "pause":
        config_tables.set_scheduler(con, ED, False)
        refused_run(con, fake, "key rejected")                   # by hand, while paused
        config_tables.set_scheduler(con, ED, True)
        refused_run(con, fake, "key rejected")                   # the days nobody asked don't count
    else:
        monkeypatch.setattr(azure_openai, "client", lambda: None)
        jobqueue.work(con, ANSWER, mode="batch")
    assert statuses(con) == [("queued", 0)]


@pytest.mark.parametrize("why", ["monthly limit", "missing key"])
def test_the_days_work_is_held_on_our_side_are_not_counted(running, fake, monkeypatch, why):
    """One refusal, 20 days held, and another refusal: that is one day of refusals, not twenty."""
    con = running
    ask(con)
    refused_run(con, fake, "key rejected")
    aged(con, 30)
    refused_since(con, 20)
    with monkeypatch.context() as patch:
        if why == "monthly limit":
            patch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 0.0)
        else:
            patch.setattr(azure_openai, "client", lambda: None)
        jobqueue.work(con, ANSWER, mode="batch")
    refused_run(con, fake, "key rejected")
    assert statuses(con) == [("queued", 0)] and alerts.refused_for(con, "azure") < timedelta(days=1)


def test_a_provider_held_on_our_side_starts_only_its_own_days_again(running, fake):
    alerts.key_rejected(running, "oxylabs", "HTTP 401")
    ask(running)
    refused_run(running, fake, "key rejected")
    keys = {p: {**v, "first": ago(9).isoformat(timespec="seconds")} for p, v in alerts.rejected_keys(running).items()}
    alerts._save(running, keys)
    alerts.start_again(running, "azure")
    assert alerts.refused_for(running, "oxylabs").days == 9 and alerts.refused_for(running, "azure").days == 0


def test_our_own_batches_in_line_are_no_refusal(running, fake):
    """Azure has no room while a batch of ours is out: the work waits its turn."""
    con = running
    ask(con, 2)
    fake.status = "in_progress"
    jobqueue.work(con, ANSWER, mode="batch", limit=1)
    aged(con, 30, 30)
    fake.create_error = REFUSALS["no room"]()
    assert jobqueue.work(con, ANSWER, mode="batch")["deferred"] == 1
    assert alerts.rejected_keys(con) == {} and statuses(con) == [("queued", 0), ("waiting", 1)]


def test_a_batch_of_the_other_task_in_line_is_no_refusal(running, fake):
    """The deployment's room is shared: what the other task has there is ours too."""
    con = running
    add_page(con, "https://a.eu/1", LONG, ask(con)[0])
    swept(con, PAGE)
    sent(con, fake, task=PAGE)
    fake.create_error = REFUSALS["no room"]()
    assert jobqueue.work(con, ANSWER, mode="batch")["deferred"] == 1
    assert alerts.rejected_keys(con) == {}


def test_a_batch_refused_after_it_was_taken_is_halved_down_to_one_job(running, fake):
    """Azure takes each batch in and then has no room for it, with nothing else of ours there: it can't go round for
    ever. Once a small one goes through, the next is as large as ever."""
    con = running
    ask(con, 7)
    fake.status = "failed"
    fake.batch_errors = SimpleNamespace(data=[SimpleNamespace(code="token_limit_exceeded", message="x")])
    sizes = lambda: [r[0] for r in con.execute("SELECT n_jobs FROM llm_batches ORDER BY batch_id")]   # noqa: E731

    def run():
        """A run an hour after the one before."""
        con.execute("UPDATE llm_batches SET submitted_at = '2026-01-01T0' || substr(batch_id, 7) || ':00:00+00:00'")
        jobqueue.work(con, ANSWER, mode="batch")
    for expected in ([7], [7, 3], [7, 3, 1]):
        assert alerts.rejected_keys(con) == {}
        run()
        assert sizes() == expected
    run()
    assert alerts.rejected_keys(con)["azure"]["reason"] == alerts.NO_ROOM and sizes() == [7, 3, 1, 1]
    assert {a for _, a in statuses(con)} <= {0, 1}                                          # no attempt used
    fake.status, fake.batch_errors = "completed", None
    run()
    assert sizes() == [7, 3, 1, 1, 6] and alerts.rejected_keys(con) == {}


def test_a_batch_refused_while_another_of_ours_is_open_is_not_halved(running, fake):
    con = running
    ask(con, 4)
    fake.status = "in_progress"
    jobqueue.work(con, ANSWER, mode="batch", limit=2)
    jobs = con.execute("SELECT * FROM jobs WHERE status = 'waiting'").fetchall()
    jobqueue.work(con, ANSWER, mode="batch")                                                # a second one, of the rest
    fake.status = "failed"
    fake.batch_errors = SimpleNamespace(data=[SimpleNamespace(code="token_limit_exceeded", message="x")])
    con.commit()
    refused = jobs[0]["external_id"]
    llm.poll_batch(con, fake, llm.TASKS[ANSWER], refused, jobs)
    assert con.execute("SELECT status FROM llm_batches WHERE batch_id = ?", (refused,)).fetchone()[0] == "failed"
    assert llm.most_after_refusal(con, jobs[0]["model"]) is None


def test_a_batch_that_was_taken_does_not_say_there_is_room(running, fake):
    """Azure takes a batch in and refuses it for its quota later, again and again."""
    con = running
    ask(con)
    fake.status = "failed"
    fake.batch_errors = SimpleNamespace(data=[SimpleNamespace(code="token_limit_exceeded", message="x")])
    for _ in range(3):
        jobqueue.work(con, ANSWER, mode="batch")
    assert alerts.rejected_keys(con)["azure"]["reason"] == alerts.NO_ROOM


def test_a_job_at_azure_is_not_given_up(running, fake):
    con = running
    ask(con, 2)
    fake.status = "in_progress"
    jobqueue.work(con, ANSWER, mode="batch", limit=1)
    aged(con, 9, 9)
    refused_run(con, fake, "key rejected")
    refused_since(con, 8)
    fake.batches.retrieve = lambda batch_id: (_ for _ in ()).throw(REFUSALS["key rejected"]())
    jobqueue.work(con, ANSWER, mode="batch")
    assert sorted(s for s, _ in statuses(con)) == ["failed", "waiting"]


# ---- Every reader counts the same marks -------------------------------------------------------------------------------

@pytest.mark.parametrize("item_type", ["answer", "page"])
def test_the_queue_the_captions_and_the_figures_count_the_same_marks(con, item_type):
    """As many records in each state as its place in the list, each reader asked for every state."""
    con.execute("DELETE FROM analyses")
    builders.analysis(con, "tone", version="v1")
    con.execute("INSERT INTO prompt_analyses (prompt_id, analysis) SELECT id, 'tone' FROM prompts WHERE number = 1")
    run, column, items = builders.collection(con, "2026-11-12"), marks.COLUMN[item_type], {}
    for n, state in enumerate(STATES, 1):
        items[state] = []
        for i in range(n):
            a = add_answer(con, run, 1, f"Orchard Hall, {state} {i}.", engine="chatgpt")
            item = a if item_type == "answer" else add_page(con, f"https://a.eu/{state.replace(' ', '-')}/{i}", LONG, a)
            mark_id = con.execute(f"SELECT id FROM marks WHERE {column} = ?", (item,)).fetchone()[0]
            STATES[state](con, (item_type, item), mark_id)
            items[state].append(item)
    con.commit()
    expected = {state: n for n, state in enumerate(STATES, 1)}
    needed = {s: n for s, n in expected.items() if s != "not needed"}
    f = basis.Filters("oxylabs", "2026-11-12")

    # The captions of the pages, and get_health.
    cov = metrics.coverage(con, f, "tone") if item_type == "answer" else qa.page_coverage(con, f, "tone")
    assert cov["states"] == needed and cov["needed"] == sum(needed.values())
    progress = call(con, "get_health", view="analyses")["progress"]["rows"]
    assert {r["state"]: r["records"] for r in progress if r["items"] == f"{item_type}s"} == expected
    text = common._progress(cov, "the answer")
    said = {"waiting for OK": "2 more wait for an OK on the Pipeline page",
            "declined": f"3 were not analysed: declined on {redo_requests.day(config_tables.now())}"}
    assert all(said.get(s, f"{n} {s}") in text for s, n in needed.items())
    # Data quality and the Pipeline page.
    table = quality.llm_marks(con)
    assert dict(table[table["items"] == item_type + "s"][["state", "records"]].values) == expected
    # The figures.
    assert cov["analysed"] == needed["done"] == qa.analysed(con, f, "tone", item_type)
    assert sorted(r[0] for r in con.execute(f"SELECT {column} FROM current_outputs WHERE {column} IS NOT NULL")) == \
        items["done"]
    # The retries and the queue.
    ids = {r[0]: r[1] for r in con.execute(f"SELECT j.id, m.{column} FROM marks m JOIN jobs j ON j.item_key = "
                                           "CAST(m.id AS TEXT)")}
    assert sorted(ids[j["id"]] for j in retries.failed(con)) == items["failed"]
    assert jobqueue.sweep(con, marks.TASKS[item_type], dry_run=True) == needed["due"]
    assert swept(con, marks.TASKS[item_type]) == sorted(items["due"] + items["under way"])


def test_the_captions_say_what_is_missing_and_why(con, monkeypatch):
    monkeypatch.setattr(common, "naming_text", lambda analysis: "")
    cov = {"answers": 319, "needed": 181, "analysed": 178, "states": {"done": 178, "under way": 2, "failed": 1}, "declined_on": {},
           "other_version": 12, "out_of_step": 0}
    assert common.coverage_caption("x", cov) == (
        "181 answers need this analysis (of 319 answers to non-branded prompts): 178 done, 2 under way, 1 failed. "
        "12 were made with an earlier version.")
    cov = {"needed": 1, "analysed": 1, "states": {"done": 1}, "declined_on": {}, "other_version": 0, "out_of_step": 1}
    assert common.page_coverage_caption("x", cov) == (
        "1 cited page needs this analysis: all done. 1 was made before the page was read as it is now.")


def test_an_analysis_read_in_one_version(con):
    """The Analysis explorer: that version's outputs, whichever count."""
    a = ask(con)[0]
    con.execute("DELETE FROM jobs")
    v1 = analyse.definition(con, "orchard_hall")
    builders.output(con, "orchard_hall", [("", 0, "prominence", 0, "key")], answer_id=a)
    config_tables.save_analysis(con, ED, "orchard_hall", "v2", v1["config"], v1["prompt"] + " ", v1["schema"])
    builders.output(con, "orchard_hall", [("", 0, "prominence", 0, "passing")], answer_id=a, version="v2")
    f = basis.Filters("oxylabs", "2026-11-12")
    read = lambda version: [r["value"] for _, r in qa.distribution(   # noqa: E731
        con, f, "orchard_hall", "", "prominence", version=version).iterrows() if r["k"]]
    assert (read(None), read(v1["version"]), read("v2")) == (["passing"], ["key"], ["passing"])
    marks.pin(con, ED, "orchard_hall", "answer", a, v1["version"])
    assert (read(None), read("v2")) == (["key"], ["passing"])
