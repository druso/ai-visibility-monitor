"""The past made again on request (storage/redo_requests.py, src/past.py, src/redo.py): what a request reads and marks,
what it takes over, and what waits for a yes. On SQLite and Postgres, without a provider or Azure.
docs/llm_analysis.md, "Asking for the past again"."""
import contextlib
import gzip
import hashlib
import json
import sys
import threading
from datetime import datetime, timezone

import builders
import pytest
from conftest import DATABASES, database

import config
import connectors
import export
import jobqueue
import past
import redo
import scraper
import tasks  # noqa: F401  (registers the queue tasks)
import tick
from collection import reading, redirects, replies
from connectors import azure_openai
from extraction import parsers
from figures import basis, metrics, sources
from operations import setup as configuration
from scraping import extract
from storage import config_tables as ct
from storage import export as export_files
from storage import db, false_matches, marks, redo_requests, retries
from tasks import analyse, fetch_page

ED, ENGINE = "tester", "google_ai_mode"
HALL, FERNLEY, MOSS = "Orchard Hall", "Fernley Park", "Mossbank"
SCHEMA = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"],
          "additionalProperties": False}
NEWS, GUIDE = "https://news.example/x", "https://guide.example/y"
GOTO = "https://www.google.com/goto?url=token"
LONG = " A walk among the hedges." * 30
ALL = redo_requests.scope()


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    """Two brands, and one analysis, `mood`, of what names Orchard Hall, on for prompts 1 and 2."""
    monkeypatch.setattr(config, "ENGINES", [ENGINE])
    monkeypatch.setattr(config, "SAMPLES_PER_PROMPT", 2)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", False)
    monkeypatch.setattr(connectors.PROVIDERS["oxylabs"], "authorize", lambda: True)
    monkeypatch.setattr(analyse, "_cache", {})
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        c.execute("DELETE FROM prompt_analyses")
        c.execute("DELETE FROM domain_labels")
        c.execute("DELETE FROM brands")
        c.execute("DELETE FROM analyses")
        brand(c, HALL, "own", [r"orchard hall|\borchard\b"])
        brand(c, FERNLEY, "competitor", ["fernley"])
        version(c, "mood", "v1")
        ct.switch_analysis(c, ED, "mood", [1, 2], True)
        yield c


@pytest.fixture
def azure(monkeypatch):
    """The LLM: every request answered, and kept in `bodies`."""
    fake = builders.FakeAzure(lambda body: {"word": "calm"})
    monkeypatch.setattr(azure_openai, "client", lambda: fake)
    return fake


# ---- What the tests do ------------------------------------------------------------------------------------------------

def brand(con, name, kind, patterns):
    """Save a brand, new or not."""
    known = one(con, "SELECT 1 FROM brands WHERE name = ? AND deleted_at IS NULL", name)
    ct.save_brand(con, ED, name, kind, patterns, old_name=name if known else None)


def version(con, name, v, brand=HALL):
    """A version of an analysis, its current one from now on."""
    ct.save_analysis(con, ED, name, v, {"applies_to": ["answer", "page"], "trigger": {"brands": [brand]},
                                        "message": {t: "{{brands_found}}: {{content}}" for t in ("answer", "page")}},
                     f"Prompt {v}.", SCHEMA)


def raw(text, *pages, key="response_text"):
    return {"results": [{"json": {key: text, "links": [], "citations": [{"text": text, "urls": list(pages)}]}}]}


def receive(con, reply_id, *args, **more):
    """The provider's reply to a question (raw()), read; the id of its answer, if it has one."""
    con.execute("UPDATE replies SET status = 'received', received_at = ?, raw_json = ? WHERE id = ?",
                (ct.now(), gzip.compress(json.dumps(raw(*args, **more)).encode()), reply_id))
    reading.read_received(con)
    replies.end(con)
    con.commit()
    return the_answer(con, reply_id)


def ask(con, text, *pages, prompt=1, collection=None, **more):
    """A new question with its reply; the reply's id."""
    reply_id = builders.reply(con, collection or builders.collection(con), prompt, ENGINE)
    receive(con, reply_id, text, *pages, **more)
    return reply_id


def the_answer(con, reply_id):
    return one(con, "SELECT answer_id FROM replies WHERE id = ?", reply_id)


def one(con, sql, *params):
    row = con.execute(sql, params).fetchone()
    return row and row[0]


def page_of(con, url):
    return one(con, "SELECT id FROM pages WHERE url = ?", url)


def llm(con):
    """The queue's LLM tasks, once; how many analyses ran."""
    n = 0
    for task in marks.TASKS.values():
        jobqueue.sweep(con, task)
        n += jobqueue.work(con, task, mode="sync").get("done", 0)
    return n


def newer(monkeypatch, change=lambda text: text):
    """The parser's next version: it finds the text under `body` too, and reads it as change() gives it."""
    parse, numbers = parsers.oxylabs.parse, parsers.oxylabs.VERSION
    monkeypatch.setitem(numbers, ENGINE, numbers[ENGINE] + 1)

    def reads(engine, reply):
        content = dict(reply["results"][0]["json"])
        content["response_text"] = change(content.get("response_text") or content.pop("body"))
        return parse(engine, {"results": [{"json": content}]})
    monkeypatch.setattr(parsers.oxylabs, "parse", reads)


def requested(con, kind="extraction", about=ALL, **more):
    """A request, and its own work done; its id."""
    id_ = redo_requests.ask(con, ED, kind, about, **more)
    past.work(con, kinds=(kind,), only=id_)
    return id_


def state(con, reply_id, analysis="mood"):
    """(state, the version that counts) of the mark of the reply's answer."""
    row = con.execute("SELECT s.state, s.version FROM mark_states s JOIN replies r ON r.answer_id = s.answer_id "
                      "WHERE r.id = ? AND s.analysis = ?", (reply_id, analysis)).fetchone()
    return row and tuple(row)


def waits(con, request_id):
    return redo_requests.waiting(con, request_id).total()


def named(con, brand):
    """(answers that name the brand, answers) in the figures."""
    return (one(con, "SELECT COUNT(DISTINCT a.answer_id) FROM mentions x JOIN current_answers a ON a.answer_id = "
                     "x.answer_id JOIN brands b ON b.id = x.brand_id WHERE b.name = ?", brand),
            one(con, "SELECT COUNT(*) FROM current_answers WHERE has_answer = 1"))


def counting(con, item, column="answer_id", analysis="mood"):
    """(version, out of step) of the output in the figures; None without one."""
    row = con.execute(f"SELECT version, out_of_step FROM current_outputs WHERE {column} = ? AND analysis = ?",
                      (item, analysis)).fetchone()
    return row and tuple(row)


def everything(con):
    """What a request can write, to compare."""
    return {t: sorted(map(repr, map(tuple, con.execute(f"SELECT * FROM {t}")))) for t in (
        "answers", "sources", "page_texts", "marks", "outputs", "jobs", "answer_light", "source_light", "text_light",
        "mentions", "page_mentions")}


# ---- 1. The run model, from a collection to the past made again -----------------------------------------------------

def test_the_run_model(con, azure, monkeypatch):
    def opened(due, kind="scheduled"):
        got = replies.open_collections(con, ["oxylabs"], kind, due, {1, 2})
        con.commit()
        return [r[0] for r in con.execute("SELECT id FROM replies WHERE collection_id = ? ORDER BY id", (
            next(iter(got)),))] if got else None

    # A collection: its replies, their answers and pages.
    first = opened("2027-01-04T18:00:00+00:00")
    assert len(first) == 4 and opened("2027-01-04T18:00:00+00:00") is None           # one collection per time
    receive(con, first[0], "Orchard Hall is lovely.", "https://orchardhall.example/a", NEWS)
    receive(con, first[1], "Pick from any orchard near Ellerton, or Fernley Park.", NEWS)
    assert receive(con, first[2], "Orchard Hall has gardens; see Mossbank.", GOTO) is None   # waits for its redirect
    collection = one(con, "SELECT MIN(id) FROM collections")
    assert one(con, "SELECT ended_at FROM collections WHERE id = ?", collection) is None
    con.execute("UPDATE reply_redirects SET status = 'resolved', target = ?", (GUIDE,))
    con.commit()
    reading.read_received(con)
    assert the_answer(con, first[2])
    receive(con, first[3], "Orchard Hall, renamed field.", key="body")
    assert one(con, "SELECT status FROM replies WHERE id = ?", first[3]) == "unreadable"      # not "no answer"
    assert one(con, "SELECT ended_at FROM collections WHERE id = ?", collection)
    news = page_of(con, NEWS)
    text = builders.version(con, news, f"Orchard Hall opens a new wing.{LONG}")
    assert one(con, "SELECT COUNT(*) FROM marks WHERE text_id IS NOT NULL") == 1             # one for two citations
    assert (llm(con), llm(con)) == (4, 0) and named(con, HALL) == (3, 3)                     # 3 answers and 1 text

    # A new version is for what comes next.
    version(con, "mood", "v2")
    assert llm(con) == 0
    second = opened("2027-01-11T18:00:00+00:00")
    receive(con, second[0], "Orchard Hall again.", NEWS)
    assert llm(con) == 2                                                                     # and the text cited again
    assert one(con, "SELECT COUNT(*) FROM outputs o JOIN marks m ON m.id = o.mark_id WHERE m.text_id = ?", text) == 2
    assert counting(con, text, "text_id") == ("v2", 0)
    version(con, "mood", "v1")
    assert counting(con, text, "text_id") == ("v1", 0) and llm(con) == 0                     # back: nothing is paid
    version(con, "mood", "v2")
    early = the_answer(con, first[0])
    requested(con, "llm", redo_requests.scope("2027-01-04", "2027-01-04", [1]), analysis="mood")
    assert llm(con) == 2 and counting(con, early) == ("v2", 0)                               # both answers of prompt 1
    marks.pin(con, ED, "mood", "answer", early, "v1")
    assert counting(con, early) == ("v1", 0)

    # The next collection closes the one before.
    third = opened("2027-01-18T18:00:00+00:00")
    assert one(con, "SELECT COUNT(*) FROM replies WHERE collection_id = (SELECT collection_id FROM replies WHERE id = ?)"
                    " AND status = 'failed'", second[0]) == 3
    assert one(con, "SELECT COUNT(*) FROM collections WHERE ended_at IS NULL") == 1

    # Brands edited: the past follows on request only.
    brand(con, HALL, "own", ["orchard hall"])
    brand(con, MOSS, "competitor", ["mossbank"])
    assert named(con, HALL) == (4, 4)
    outputs = one(con, "SELECT COUNT(*) FROM outputs")
    requested(con, "light")
    assert named(con, HALL) == (3, 4) and named(con, MOSS) == (1, 4)
    other, moss = the_answer(con, first[1]), the_answer(con, first[2])
    assert counting(con, other) is None and one(con, "SELECT COUNT(*) FROM outputs") == outputs   # kept, not counted
    assert counting(con, moss) == ("v1", 1) and llm(con) == 0                       # out of step, not made again
    requested(con, "llm", redo_requests.scope(prompts=[2]), analysis="mood", version="v1")
    assert llm(con) == 1 and counting(con, moss) == ("v1", 0)                       # until asked for
    brand(con, HALL, "own", [r"orchard hall|\borchard\b"])
    requested(con, "light")
    assert llm(con) == 0 and counting(con, other) == ("v2", 0)                      # needed again: its output counts

    # LLM work that a light analysis brings waits.
    version(con, "rivals", "r1", FERNLEY)
    ct.switch_analysis(con, ED, "rivals", [1, 2], True)
    assert llm(con) == 0
    brand(con, FERNLEY, "competitor", ["fernley", "gardens"])
    asked = requested(con, "light")
    assert waits(con, asked) == 2 and llm(con) == 0
    redo_requests.approve(con, ED, asked, 2)
    assert llm(con) == 2

    # The replies read again by a newer parser, the unreadable one too.
    newer(monkeypatch)
    brand(con, MOSS, "competitor", ["mossbank", "lovely"])
    requested(con, "light")
    assert counting(con, early)[1] == 1
    spent = len(azure.bodies)
    asked = requested(con)
    assert not one(con, "SELECT COUNT(*) FROM replies WHERE status = 'unreadable'")
    assert (one(con, "SELECT COUNT(*) FROM answers"), one(con, "SELECT COUNT(*) FROM current_answers")) == (9, 5)
    assert llm(con) == 0 and waits(con, asked) == 1
    redo_requests.approve(con, ED, asked)
    assert llm(con) == 1 and len(azure.bodies) == spent + 1 and state(con, first[3]) == ("done", "v2")
    assert counting(con, the_answer(con, first[0])) == ("v1", 1)     # set by hand and out of step, as before
    assert counting(con, the_answer(con, second[0])) == ("v2", 0)    # the same text: its output

    # A confirmed false match, a prompt switched off, a deleted brand.
    false_matches.confirm(con, ED, "answer", the_answer(con, first[1]), HALL)
    assert named(con, HALL) == (4, 5)
    brand(con, FERNLEY, "competitor", ["fernley"])
    newer(monkeypatch)
    requested(con, "light")
    requested(con)
    assert named(con, HALL) == (4, 5)
    con.execute("UPDATE prompts SET active = 0 WHERE number = 2")
    before = named(con, MOSS)
    ct.delete_brand(con, ED, MOSS)
    assert named(con, HALL) == (4, 5) and named(con, MOSS) == before and before[0]
    requested(con, "light")
    assert named(con, MOSS) == (0, 5)

    # A page with another text: earlier citations keep theirs.
    source = one(con, "SELECT MAX(s.id) FROM sources s WHERE s.page_id = ?", news)
    later = builders.version(con, news, f"Orchard Hall closes its wing.{LONG}")
    requested(con, "light")
    receive(con, third[0], "Orchard Hall.", NEWS)
    assert one(con, "SELECT text_id FROM source_light WHERE source_id = ?", source) == text
    assert one(con, "SELECT text_id FROM source_light ORDER BY source_id DESC LIMIT 1") == later
    assert opened("2027-01-18T18:00:00+00:00", "manual")

    # A failed analysis says why.
    azure.reply = lambda body: {"word": 3}
    for _ in range(config.TASKS["analyse_answer"].get("max_attempts", 3) + 1):
        llm(con)
        con.execute("UPDATE jobs SET run_after = NULL")
    row = con.execute("SELECT state, reason FROM mark_states WHERE answer_id = ?", (the_answer(con, third[0]),)).fetchone()
    assert row["state"] == "failed" and "is not of type 'string'" in row["reason"]


# ---- 2. Stopped and asked twice ----------------------------------------------------------------------------------------

class Killed(BaseException):
    pass


def stale_past(con, monkeypatch):
    """Five answers and three page texts that today's parsers, rules and settings read otherwise."""
    for i in range(3):
        page = builders.page(con, f"https://page{i}.example/a")
        builders.version(con, page, f"Orchard Hall {i}.{LONG}", final_url=f"https://page{i}.example/a",
                                      html_gz=gzip.compress(b"<html></html>"))
    for i in range(5):
        ask(con, f"{HALL}, number {i}.", f"https://page{i % 3}.example/a")
    llm(con)
    newer(monkeypatch, lambda text: text + " Read by a newer parser.")
    monkeypatch.setattr(extract, "VERSION", "newer")
    monkeypatch.setattr(extract, "extract", lambda body, url: {
        "content_hash": f"new {url}", "title": "T", "description": None, "site_name": None, "lang": "en",
        "published": None, "modified": None, "word_count": 200, "text_md": f"Orchard Hall, {url}.{LONG}", "links": []})
    brand(con, MOSS, "competitor", ["number"])
    con.commit()


@pytest.mark.parametrize("kind", ["extraction", "light"])
def test_a_request_killed_halfway_goes_on_where_it_was(con, azure, monkeypatch, kind):
    """In every step, as a batch ends: what is written stays, once, and the next tick does the rest."""
    stale_past(con, monkeypatch)
    monkeypatch.setattr(past, "BATCH", dict.fromkeys(past.BATCH, 2))
    id_ = redo_requests.ask(con, ED, kind, ALL)
    advance, called, kills = redo_requests.advance, [], 0

    def killed(*args):
        called.append(1)
        if len(called) == 2:
            raise Killed
        advance(*args)
    past.work(con, until=0)                                            # no time left: nothing is done or lost
    assert redo_requests.get(con, id_)["last_id"] == 0
    monkeypatch.setattr(redo_requests, "advance", killed)
    while redo_requests.get(con, id_)["step"]:
        called.clear()
        try:
            past.work(con)
        except Killed:
            con.rollback()
            kills += 1
    assert kills >= 3
    counts = redo_requests.get(con, id_)["counts"]
    if kind == "extraction":
        assert (counts["read"], counts["pages read"]) == (5, 3) and one(con, "SELECT COUNT(*) FROM answers") == 10
        assert one(con, "SELECT COUNT(*) FROM page_texts WHERE replaced_by IS NULL") == 3
        assert one(con, "SELECT COUNT(*) FROM source_light l JOIN page_texts v ON v.id = l.text_id "
                        "WHERE v.replaced_by IS NOT NULL") == 0
    else:
        assert counts["answers read"] == 5 and named(con, MOSS) == (5, 5)
    assert one(con, "SELECT COUNT(*) FROM marks") == one(
        con, "SELECT COUNT(*) FROM (SELECT DISTINCT analysis, answer_id, text_id FROM marks) x")


def test_a_request_goes_on_after_the_last_record_it_tried_also_one_it_cannot_read(con, azure, monkeypatch):
    """An unreadable reply stays as it was, so only the last id kept says that it was tried."""
    ids = [ask(con, f"The glasshouse, {i}.") for i in range(3)]
    newer(monkeypatch)
    con.execute("UPDATE replies SET raw_json = ? WHERE id = ?", (gzip.compress(b"{}"), ids[0]))
    asked, tried, read = redo_requests.ask(con, ED, "extraction", ALL), [], reading.read
    con.commit()
    monkeypatch.setattr(past, "BATCH", dict.fromkeys(past.BATCH, 1))

    def killed(con, r, *args, **more):
        tried.append(r["id"])
        if len(tried) == 2:
            raise Killed
        return read(con, r, *args, **more)
    monkeypatch.setattr(reading, "read", killed)
    with pytest.raises(Killed):
        past.work(con)
    con.rollback()
    past.work(con)
    assert tried == [ids[0], ids[1], ids[1], ids[2]] and redo_requests.get(con, asked)["done_at"]


@pytest.mark.parametrize("kind", ["extraction", "light", "llm"])
def test_asking_twice_does_nothing_twice(con, azure, monkeypatch, kind):
    stale_past(con, monkeypatch)
    version(con, "mood", "v2")
    more = {"analysis": "mood"} if kind == "llm" else {}
    requested(con, kind, **more)
    before = everything(con)
    again = requested(con, kind, **more)
    assert everything(con) == before
    row = redo_requests.get(con, again)
    assert row["done_at"] and not row["counts"] and not waits(con, again)


def test_an_llm_request_killed_as_it_marks_leaves_nothing_and_is_done_by_the_next_tick(con, azure, monkeypatch):
    reply_id = ask(con, f"{HALL}.")
    llm(con)
    version(con, "mood", "v2")
    id_ = redo_requests.ask(con, ED, "llm", ALL, "mood", agreed=1)
    before = everything(con)
    with monkeypatch.context() as mp:
        mp.setattr(marks, "requeue", lambda *a: (_ for _ in ()).throw(Killed()))
        with pytest.raises(Killed):
            past.work(con, kinds=("llm",))
    con.rollback()
    assert everything(con) == before and redo_requests.get(con, id_)["step"] == "marks"
    past.work(con, kinds=("llm",))
    assert state(con, reply_id)[0] == "due" and llm(con) == 1 and state(con, reply_id) == ("done", "v2")


def test_the_time_of_a_tick_ends_a_request_between_two_batches(con, azure, monkeypatch):
    stale_past(con, monkeypatch)
    monkeypatch.setattr(past, "BATCH", dict.fromkeys(past.BATCH, 2))
    id_ = redo_requests.ask(con, ED, "light", ALL)
    clock = iter(range(100))
    monkeypatch.setattr(past.time, "time", lambda: next(clock))   # work() looks once, then run() before each batch
    past.work(con, until=2)
    r = redo_requests.get(con, id_)
    assert (r["step"], r["counts"]["answers read"]) == ("answers", 2)
    past.work(con)
    assert redo_requests.get(con, id_)["counts"]["answers read"] == 5


def test_a_no_stops_a_request_at_work(con, azure, monkeypatch):
    """What it made stays."""
    stale_past(con, monkeypatch)
    monkeypatch.setattr(past, "BATCH", dict.fromkeys(past.BATCH, 2))
    id_ = redo_requests.ask(con, ED, "light", ALL)
    advance = redo_requests.advance

    def then_no(con, *args):
        advance(con, *args)
        con.commit()
        redo_requests.decline(con, ED, id_)
    monkeypatch.setattr(redo_requests, "advance", then_no)
    past.work(con)
    assert redo_requests.get(con, id_)["counts"]["answers read"] == 2 and named(con, MOSS)[0] == 2
    assert redo_requests.last_done(con)[0]["state"].startswith("declined on")


@pytest.mark.parametrize("kind", ["extraction", "light"])
def test_a_record_that_raises_is_counted_and_holds_up_nobody(con, azure, monkeypatch, kind, capsys):
    """Neither the others of its batch nor the next request; the tick ends as an error, once."""
    replies_ = [ask(con, f"{HALL}, {i}.") for i in range(3)]
    llm(con)
    bad = replies_[1] if kind == "extraction" else the_answer(con, replies_[1])
    version(con, "mood", "v2")
    brand(con, MOSS, "competitor", ["hall"])
    if kind == "extraction":
        newer(monkeypatch)
    module, name = (reading, "read_again") if kind == "extraction" else (past.light, "answers")
    real = getattr(module, name)

    def raises(con, records, *args, **more):
        out = real(con, records, *args, **more)
        if bad in [x if isinstance(x, int) else x["id"] for x in records]:
            con.execute("INSERT INTO no_such_table VALUES (1)")
        return out
    monkeypatch.setattr(module, name, raises)
    first, paid = redo_requests.ask(con, ED, kind, ALL), redo_requests.ask(con, ED, "llm", ALL, "mood")
    had = the_answer(con, replies_[1])
    monkeypatch.setattr(tick, "FAILED", [])
    lines = tick.work_past(con, None, redo_requests.KINDS)
    assert tick.FAILED == ["requests"] and "met an error 1" in lines[0] and "Traceback" in capsys.readouterr().err
    r = redo_requests.get(con, first)
    assert r["counts"]["met an error"] == 1 and r["counts"]["read" if kind == "extraction" else "answers read"] == 2
    assert r["done_at"] and redo_requests.get(con, paid)["step"] is None
    assert the_answer(con, replies_[1]) == had and named(con, MOSS) == (2, 3)
    tick.FAILED.clear()
    tick.work_past(con, None, redo_requests.KINDS)
    assert tick.FAILED == []


def test_a_request_that_raises_leaves_the_next_ones_their_turn_and_a_lost_connection_is_no_records_error(
        con, azure, monkeypatch):
    ask(con, f"{HALL}.")
    brand(con, MOSS, "competitor", ["hall"])
    broken, fine = redo_requests.ask(con, ED, "extraction", ALL), redo_requests.ask(con, ED, "light", ALL)
    monkeypatch.setattr(reading, "stale", lambda *a: con.execute("SELECT no_such_column FROM replies"))
    lines, errors = past.work(con)
    assert errors == 1 and "ERROR" in lines[0]
    assert redo_requests.get(con, broken)["step"] == "replies" and redo_requests.get(con, fine)["done_at"]
    again = redo_requests.ask(con, ED, "light", ALL)
    brand(con, MOSS, "competitor", ["hall|orchard"])

    def lost(*args, **more):
        raise db.TransactionLost("the connection dropped")
    monkeypatch.setattr(past.light, "answers", lost)
    with pytest.raises(db.TransactionLost):
        past.work(con)
    con.rollback()
    r = redo_requests.get(con, again)
    assert (r["step"], r["last_id"], dict(r["counts"])) == ("answers", 0, {})


# ---- 3. A reply read again -----------------------------------------------------------------------------------------------

def test_the_same_text_takes_over_every_output_and_another_one_waits(con, azure, monkeypatch):
    """The version wanted and the one set by hand stay in both cases."""
    same, changed, stepped, failed = (ask(con, f"{HALL}, {word}.") for word in ("kept", "changed", "mossy", "refused"))
    llm(con)
    version(con, "mood", "v2")
    requested(con, "llm", analysis="mood")
    llm(con)
    for reply_id in (same, changed):
        marks.pin(con, ED, "mood", "answer", the_answer(con, reply_id), "v1")
    brand(con, MOSS, "competitor", ["mossy"])
    con.execute("UPDATE jobs SET status = 'failed', last_error = 'why' WHERE version = 'v2' AND item_key = "
                "(SELECT CAST(id AS TEXT) FROM marks WHERE answer_id = ?)", (the_answer(con, failed),))
    con.execute("DELETE FROM outputs WHERE version = 'v2' AND mark_id = (SELECT id FROM marks WHERE answer_id = ?)",
                (the_answer(con, failed),))
    con.commit()
    requested(con, "light")
    assert counting(con, the_answer(con, stepped)) == ("v2", 1)
    version(con, "mood", "v3")                                       # nothing past wants it
    before, sent = {r: the_answer(con, r) for r in (same, changed, stepped, failed)}, len(azure.bodies)
    had = {r: [tuple(o) for o in con.execute("SELECT o.id, o.version, o.out_of_step FROM outputs o JOIN marks m ON m.id "
                                             "= o.mark_id WHERE m.answer_id = ? ORDER BY o.id", (a,))]
           for r, a in before.items()}
    newer(monkeypatch, lambda text: text.replace("changed", "changed since"))
    asked = requested(con)
    now = {r: the_answer(con, r) for r in before}
    assert not set(now.values()) & set(before.values())
    for r in (same, stepped, failed):
        assert [tuple(o) for o in con.execute("SELECT o.id, o.version, o.out_of_step FROM outputs o JOIN marks m ON "
                                              "m.id = o.mark_id WHERE m.answer_id = ? ORDER BY o.id", (now[r],))] == had[r]
    assert counting(con, now[same]) == ("v1", 0) and counting(con, now[stepped]) == ("v2", 1)
    assert state(con, failed)[0] == "failed"                         # still the same failure, not a new analysis
    row = con.execute("SELECT * FROM marks WHERE answer_id = ?", (now[changed],)).fetchone()
    assert (row["wanted_version"], row["pinned_version"], row["waits"], row["request_id"]) == ("v2", "v1", 1, asked)
    assert counting(con, now[changed]) is None and counting(con, before[changed]) is None
    assert llm(con) == 0 and len(azure.bodies) == sent and waits(con, asked) == 1
    redo_requests.approve(con, ED, asked, 1)
    assert llm(con) == 1 and counting(con, now[changed]) == ("v2", 0)
    counted = [r[0] for r in con.execute("SELECT answer_id FROM current_outputs WHERE answer_id IS NOT NULL")]
    assert sorted(counted) == sorted([now[same], now[changed], now[stepped], now[failed]])   # each reply once


def test_a_text_under_way_when_its_reply_is_read_again_is_paid_once(con, azure, monkeypatch):
    reply_id = ask(con, f"{HALL}.")
    jobqueue.sweep(con, "analyse_answer")
    azure.status = "in_progress"
    assert jobqueue.work(con, "analyse_answer", mode="batch")["submitted"] == 1
    newer(monkeypatch)
    asked = requested(con)
    assert waits(con, asked) == 0 and state(con, reply_id)[0] == "under way"
    azure.status = "completed"
    assert jobqueue.work(con, "analyse_answer", mode="batch")["done"] == 1
    assert state(con, reply_id) == ("done", "v1") and llm(con) == 0


# ---- 4. Readable or not --------------------------------------------------------------------------------------------------

def test_what_becomes_readable_waits_for_a_yes_and_what_no_longer_is_keeps_its_answer(con, azure, monkeypatch):
    lost, found = ask(con, f"{HALL}, lost."), ask(con, f"{HALL}, found.", key="body")
    assert llm(con) == 1 and the_answer(con, found) is None
    kept = the_answer(con, lost)

    def change(text):
        return "" if "lost" in text else text
    newer(monkeypatch, change)
    asked = requested(con)
    assert dict(redo_requests.get(con, asked)["counts"]) == {
        "read": 1, "kept their answer (not readable any more)": 1}
    assert the_answer(con, lost) == kept and state(con, lost) == ("done", "v1")
    assert one(con, "SELECT request_id FROM answers WHERE id = ?", the_answer(con, found)) == asked
    assert state(con, found) == ("waiting for OK", None) and llm(con) == 0
    redo_requests.approve(con, ED, asked)
    assert llm(con) == 1 and state(con, found) == ("done", "v1")


# ---- 5. Pages of an answer read again ---------------------------------------------------------------------------------

def test_a_page_only_an_answer_read_again_cites_waits_for_the_same_yes(con, azure, monkeypatch):
    """One that a new collection cites too doesn't; nor, from then on, one that another answer of the same collection
    cites."""
    LATE = "https://late.example/z"
    reply_id = ask(con, "No brand here.", key="body")
    raw_reply = raw("No brand here.", NEWS, GUIDE, LATE, key="body")
    con.execute("UPDATE replies SET raw_json = ? WHERE id = ?", (gzip.compress(json.dumps(raw_reply).encode()), reply_id))
    newer(monkeypatch)
    asked = requested(con)
    assert redo_requests.get(con, asked)["done_at"]                   # nothing waits yet
    ask(con, "No brand here either.", GUIDE)
    texts = {url: builders.version(con, page_of(con, url), f"{HALL}, {url}.{LONG}") for url in (NEWS, GUIDE, LATE)}
    con.commit()
    states = dict(con.execute("SELECT text_id, state FROM mark_states").fetchall())
    assert states == {texts[NEWS]: "waiting for OK", texts[GUIDE]: "due", texts[LATE]: "waiting for OK"}
    assert llm(con) == 1
    ask(con, "No brand here at all.", LATE, collection=one(con, "SELECT collection_id FROM replies WHERE id = ?", reply_id))
    assert llm(con) == 1
    (shown,) = redo_requests.open_requests(con)                       # it is back on the list
    assert (shown["id"], shown["state"], shown["waits"]) == (asked, "waiting for OK", 1)
    redo_requests.approve(con, ED, asked, 1)
    assert llm(con) == 1
    redo_requests.close(con)
    assert redo_requests.open_requests(con) == []


def page_with(con, text, prompt=1):
    """A cited page with a stored page behind its text; (page id, text id)."""
    ask(con, "No brand here.", NEWS, prompt=prompt)
    page_id = page_of(con, NEWS)
    return page_id, builders.version(con, page_id, text, final_url=NEWS, html_gz=gzip.compress(b"<html></html>"))


def reads_pages_as(monkeypatch, text, rules):
    monkeypatch.setattr(extract, "VERSION", rules)
    monkeypatch.setattr(extract, "extract", lambda body, url: extracted(text))


def extracted(text):
    return {"content_hash": hashlib.sha256(text.encode()).hexdigest(), "title": "T", "description": None,
            "site_name": None, "lang": "en", "published": None, "modified": None, "word_count": len(text.split()),
            "text_md": text, "links": []}


def test_a_page_read_again_keeps_its_confirmed_false_matches(con, azure, monkeypatch):
    page_id, old = page_with(con, f"{HALL} and Fernley.{LONG}")
    false_matches.confirm(con, ED, "page", old, FERNLEY)
    reads_pages_as(monkeypatch, f"{HALL} and Fernley, read better.{LONG}", "newer")
    requested(con)
    new = builders.current(con, page_id)
    assert new != old and [r[0] for r in con.execute(
        "SELECT b.name FROM page_mentions m JOIN brands b ON b.id = m.brand_id WHERE m.text_id = ?", (new,))] == [HALL]


def test_a_version_set_by_hand_follows_to_a_text_that_has_a_mark_already(con, azure, monkeypatch):
    better = f"{HALL}, read better.{LONG}"
    page_id, other = page_with(con, better)
    old = builders.version(con, page_id, f"{HALL}.{LONG}", final_url=NEWS, html_gz=gzip.compress(b"<html></html>"))
    ask(con, "No brand here either.", NEWS)
    con.execute("UPDATE page_texts SET html_gz = NULL WHERE id = ?", (other,))
    assert llm(con) == 2
    marks.pin(con, ED, "mood", "page", old, "v1")
    reads_pages_as(monkeypatch, better, "newer")
    requested(con)
    assert builders.current(con, page_id) == other
    assert [tuple(r) for r in con.execute("SELECT text_id, needed, pinned_version FROM marks ORDER BY text_id")] == [
        (other, 1, "v1"), (old, 0, "v1")]


@pytest.mark.parametrize("by", ["newer rules", "a fetch"])
def test_going_back_to_an_earlier_text_of_a_page_makes_it_count_again(con, azure, monkeypatch, by):
    first, second = f"{HALL}.{LONG}", f"{HALL}, read better.{LONG}"
    page_id, old = page_with(con, first)
    reads_pages_as(monkeypatch, second, "newer")
    requested(con)
    new = builders.current(con, page_id)
    assert one(con, "SELECT replaced_by FROM page_texts WHERE id = ?", old) == new
    if by == "a fetch":
        fetch_page.store(con, con.execute("SELECT * FROM pages WHERE id = ?", (page_id,)).fetchone(), {
            "status": "ok", "final_url": NEWS, "extracted": extracted(first), "body": b"<html></html>",
            "route": "direct", "http_status": 200, "location": None, "tried": ["direct"], "error": None})
        con.commit()
    else:
        reads_pages_as(monkeypatch, first, "newest")
        requested(con)
    assert builders.current(con, page_id) == old
    assert one(con, "SELECT replaced_by FROM page_texts WHERE id = ?", old) is None


def test_a_replaced_reading_is_not_another_version_of_its_page(con, azure, monkeypatch, capsys):
    page_id, _ = page_with(con, f"{HALL}.{LONG}")
    reads_pages_as(monkeypatch, f"{HALL}, read better.{LONG}", "newer")
    requested(con)
    new = builders.current(con, page_id)
    scraper.print_status(con)
    scraper.print_versions(con, NEWS)
    out = capsys.readouterr().out
    assert "1 versions of 1 pages" in out and out.count("Version ") == 1 and f"Version {new} (current)" in out
    f = basis.Filters("oxylabs", builders.DATE)
    assert [v["id"] for v in sources.page_context(con, f, new)["versions"]] == [new]
    assert dict(configuration.brands(con).set_index("name")["pages"])[HALL] == 1


# ---- 6. Yes, no, or neither ---------------------------------------------------------------------------------------------

def brings_work(con, monkeypatch, n=2):
    """A light request that brings n LLM analyses; (its id, the replies)."""
    asked = [ask(con, f"The glasshouse, {i}.") for i in range(n)]
    brand(con, HALL, "own", ["glasshouse"])
    return requested(con, "light"), asked


def test_neither_yes_nor_no_stays_open_with_its_number(con, azure, monkeypatch):
    id_, asked = brings_work(con, monkeypatch)
    for _ in range(3):
        tick.work_past(con, None, past.FREE)
        redo_requests.close(con)
        assert llm(con) == 0
    (shown,) = redo_requests.open_requests(con)
    assert (shown["state"], shown["waits"], shown["answerable"]) == ("waiting for OK", 2, True)
    with pytest.raises(ct.ConfigError, match="about 2 LLM analyses now, not 1"):
        redo_requests.approve(con, ED, id_, 1)
    assert llm(con) == 0


def test_a_yes_runs_them_and_the_request_ends(con, azure, monkeypatch):
    id_, asked = brings_work(con, monkeypatch)
    assert redo_requests.approve(con, ED, id_, 2) == 2
    assert {state(con, r)[0] for r in asked} == {"due"} and llm(con) == 2
    redo_requests.close(con)
    assert redo_requests.open_requests(con) == [] and redo_requests.last_done(con)[0]["did"].endswith(
        "2 LLM analyses done")


def test_a_no_is_kept_and_a_later_request_takes_the_marks_over(con, azure, monkeypatch):
    id_, asked = brings_work(con, monkeypatch)
    assert redo_requests.decline(con, ED, id_) == 2
    assert {state(con, r)[0] for r in asked} == {"declined"} and llm(con) == 0
    assert one(con, "SELECT COUNT(DISTINCT declined_at) FROM mark_states WHERE state = 'declined'") == 1
    with pytest.raises(ct.ConfigError, match="was declined"):
        redo_requests.approve(con, ED, id_)
    with pytest.raises(ct.ConfigError, match="nothing left to decline"):
        redo_requests.decline(con, ED, id_)
    requested(con, "light")                                            # nothing new: still declined
    assert {state(con, r)[0] for r in asked} == {"declined"}
    assert redo_requests.llm_preview(con, "mood", "v1", ALL)["records"] == 2
    requested(con, "llm", analysis="mood")
    assert {state(con, r)[0] for r in asked} == {"due"} and llm(con) == 2


def test_a_no_while_the_tick_marks_is_a_no(con, azure, monkeypatch):
    """It comes after the request was read and its records were worked out."""
    reply_id = ask(con, f"{HALL}.")
    llm(con)
    version(con, "mood", "v2")
    id_ = redo_requests.ask(con, ED, "llm", ALL, "mood", agreed=1)
    con.commit()
    due = redo_requests.llm_due

    def then_no(con, *args):
        out = due(con, *args)
        con.commit()
        with contextlib.closing(db.connect()) as other:
            redo_requests.decline(other, ED, id_)
        return out
    monkeypatch.setattr(redo_requests, "llm_due", then_no)
    past.work(con, kinds=("llm",))
    assert llm(con) == 0 and state(con, reply_id) == ("done", "v1")
    assert redo_requests.last_done(con)[0]["state"].startswith("declined on")


def test_a_yes_and_a_no_at_the_same_time_are_one_after_the_other(con, azure, monkeypatch):
    id_, asked = brings_work(con, monkeypatch)
    con.commit()
    said, estimate = [], redo_requests.estimate

    def no():
        with contextlib.closing(db.connect()) as other:
            try:
                redo_requests.decline(other, ED, id_)
            except ct.ConfigError as e:
                said.append(str(e))

    def meanwhile(*args):
        monkeypatch.setattr(redo_requests, "estimate", estimate)
        thread.start()
        thread.join(1)
        assert thread.is_alive()   # it waits for the yes
        return estimate(*args)
    thread = threading.Thread(target=no)
    monkeypatch.setattr(redo_requests, "estimate", meanwhile)
    assert redo_requests.approve(con, ED, id_, 2) == 2
    thread.join(20)
    assert "nothing left to decline" in said[0] and redo_requests.get(con, id_)["declined_at"] is None
    assert llm(con) == 2


def test_a_request_is_open_while_its_analyses_are_due_or_under_way(con, azure, monkeypatch):
    id_, _ = brings_work(con, monkeypatch)
    redo_requests.approve(con, ED, id_)
    redo_requests.close(con)
    assert not redo_requests.get(con, id_)["done_at"]                  # due
    jobqueue.sweep(con, "analyse_answer")
    redo_requests.close(con)
    assert not redo_requests.get(con, id_)["done_at"]                  # under way
    assert llm(con) == 2
    redo_requests.close(con)
    assert redo_requests.get(con, id_)["done_at"]


def test_a_yes_to_another_number_or_a_higher_cost_than_shown_is_refused(con, azure, monkeypatch):
    id_, _ = brings_work(con, monkeypatch)
    monkeypatch.setattr(redo_requests, "estimate", lambda con, numbers: (2.5, False))
    for shown in (2, 0):
        with pytest.raises(ct.ConfigError, match=r"cost is \$2.50 now"):
            redo_requests.approve(con, ED, id_, 2, shown)
    assert waits(con, id_) == 2
    for shown, now in ((2.5, None), (1, 1.2)):
        assert redo_requests.dearer(shown, now)
    for shown, now in ((None, 3), (None, None), (3, 2.5), (2.5, 2.501)):
        assert not redo_requests.dearer(shown, now)
    assert redo_requests.approve(con, ED, id_, 2, 3) == 2


def test_the_captions_say_who_waits_and_who_was_declined(con, azure, monkeypatch):
    from dashboard.views import common
    monkeypatch.setattr(common, "naming_text", lambda analysis: "")
    id_, _ = brings_work(con, monkeypatch)
    f = basis.Filters("oxylabs", builders.DATE)

    def caption():
        return common.coverage_caption("mood", metrics.coverage(con, f, "mood"))
    assert "2 more wait for an OK on the Pipeline page." in caption()
    redo_requests.decline(con, ED, id_)
    assert f"2 were not analysed: declined on {redo_requests.day(ct.now())}." in caption()


# ---- 7. New collections first, within the month's limit --------------------------------------------------------------

def test_new_records_are_analysed_before_a_requests_and_the_limit_stops_both(con, azure, monkeypatch):
    id_, past_ones = brings_work(con, monkeypatch)
    redo_requests.approve(con, ED, id_)
    jobqueue.sweep(con, "analyse_answer")                              # queued before the new ones arrive
    new = [ask(con, f"The glasshouse, new {i}.") for i in range(2)]
    jobqueue.sweep(con, "analyse_answer")
    jobqueue.work(con, "analyse_answer", mode="sync", limit=2, workers=1)
    assert [state(con, r)[0] for r in (*new, *past_ones)] == ["done", "done", "under way", "under way"]
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 1e-9)
    ask(con, "The glasshouse, last.")
    assert llm(con) == 0
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", None)
    assert llm(con) == 3


# ---- 8. The preview ----------------------------------------------------------------------------------------------------

def test_the_number_shown_is_what_runs(con, azure, monkeypatch):
    """Of every reason, for answers and page texts, at the price of the version before."""
    one_day = builders.collection(con)
    old = ask(con, f"{HALL}, old.", NEWS, collection=one_day)
    builders.version(con, page_of(con, NEWS), f"{HALL} opens.{LONG}")
    llm(con)
    version(con, "mood", "v2")
    done, stepped, failed = (ask(con, f"{HALL}, {w}.", collection=one_day, prompt=2) for w in ("done", "mossy", "bad"))
    under_way = ask(con, "The orchard.", collection=one_day)
    azure.reply = lambda body: {"word": 3 if "bad" in str(body) else "calm"}
    for _ in range(5):
        llm(con)
        con.execute("UPDATE jobs SET run_after = NULL")
    azure.reply = lambda body: {"word": "calm"}
    brand(con, MOSS, "competitor", ["mossy"])
    never = ask(con, f"{HALL}, prompt 3.", prompt=3, collection=one_day)
    requested(con, "light")
    ct.switch_analysis(con, ED, "mood", [3], True)
    con.execute("UPDATE jobs SET status = 'waiting' WHERE item_key = (SELECT CAST(id AS TEXT) FROM marks "
                "WHERE answer_id = ?)", (the_answer(con, under_way),))
    con.commit()
    shown = redo_requests.llm_preview(con, "mood", "v2", ALL)
    assert shown["reasons"] == {"never analysed": 1, "earlier version": 2, "failed": 1, "out of step": 1}
    assert shown["records"] == 5 and shown["about"]
    answer, text = (one(con, f"SELECT AVG(cost) FROM jobs WHERE status = 'done' AND version = '{v}' AND task = ?", task)
                    for v, task in (("v2", "analyse_answer"), ("v1", "analyse_page")))   # v2 never read a page
    assert answer and shown["cost"] == pytest.approx(4 * answer + text)
    id_ = redo_requests.ask(con, ED, "llm", ALL, "mood", agreed=5)
    past.work(con, kinds=("llm",))
    sent = len(azure.bodies)
    assert llm(con) == 5 and len(azure.bodies) == sent + 5
    assert {state(con, r) for r in (old, stepped, failed, never, done)} == {("done", "v2")}
    assert redo_requests.llm_preview(con, "mood", "v2", ALL)["records"] == 0
    assert redo_requests.get(con, id_)["agreed"] == 5


def test_more_than_was_agreed_to_is_asked_again(con, azure):
    ask(con, f"{HALL}, first.")
    llm(con)
    version(con, "mood", "v2")
    with pytest.raises(ct.ConfigError, match="about 1 LLM analysis now, not 7"):
        redo_requests.ask(con, ED, "llm", ALL, "mood", agreed=7)
    id_ = redo_requests.ask(con, ED, "llm", ALL, "mood", agreed=1)
    reply_id = builders.reply(con, builders.collection(con), 1, ENGINE)
    a = builders.read(con, reply_id, f"{HALL}, second.")               # one more of the past since
    con.execute("UPDATE marks SET wanted_version = 'v1' WHERE answer_id = ?", (a,))
    con.commit()
    past.work(con, kinds=("llm",))
    assert llm(con) == 1                                               # the new record's own, in v1: not the request's
    (shown,) = redo_requests.open_requests(con)
    assert (shown["id"], shown["state"], shown["waits"]) == (id_, "waiting for OK", 2)
    redo_requests.approve(con, ED, id_, 2)
    past.work(con, kinds=("llm",))
    assert llm(con) == 2


def test_an_estimate_uses_the_version_before_and_says_so_and_a_model_without_a_price_is_unknown(con, azure, monkeypatch):
    ask(con, f"{HALL}, here.")
    ask(con, f"{HALL}, there.")
    llm(con)
    average = one(con, "SELECT AVG(cost) FROM jobs WHERE status = 'done'")
    version(con, "mood", "v2")
    shown = redo_requests.llm_preview(con, "mood", "v2", ALL)
    assert shown["cost"] == pytest.approx(2 * average) and shown["about"] and average
    assert redo_requests.money(4.1, True) == "about $4.10" and redo_requests.money(None) == "unknown"
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 10)
    assert redo_requests.llm_preview(con, "mood", "v2", ALL)["left"] == pytest.approx(10 - 2 * average)
    monkeypatch.setattr(config, "LLM_PRICES", {})
    assert redo_requests.llm_preview(con, "mood", "v2", ALL)["cost"] is None


def test_the_light_preview_counts_the_answers_their_texts_and_the_settings(con, azure):
    ask(con, f"{HALL}, one.", NEWS)
    ask(con, f"{HALL}, two.", NEWS, prompt=2)
    builders.version(con, page_of(con, NEWS), f"{HALL}.{LONG}")
    con.commit()
    today = builders.light.version(con)
    assert redo_requests.light_preview(con, ALL, today) == {"answers": 0, "texts": 0, "settings": []}
    brand(con, MOSS, "competitor", ["mossbank"])
    ct.save_label(con, ED, "news.example", "blog")
    today = builders.light.version(con)
    assert redo_requests.light_preview(con, ALL, today) == {
        "answers": 2, "texts": 1, "settings": [f"brand {MOSS}", "label news.example"]}
    some = redo_requests.scope(prompts=[one(con, "SELECT id FROM prompts WHERE number = 1")])
    assert redo_requests.light_preview(con, some, today)["answers"] == 1
    counts = redo_requests.get(con, requested(con, "light", some))["counts"]
    assert dict(counts) == {"answers read": 1, "page texts read": 1}


# ---- 9. What failed ----------------------------------------------------------------------------------------------------

def test_every_kind_of_failure_is_listed_with_its_reason_and_cost_and_tried_again(con, azure, monkeypatch):
    older, latest = builders.collection(con, "2026-11-01"), builders.collection(con)
    refused = builders.reply(con, older, status="failed", error="boom", attempts=3)
    lost = builders.reply(con, latest, engine="gemini", status="failed", error="boom", attempts=3,
                          submitted_at=ct.now())
    linked = ask(con, "No brand here.", GOTO, collection=older)
    con.execute("UPDATE reply_redirects SET status = 'given_up', attempts = 3, error = 'no page', checked_at = ?",
                (ct.now(),))
    con.commit()
    reading.read_received(con)
    read_once = ask(con, f"{HALL}.", NEWS, collection=latest)
    con.execute("UPDATE pages SET status = 'blocked', attempts = 4, last_error = 'HTTP 403', last_fetched = ?",
                (ct.now(),))
    crashed = builders.page(con, "crashed.example/a")
    fetch = builders.job(con, "fetch_page", f"{crashed}:new", "1", "failed", last_error="fetch: KeyError", attempts=2)
    azure.reply = lambda body: {"word": 3}
    for _ in range(5):
        llm(con)
        con.execute("UPDATE jobs SET run_after = NULL WHERE task <> 'fetch_page'")
    con.commit()
    analysis = one(con, "SELECT id FROM jobs WHERE task = 'analyse_answer'")
    rows = {(r["what"], r["id"]): r for r in retries.failed(con)}
    assert set(rows) == {("reply", lost), ("links", linked), ("page", page_of(con, NEWS)), ("fetch", fetch),
                         ("analysis", analysis)}
    assert all(r["reason"] and r["at"] and r["attempts"] for r in rows.values())
    assert [rows[k]["price"] for k in sorted(rows)] == ["unknown", "up to $0.0020", "up to $0.0030", "up to $0.0020",
                                                        "$0.0015"]
    with pytest.raises(ct.ConfigError, match="a later one has started"):          # and nothing else is queued
        retries.again(con, ED, [("reply", refused), *rows])
    assert {(r["what"], r["id"]) for r in retries.failed(con)} == set(rows)
    assert retries.again(con, ED, rows) == {"reply": 1, "links": 1, "page": 1, "fetch": 1, "analysis": 1}
    assert retries.failed(con) == [] and retries.again(con, ED, rows) == {}
    assert one(con, "SELECT status FROM replies WHERE id = ?", refused) == "failed"
    assert tuple(con.execute("SELECT status, attempts FROM replies WHERE id = ?", (lost,)).fetchone()) == ("queued", 0)
    assert one(con, "SELECT next_fetch FROM pages WHERE url = ?", NEWS)
    assert {tuple(r) for r in con.execute("SELECT status, attempts FROM jobs")} == {("queued", 0)}
    azure.reply = lambda body: {"word": "calm"}
    assert llm(con) == 1 and state(con, read_once) == ("done", "v1")


def test_links_found_later_give_the_reply_its_page_by_the_same_parser_and_its_llm_work_waits(con, azure, monkeypatch):
    """Of any collection; a link that finds nothing again leaves the answer as it was."""
    first = ask(con, f"{HALL}.", GOTO, REAL := "https://real.example/a")
    second = ask(con, "No brand here.", GOTO + "2")
    con.execute("UPDATE reply_redirects SET status = 'failed', error = 'no page'")
    con.commit()
    reading.read_received(con)
    builders.collection(con, "2026-12-01")
    assert llm(con) == 1
    before = {r: the_answer(con, r) for r in (first, second)}
    retries.again(con, ED, [("links", first), ("links", second)])
    (shown,) = redo_requests.open_requests(con)
    assert (shown["about"], shown["state"]) == ("Links looked up again", "waiting for links to be looked up")

    class Direct:
        def hop(self, url):
            return {"status": 302, "location": GUIDE if url == GOTO else None, "error": None}
    for _ in range(config.MAX_ATTEMPTS):
        redirects.resolve(con, direct=Direct())
    past.work(con)
    assert the_answer(con, second) == before[second] and the_answer(con, first) != before[first]
    assert [r[0] for r in con.execute("SELECT url FROM sources WHERE answer_id = ? ORDER BY rank",
                                      (the_answer(con, first),))] == [GUIDE, REAL]
    assert state(con, first) == ("done", "v1") and llm(con) == 0                  # the same text: nothing to pay
    builders.version(con, page_of(con, GUIDE), f"{HALL} by a guide.{LONG}")
    con.commit()
    assert llm(con) == 0 and waits(con, shown["id"]) == 1
    redo_requests.approve(con, ED, shown["id"], 1)
    assert llm(con) == 1


class Refuses:
    """Google, as it refuses direct requests."""
    def hop(self, url):
        return {"status": 429, "location": None, "error": None}


def hidden_links(monkeypatch):
    """The parser's next version finds a redirect behind HIDDEN."""
    parse, numbers = parsers.oxylabs.parse, parsers.oxylabs.VERSION
    monkeypatch.setitem(numbers, ENGINE, numbers[ENGINE] + 1)
    monkeypatch.setattr(parsers.oxylabs, "parse", lambda engine, reply: parse(
        engine, json.loads(json.dumps(reply).replace(HIDDEN, GOTO))))


HIDDEN = "https://hidden.example/z"


def test_links_that_no_route_can_look_up_are_given_up_and_the_rest_can_be_answered(con, azure, monkeypatch):
    """Once refused for GIVE_UP_AFTER, and asked as long ago: then the request goes on, and they are listed."""
    monkeypatch.setattr(connectors.PROVIDERS["oxylabs"], "authorize", lambda: False)
    reply_id, days = ask(con, f"{HALL}.", HIDDEN), redirects.alerts.GIVE_UP_AFTER
    before = the_answer(con, reply_id)
    hidden_links(monkeypatch)
    id_ = requested(con)

    def ago(table, column, days):
        con.execute(f"UPDATE {table} SET {column} = ?" + (" WHERE task = 'links_refused'" if table != "redo_requests"
                                                          else ""),
                    ((datetime.now(timezone.utc) - days).isoformat(timespec="seconds"),))
        con.commit()

    def status():
        redirects.resolve(con, direct=Refuses())
        past.work(con)
        return one(con, "SELECT status FROM reply_redirects")
    ago("redo_requests", "requested_at", days)
    assert status() == "pending"                                       # refused for the first time
    ago("scheduler_state", "last_started", days)
    ct.set_scheduler(con, ED, True)
    assert status() == "pending"                                       # nobody was asking while it was paused
    ago("scheduler_state", "last_started", days)
    ago("redo_requests", "requested_at", days / 2)
    assert status() == "pending"                                       # asked too lately
    ago("redo_requests", "requested_at", days)
    assert status() == "given_up"
    assert redo_requests.get(con, id_)["step"] is None and the_answer(con, reply_id) != before
    (row,) = retries.failed(con)
    assert row["what"] == "links" and "no route could be used for 7 days" in row["reason"]


def test_a_lookup_that_works_starts_the_wait_for_a_route_over(con, azure, monkeypatch):
    monkeypatch.setattr(connectors.PROVIDERS["oxylabs"], "authorize", lambda: False)
    ask(con, f"{HALL}.", HIDDEN)
    hidden_links(monkeypatch)
    requested(con)
    redirects.resolve(con, direct=Refuses())
    assert one(con, "SELECT COUNT(*) FROM scheduler_state WHERE task = 'links_refused'") == 1

    class Works:
        def hop(self, url):
            return {"status": 500, "location": None, "error": None}
    redirects.resolve(con, direct=Works())
    assert one(con, "SELECT COUNT(*) FROM scheduler_state WHERE task = 'links_refused'") == 0


def test_the_links_a_newer_parser_finds_are_named_with_their_price(con, azure, monkeypatch, capsys):
    """They are looked up without a yes: by the preview, the command and the app."""
    ask(con, f"{HALL}.", HIDDEN)
    hidden_links(monkeypatch)
    con.commit()
    for args in (["--dry-run"], []):
        monkeypatch.setattr(sys, "argv", ["redo.py", "extraction", *args])
        redo.main()
        assert "1 link to look up, for up to $0.0030" in capsys.readouterr().out
    con.commit()
    (r,) = redo_requests.open_requests(con)
    assert r["links"] == (1, pytest.approx(0.003))
    monkeypatch.setitem(config.REDIRECTS, "proxy", "never")
    assert redo_requests.links(con, r["id"]) == (1, 0)
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", True)
    assert redo_requests.links(con, r["id"]) == (0, 0)


def lost_link(con):
    """A reply read without its redirect, which is tried again: (reply id, the request)."""
    reply_id = ask(con, f"{HALL}.", GOTO)
    con.execute("UPDATE reply_redirects SET status = 'failed', attempts = 3, error = 'no page', checked_at = ?",
                (ct.now(),))
    con.commit()
    reading.read_received(con)
    retries.again(con, ED, [("links", reply_id)])
    return reply_id, one(con, "SELECT MAX(id) FROM redo_requests")


@pytest.mark.parametrize("when", ["before", "during"])
def test_a_no_ends_the_lookups_and_the_reply_stays_as_it_was(con, azure, monkeypatch, when):
    reply_id, id_ = lost_link(con)
    before = the_answer(con, reply_id)
    if when == "before":
        redo_requests.decline(con, ED, id_)

    class Found:
        def hop(self, url):
            with contextlib.closing(db.connect()) as other:
                redo_requests.decline(other, ED, id_)
            return {"status": 302, "location": GUIDE, "error": None}
    redirects.resolve(con, direct=Found())
    assert tuple(con.execute("SELECT status, target FROM reply_redirects").fetchone()) == ("given_up", None)
    assert the_answer(con, reply_id) == before


def test_a_link_found_whose_reply_cannot_be_read_then_is_failed(con, azure, monkeypatch):
    reply_id, _ = lost_link(con)
    before = the_answer(con, reply_id)

    class Found:
        def hop(self, url):
            return {"status": 302, "location": GUIDE, "error": None}
    with monkeypatch.context() as mp:
        mp.setattr(reading.light, "answers", lambda *a, **k: 1 / 0)
        redirects.resolve(con, direct=Found())
    assert one(con, "SELECT status FROM reply_redirects") == "failed" and the_answer(con, reply_id) == before
    assert [r["what"] for r in retries.failed(con)] == ["links"]


def test_links_that_the_settings_forbid_are_not_listed(con, azure, monkeypatch):
    ask(con, f"{HALL}.", GOTO)
    con.execute("UPDATE reply_redirects SET status = 'given_up', error = 'robots', checked_at = ?", (ct.now(),))
    con.commit()
    reading.read_received(con)
    assert [r["what"] for r in retries.failed(con)] == ["links"]
    monkeypatch.setitem(config.REDIRECTS, "obey_robots", True)
    assert retries.failed(con) == []


def test_the_command_lists_tries_again_and_answers(con, azure, monkeypatch, capsys):
    def run(*args):
        con.commit()
        monkeypatch.setattr(sys, "argv", ["redo.py", *args])
        redo.main()
        return capsys.readouterr().out
    reply_id = ask(con, f"{HALL}.")
    llm(con)
    con.execute("UPDATE jobs SET status = 'failed', last_error = 'why'")
    job = one(con, "SELECT id FROM jobs")
    assert f"analysis:{job} mood: answer" in run("failed", "--dry-run") and one(con, "SELECT status FROM jobs") == "failed"
    con.commit()
    with pytest.raises(SystemExit, match="nothing that failed is called page:9"):
        run("failed", "page:9")
    assert "Queued: analysis 1" in run("failed", "--yes", f"analysis:{job}")
    assert llm(con) == 1
    version(con, "mood", "v2")
    out = run("llm", "--analysis", "mood", "--dry-run")
    assert "1 past record to analyse (earlier version 1); estimated cost about $" in out and "no monthly limit" in out
    held = redo.tick_lock

    def says_no(question):
        with held() as got:
            assert got      # a tick can run while a person thinks
        return "n"
    monkeypatch.setattr("builtins.input", says_no)
    assert "Nothing was changed" in run("llm", "--analysis", "mood") and not one(con, "SELECT COUNT(*) FROM redo_requests")
    assert "being analysed" in run("llm", "--analysis", "mood", "--yes", "--prompts", "1", "--from", "2026-11-01")
    con.commit()
    assert llm(con) == 1 and state(con, reply_id) == ("done", "v2")
    newer(monkeypatch, lambda text: text + " And more.")
    before = everything(con)
    out = run("extraction", "--dry-run")
    assert "read 1" in out and "it would bring 1 LLM analysis" in out and everything(con) == before
    assert "waiting for a yes" in run("extraction")
    con.commit()
    asked = one(con, "SELECT MAX(id) FROM redo_requests")
    assert f"approve {asked}" in run("list") and "1 LLM analysis won't run" in run("decline", str(asked))
    con.commit()
    with pytest.raises(SystemExit, match="Refused: request .* was declined"):
        run("approve", str(asked))
    with pytest.raises(SystemExit, match="is not a day"):
        run("light", "--from", "January")
    with monkeypatch.context() as mp:
        mp.setattr(redo, "tick_lock", lambda: contextlib.nullcontext(False))
        with pytest.raises(SystemExit, match="Nothing was changed"):
            run("light")


# ---- 10. While paused --------------------------------------------------------------------------------------------------

def test_while_paused_the_free_requests_run_and_an_llm_one_does_not(con, azure, monkeypatch):
    first = ask(con, f"{HALL}, and Mossbank.")
    llm(con)
    version(con, "mood", "v2")
    brand(con, MOSS, "competitor", ["mossbank"])
    paid = redo_requests.ask(con, ED, "llm", ALL, "mood")
    free = redo_requests.ask(con, ED, "light", ALL)
    newer(monkeypatch)
    again = redo_requests.ask(con, ED, "extraction", ALL)
    assert not ct.scheduler_enabled(con)
    con.commit()
    monkeypatch.setattr(reading, "remap_due", lambda con: False)       # no other work than the requests
    monkeypatch.setattr(tick.spend, "due", lambda con: False)
    monkeypatch.setattr(sys, "argv", ["tick.py"])
    tick.main()
    con.commit()
    assert named(con, MOSS) == (1, 1) and one(con, "SELECT COUNT(*) FROM answers") == 2
    assert redo_requests.get(con, free)["done_at"] and redo_requests.get(con, again)["done_at"]
    assert redo_requests.get(con, paid)["step"] == "marks" and state(con, first) == ("done", "v1")
    assert len(azure.bodies) == 1


def test_a_tick_gives_the_requests_a_bounded_time_and_the_next_collection_goes_first(con, azure, monkeypatch):
    """TICK["requests_s"], or less when a collection opens before."""
    given = []
    monkeypatch.setattr(past, "work", lambda con, until=None, kinds=past.FREE, only=None: given.append(
        (until, kinds)) or ([], 0))
    monkeypatch.setattr(jobqueue, "TASKS", {})
    monkeypatch.setattr(tick.time, "time", lambda: 1_000_000)
    monkeypatch.setattr(tick.schedule, "ends_wait", lambda turns: None)
    monkeypatch.setattr(replies, "authorize", lambda provider: False)
    tick.tick(con, False)
    assert given == [(1_000_000 + config.TICK["requests_s"], redo_requests.KINDS)]
    monkeypatch.setattr(tick.schedule, "ends_wait", lambda turns: datetime.fromtimestamp(1_000_050, timezone.utc))
    tick.tick(con, False)
    assert given[1][0] == 1_000_050


def test_an_export_keeps_the_requests_and_what_waits_for_them(con, azure, monkeypatch, tmp_path):
    waiting, _ = brings_work(con, monkeypatch)
    redo_requests.decline(con, ED, waiting)
    con.execute("UPDATE answers SET request_id = ?", (waiting,))
    con.commit()
    (tmp_path / "e.zip").write_bytes(export_files.build_export())

    def kept(con):
        return [sorted(repr(tuple(r)) for r in con.execute(f"SELECT {columns} FROM {table}")) for columns, table in (
            ("*", "redo_requests"), ("*", "marks"), ("*", "mark_states"), ("id, request_id", "answers"))]
    expected = kept(con)
    with monkeypatch.context() as mp:   # over before the fixture puts its own database back
        mp.setattr(config, "DATABASE_URL", None)
        mp.setattr(config, "DATA_DIR", tmp_path / "data")
        mp.setattr(config, "DB_PATH", tmp_path / "restored.db")
        export.restore(tmp_path / "e.zip")
        out = db.connect()
        assert kept(out) == expected and redo_requests.get(out, waiting)["declined_at"]
        out.close()


# ---- The app -----------------------------------------------------------------------------------------------------------

def press(at, label):
    """Click the button whose label starts so; the page has no error after."""
    next(b for b in at.button if b.label.startswith(label)).click().run()
    assert not at.exception and not at.error, [e.value for e in [*at.exception, *at.error]]
    return at


def shown(at):
    return " ".join(x.value for x in [*at.caption, *at.markdown, *at.success])


def test_the_app_asks_about_the_past_and_answers(con, azure, monkeypatch):
    """Configuration asks for a light request and an `llm` one, the Pipeline page says yes and no; only once unlocked."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv("admin_password", "secret")
    first = ask(con, f"{HALL}, and Mossbank.")
    ask(con, "Mossbank only.", collection=builders.collection(con, "2026-12-01"))
    llm(con)
    version(con, "mood", "v2")
    brand(con, MOSS, "competitor", ["mossbank"])
    con.commit()
    st.cache_data.clear()

    def configuration():
        from dashboard.views import configuration
        configuration.render()

    def pipeline():
        from dashboard.views import pipeline
        pipeline.render()
    at = AppTest.from_function(configuration, default_timeout=60).run()
    assert not at.exception and not any(b.label == "Apply to the past" for b in at.button)
    at.session_state["editor"] = "Sam"
    at.run()
    assert "2 past answers were read with earlier settings" in shown(at) and "brand Mossbank" in shown(at)
    press(at, "Apply to the past")
    assert "They have been asked to be read again" in shown(at)
    at.session_state["cfg_section"] = "Analyses"
    at.run()
    assert "1 LLM analysis" not in shown(at)
    press(at, "Preview")
    assert "**1 LLM analysis** (1 earlier version)" in shown(at)
    press(at, "Run 1 LLM analysis")
    con.commit()
    light, paid = [r["id"] for r in redo_requests.open_requests(con)]
    assert redo_requests.get(con, paid)["agreed"] == 1 and state(con, first) == ("done", "v1")
    past.work(con, kinds=redo_requests.KINDS)
    assert named(con, MOSS) == (2, 2) and redo_requests.get(con, light)["done_at"]
    assert llm(con) == 1 and state(con, first) == ("done", "v2")

    newer(monkeypatch, lambda text: text + f" And {HALL} more.")
    asked = requested(con)
    con.commit()
    at = AppTest.from_function(pipeline, default_timeout=60).run()
    assert not at.exception and "**2 LLM analyses** wait for an OK" in shown(at)
    assert all(b.disabled for b in at.button if b.label.startswith(("Approve", "Decline")))
    at.session_state["editor"] = "Sam"
    at.run()
    press(at, "Decline")
    con.commit()
    assert redo_requests.get(con, asked)["declined_at"] and "2 LLM analyses declined" in shown(at) and llm(con) == 0
    redo_requests.ask(con, ED, "llm", ALL, "mood", agreed=2)
    past.work(con, kinds=redo_requests.KINDS)
    assert llm(con) == 2

    newer(monkeypatch, lambda text: text + f" And {HALL} again.")
    requested(con)
    con.commit()
    press(at.run(), "Approve 2")
    con.commit()
    assert "2 LLM analyses approved" in shown(at) and llm(con) == 2


def app(view, **state):
    """A page of the app, unlocked."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    st.cache_data.clear()

    def configuration():
        from dashboard.views import configuration
        configuration.render()

    def pipeline():
        from dashboard.views import pipeline
        pipeline.render()
    at = AppTest.from_function({"configuration": configuration, "pipeline": pipeline}[view], default_timeout=60)
    for k, v in {"editor": "Sam", **state}.items():
        at.session_state[k] = v
    return at.run()


def refused(at, label, why):
    """Click the button as it was drawn: the page says why nothing was done."""
    next(b for b in at.button if b.label.startswith(label)).click().run()
    assert not at.exception and [why in e.value for e in at.error] == [True], [e.value for e in at.error]


def test_a_click_approves_what_was_shown_or_nothing(con, azure, monkeypatch):
    monkeypatch.setenv("admin_password", "secret")
    id_, _ = brings_work(con, monkeypatch)
    con.commit()
    at = app("pipeline")
    late = ask(con, "The glasshouse, later.")
    con.execute("UPDATE marks SET waits = 1, request_id = ? WHERE answer_id = ?", (id_, the_answer(con, late)))
    con.commit()
    refused(at, "Approve 2 (", "It is about 3 LLM analyses now, not 2")
    con.commit()
    assert waits(con, id_) == 3 and not redo_requests.get(con, id_)["approved_at"]
    dearer = {"cost": 1.0}
    monkeypatch.setattr(redo_requests, "estimate", lambda con, numbers: (dearer["cost"], False))
    at.run()
    dearer["cost"] = 1.5
    refused(at, "Approve 3 ($1.00)", "estimated cost is $1.50 now, not $1.00")
    redo_requests.decline(con, ED, id_)
    refused(at, "Approve 3 ($1.50)", "was declined on")                # the button is gone, not the answer to the click
    con.commit()
    assert llm(con) == 0


def test_a_click_runs_the_preview_that_was_shown_or_nothing(con, azure, monkeypatch):
    monkeypatch.setenv("admin_password", "secret")
    ask(con, f"{HALL}, one.")
    llm(con)
    version(con, "mood", "v2")
    con.commit()
    previews, real = [], redo_requests.llm_preview
    monkeypatch.setattr(redo_requests, "llm_preview", lambda *a: previews.append(1) or real(*a))
    at = app("configuration", cfg_section="Analyses")
    assert previews == []                                              # only when asked for
    press(at, "Preview")
    at.run()
    assert len(previews) == 1
    version(con, "mood", "v1")
    ask(con, f"{HALL}, two.")
    llm(con)
    version(con, "mood", "v2")
    con.commit()
    refused(at, "Run 1 LLM analysis", "It is about 2 LLM analyses now, not 1")
    con.commit()
    assert one(con, "SELECT COUNT(*) FROM redo_requests") == 0
    press(at, "Run 2 LLM analyses")
    con.commit()
    assert one(con, "SELECT agreed FROM redo_requests") == 2


def test_a_click_applies_to_the_past_what_was_shown_or_nothing(con, azure, monkeypatch):
    monkeypatch.setenv("admin_password", "secret")
    ask(con, f"{HALL}, one.")
    brand(con, MOSS, "competitor", ["mossbank"])
    con.commit()
    at = app("configuration")
    assert "also those never made for these answers" in shown(at)
    brand(con, FERNLEY, "competitor", ["fernley|one"])
    con.commit()
    refused(at, "Apply to the past", "has changed since it was shown")
    redo_requests.ask(con, ED, "light", ALL)
    refused(at, "Apply to the past", "asked for this already")
    con.commit()
    assert one(con, "SELECT COUNT(*) FROM redo_requests") == 1


def test_a_click_tries_again_the_lines_that_were_shown_or_none(con, azure, monkeypatch):
    monkeypatch.setenv("admin_password", "secret")
    for i in range(3):
        ask(con, f"{HALL}, {i}.")
    llm(con)
    ids = [r[0] for r in con.execute("SELECT id FROM jobs ORDER BY id")]

    def fail(*some):
        con.execute(f"UPDATE jobs SET status = 'failed', last_error = 'x' WHERE id IN ({','.join('?' * len(some))})", some)
        con.commit()

    def queued():
        n = one(con, "SELECT COUNT(*) FROM jobs WHERE status = 'queued'")
        con.commit()
        return n
    fail(ids[1])
    at = app("pipeline")
    fail(ids[0])
    refused(at, "Try all 1 again", "What failed has changed since the list was shown")
    assert queued() == 0
    monkeypatch.setattr(redo_requests, "estimate", lambda con, numbers: (9.0, False))
    refused(at, "Try all 2 again", "costs up to $18.00 now")
    assert queued() == 0
    rows = retries.failed(con)
    with pytest.raises(ct.ConfigError, match="has changed"):           # a chosen line that is no longer there
        con.execute("UPDATE jobs SET status = 'done' WHERE id = ?", (ids[0],))
        retries.again_as_shown(con, ED, [r for r in rows if r["id"] == ids[0]])
    fail(ids[2])
    assert retries.again_as_shown(con, ED, [r for r in rows if r["id"] == ids[1]]) == {"analysis": 1}   # others may change
    press(at.run(), "Try all 1 again")
    assert queued() == 2


def test_a_selection_is_of_the_lines_it_was_made_in(con, azure, monkeypatch):
    """Streamlit keeps row numbers: with other lines it is another table, and the page says so."""
    from dashboard.views import pipeline
    monkeypatch.setenv("admin_password", "secret")
    for i in range(2):
        ask(con, f"{HALL}, {i}.")
    llm(con)
    con.execute("UPDATE jobs SET status = 'failed', last_error = 'x' WHERE id = (SELECT MAX(id) FROM jobs)")
    con.commit()
    at = app("pipeline")
    table = at.session_state["failed_table"]
    monkeypatch.setattr(pipeline, "_selected", lambda event: [0])
    con.execute("UPDATE jobs SET status = 'failed', last_error = 'x'")
    con.commit()
    at.run()
    assert at.session_state["failed_table"] != table and any("select again" in w.value for w in at.warning)
