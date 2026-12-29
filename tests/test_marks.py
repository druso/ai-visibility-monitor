"""Marks (storage/marks.py): which record needs which LLM analysis and in which version, told in the transaction of its
light analysis; which output counts, and whether it is in step with its record (docs/llm_analysis.md, "What runs on
what"). On SQLite and Postgres."""
import json
import re

import builders
import pytest
from conftest import DATABASES, database

import config
import jobqueue
import tasks  # noqa: F401  (registers the queue tasks)
from analysis import light
from collection import reading
from storage import config_tables as ct
from storage import db, false_matches, marks, retries

ED = "tester"
HALL, ROSE = "Orchard Hall", "Rosewood Gardens"
LONG = " A walk among the roses." * 100
# Two analyses of what names Orchard Hall, and only the first sends the brands found.
TONE = {"trigger": {"brands": [HALL]}, "message": {t: "{{brands_found}}: {{content}}" for t in ("answer", "page")}}
PLAIN = {"trigger": {"brands": [HALL]}}


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        c.execute("DELETE FROM prompt_analyses")
        for name, cfg in (("tone", TONE), ("plain", PLAIN)):
            builders.analysis(c, name, cfg, version="v1")
        ct.switch_analysis(c, ED, "tone", [1, 2], True)
        yield c


def answer(con, text=f"{HALL} is lovely.", prompt=1, collection=None, **more):
    return builders.answer(con, collection or builders.collection(con), prompt, text=text, **more)


def text(con, words=f"{HALL} and its tea room.", url="guide.example/x"):
    """A page with a text nobody cites yet; (page id, text id)."""
    page = builders.page(con, url, words + LONG)
    return page, builders.current(con, page)


def cite(con, page, prompt=1, collection=None):
    """An answer without a brand that cites the page; its id."""
    a = answer(con, "No brand here.", prompt, collection)
    builders.source(con, a, page)
    return a


def record(con, item_type, words=f"{HALL} is lovely.", prompt=1):
    """A new answer, or a page text a new collection's answer cites: its id."""
    if item_type == "answer":
        return answer(con, words, prompt)
    page, text_id = text(con, words, f"guide.example/{con.execute('SELECT COUNT(*) FROM pages').fetchone()[0]}")
    cite(con, page, prompt)
    return text_id


def the(con, item_type, item, analysis="tone"):
    """The mark: (needed, version wanted, version set by hand, request), or None."""
    row = con.execute("SELECT needed, wanted_version, pinned_version, request_id FROM marks WHERE analysis = ? AND "
                      f"{marks.COLUMN[item_type]} = ?", (analysis, item)).fetchone()
    return row and tuple(row)


def new_version(con, version, cfg=TONE, name="tone", prompt="p"):
    d = {"applies_to": ["answer", "page"], "trigger": "always", "message": {}, **cfg}
    ct.save_analysis(con, ED, name, version, d, prompt, {})


def counts(con, item_type, item, analysis="tone"):
    """The version of the output that counts, and whether it is out of step; None without one."""
    row = con.execute("SELECT version, out_of_step FROM current_outputs WHERE analysis = ? AND "
                      f"{marks.COLUMN[item_type]} = ?", (analysis, item)).fetchone()
    return row and tuple(row)


def output(con, item_type, item, analysis="tone", **more):
    return builders.output(con, analysis, **{marks.COLUMN[item_type]: item}, **more)


def request(con, item_type, item, **more):
    """The mark waits for a request nobody has approved."""
    r = {"kind": "llm", "editor": ED, "requested_at": ct.now(), **more}
    id_ = con.execute(f"INSERT INTO redo_requests ({', '.join(r)}) VALUES ({', '.join('?' * len(r))}) RETURNING id",
                      list(r.values())).fetchone()[0]
    con.execute(f"UPDATE marks SET request_id = ?, waits = 1 WHERE {marks.COLUMN[item_type]} = ?", (id_, item))
    return id_


ITEMS = pytest.mark.parametrize("item_type", ["answer", "page"])


# ---- Which records are marked ----------------------------------------------------------------------------------------

@ITEMS
def test_a_new_record_is_marked_when_the_analysis_is_on_and_its_trigger_holds(con, item_type):
    assert the(con, item_type, record(con, item_type)) == (1, "v1", None, None)
    assert the(con, item_type, record(con, item_type, "Nothing to name.")) is None
    assert the(con, item_type, record(con, item_type, prompt=3)) is None               # not switched on there
    assert con.execute("SELECT COUNT(*) FROM marks WHERE analysis = 'plain'").fetchone()[0] == 0


def test_an_answer_without_a_text_and_a_thin_page_are_never_marked(con):
    new_version(con, "v2", {"trigger": "always"})
    page = builders.page(con, "thin.example", f"{HALL}: {'word ' * (config.SCRAPER['min_words'] - 20)}")
    cite(con, page)
    assert the(con, "page", builders.current(con, page)) is None
    for a in (answer(con, "", has_answer=0), answer(con, None), answer(con, "")):
        assert the(con, "answer", a) is None
    assert the(con, "answer", answer(con, "Anything.")) == (1, "v2", None, None)


def test_the_item_type_must_be_one_the_analysis_reads(con):
    new_version(con, "v2", {**TONE, "applies_to": ["page"]})
    assert the(con, "answer", record(con, "answer")) is None
    assert the(con, "page", record(con, "page")) == (1, "v2", None, None)


def test_a_text_listed_but_not_cited_is_not_marked(con):
    page, text_id = text(con)
    builders.source(con, answer(con, "No brand."), page, role="listed")
    assert the(con, "page", text_id) is None


def test_a_page_fetched_after_its_citation_is_marked(con):
    page = builders.page(con, "late.example")
    cite(con, page)
    text_id = builders.version(con, page, HALL + LONG)
    assert the(con, "page", text_id) == (1, "v1", None, None)


def test_a_stopper_keeps_a_record_out(con):
    new_version(con, "v2", {**TONE, "stopper": {"brands": [ROSE]}})
    assert the(con, "answer", answer(con, f"{HALL} and {ROSE}.")) is None
    assert the(con, "answer", answer(con, f"{HALL}.")) is not None


@ITEMS
def test_switching_on_or_off_is_for_new_records(con, item_type):
    before, other = record(con, item_type), record(con, item_type, prompt=3)
    ct.switch_analysis(con, ED, "tone", [3], True)
    ct.switch_analysis(con, ED, "tone", [1], False)
    builders.light_again(con)
    assert the(con, item_type, before) == (1, "v1", None, None) and the(con, item_type, other) is None
    assert the(con, item_type, record(con, item_type)) is None
    assert the(con, item_type, record(con, item_type, prompt=3)) == (1, "v1", None, None)


# ---- A new version ---------------------------------------------------------------------------------------------------

def test_a_new_version_is_for_the_next_collection_and_the_texts_it_cites_again(con):
    a, (page, text_id) = record(con, "answer"), text(con)
    earlier = builders.collection(con)
    cite(con, page, collection=earlier)
    output(con, "page", text_id)
    asker = builders.request(con)
    con.execute("UPDATE marks SET request_id = ? WHERE text_id = ?", (asker, text_id))   # it was made for a request
    new_version(con, "v2")
    builders.light_again(con)
    assert the(con, "answer", a)[1] == the(con, "page", text_id)[1] == "v1"
    cite(con, page, collection=earlier)   # the same collection carries on: nothing is paid a second time
    assert the(con, "page", text_id) == (1, "v1", None, asker)
    cite(con, page, prompt=3)             # a prompt that has it switched off
    assert the(con, "page", text_id)[1] == "v1"
    cite(con, page)
    assert the(con, "page", text_id) == (1, "v2", None, None)          # and it waits for no request any more
    assert the(con, "answer", answer(con)) == (1, "v2", None, None)
    assert counts(con, "page", text_id) == ("v1", 0)                   # what there is counts meanwhile


def test_a_switch_during_a_collection_pays_no_text_again(con):
    """The mark keeps which collection asked last, whatever the switches of its prompts are since."""
    page, text_id = text(con)
    earlier, running = builders.collection(con), builders.collection(con)
    cite(con, page, collection=running)
    output(con, "page", text_id)
    ct.switch_analysis(con, ED, "tone", [1], False)
    new_version(con, "v2")
    cite(con, page, prompt=2, collection=running)
    cite(con, page, prompt=2, collection=earlier)               # a reply of an earlier one that comes in late
    assert the(con, "page", text_id)[1] == "v1"
    later = builders.collection(con)
    cite(con, page, prompt=2, collection=later)
    assert the(con, "page", text_id)[1] == "v2"
    assert con.execute("SELECT collection_id FROM marks").fetchone()[0] == later


def test_a_new_collection_is_told_by_its_id_not_its_date(con):
    """Two collections of one day, and one entered later with an earlier date."""
    page, text_id = text(con)
    cite(con, page, collection=builders.collection(con, "2026-11-09"))
    new_version(con, "v2")
    cite(con, page, collection=builders.collection(con, "2026-11-02"))
    assert the(con, "page", text_id)[1] == "v2"


def test_a_new_version_that_no_longer_selects_a_text_cited_again(con):
    page, text_id = text(con)
    cite(con, page)
    output(con, "page", text_id)
    new_version(con, "v2", {"trigger": {"brands": [ROSE]}})
    cite(con, page)
    assert the(con, "page", text_id) == (0, "v2", None, None) and counts(con, "page", text_id) is None


@ITEMS
def test_back_to_an_earlier_version_its_outputs_count_and_nothing_is_wanted(con, item_type, monkeypatch):
    """Also when the versions are saved in the same instant: they have an order."""
    class Still(ct.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 1, tzinfo=tz)
    monkeypatch.setattr(ct, "datetime", Still)
    item = record(con, item_type)
    output(con, item_type, item)
    for version in ("v2", "v3"):
        new_version(con, version)
        output(con, item_type, item, version=version)
        assert counts(con, item_type, item) == (version, 0)
    new_version(con, "v1")
    assert counts(con, item_type, item) == ("v1", 0)
    assert [r[0] for r in con.execute("SELECT version FROM current_analyses WHERE name = 'tone'")] == ["v1"]
    assert not con.execute("SELECT 1 FROM mark_states WHERE state <> 'done'").fetchone()


# ---- The light analysis made again -----------------------------------------------------------------------------------

@ITEMS
def test_needed_is_worked_out_again_and_the_versions_stay(con, item_type):
    item = record(con, item_type)
    output(con, item_type, item)
    marks.pin(con, ED, "tone", item_type, item, "v1")
    request(con, item_type, item)
    new_version(con, "v2")
    kept = the(con, item_type, item)
    false_matches.confirm(con, ED, item_type, item, HALL)
    assert the(con, item_type, item) == (0, *kept[1:]) and counts(con, item_type, item) is None
    assert con.execute("SELECT COUNT(*) FROM outputs").fetchone()[0] == 1               # kept, out of the figures
    false_matches.confirm(con, ED, item_type, item, HALL, confirmed_=False)
    assert the(con, item_type, item) == kept and counts(con, item_type, item) == ("v1", 0)
    assert con.execute("SELECT state FROM mark_states").fetchone()[0] == "done"         # nothing is paid


@ITEMS
def test_the_trigger_is_that_of_the_version_wanted(con, item_type):
    item = record(con, item_type, f"{HALL} and {ROSE}.")
    new_version(con, "v2", {"trigger": {"brands": ["Hidden Garden"]}})
    builders.light_again(con)
    assert the(con, item_type, item) == (1, "v1", None, None)


@ITEMS
def test_a_renamed_brand_still_triggers_the_versions_that_name_it_as_before(con, item_type):
    item = record(con, item_type)
    con.execute("DELETE FROM analyses WHERE name = 'orchard_hall'")
    new_version(con, "v2", {"trigger": "always"})   # a brand the current version names can't be renamed
    ct.save_analysis(con, ED, "plain", "v2", {**PLAIN, "applies_to": ["page"], "trigger": "always", "message": {}}, "", {})
    hall = next(b for b in ct.brands(con) if b["name"] == HALL)
    con.execute("DELETE FROM settings WHERE key = 'perspective'")
    ct.save_brand(con, ED, "The Hall", hall["kind"], hall["patterns"], old_name=HALL)
    builders.light_again(con)
    assert the(con, item_type, item) == (1, "v1", None, None)


def test_a_reply_read_again_gives_no_work(con):
    a = record(con, "answer")
    reply_id = con.execute("SELECT id FROM replies").fetchone()[0]
    again = builders.read(con, reply_id, f"{HALL}, read again.")
    assert the(con, "answer", a)[0] == 0 and the(con, "answer", again) is None


def read_again(con, reply_id, *pages):
    """The reply's next reading, citing these pages."""
    a = con.execute("INSERT INTO answers (reply_id, parser_version, has_answer, extracted_at, answer_md) "
                    "VALUES (?, 'w', 1, 'now', 'No brand here.') RETURNING id", (reply_id,)).fetchone()[0]
    con.execute("UPDATE replies SET answer_id = ? WHERE id = ?", (a, reply_id))
    for rank, page in enumerate(pages, 1):
        con.execute("INSERT INTO sources (answer_id, page_id, url, role, rank) SELECT ?, id, url, 'cited', ? "
                    "FROM pages WHERE id = ?", (a, rank, page))
    light.answers(con, [a], light.load(con))


def test_a_page_that_only_a_later_reading_cites_is_no_new_citation(con):
    """It is fetched, but nothing is paid for a reply that was read before."""
    known, seen, unseen = (builders.page(con, f"{name}.example") for name in ("known", "seen", "unseen"))
    cite(con, known)
    read_again(con, con.execute("SELECT id FROM replies").fetchone()[0], known, seen, unseen)
    texts = {page: builders.version(con, page, HALL + LONG) for page in (known, seen, unseen)}
    assert the(con, "page", texts[known]) == (1, "v1", None, None)     # the first reading is still owed it
    assert the(con, "page", texts[seen]) is None and the(con, "page", texts[unseen]) is None
    cite(con, seen)
    assert the(con, "page", texts[seen]) == (1, "v1", None, None)


def test_a_page_first_cited_by_another_address_is_still_owed(con):
    page, main = builders.page(con, "old.example"), builders.page(con, "main.example")
    cite(con, page)
    con.execute("UPDATE pages SET alias_of = ?, status = 'alias' WHERE id = ?", (main, page))
    read_again(con, con.execute("SELECT id FROM replies").fetchone()[0], main)
    assert the(con, "page", builders.version(con, main, HALL + LONG)) == (1, "v1", None, None)


def test_a_new_citation_holds_its_text_before_it_is_marked(con, monkeypatch):
    page, text_id = text(con)
    did, lock, mark = [], false_matches.lock, marks.mark
    monkeypatch.setattr(false_matches, "lock", lambda c, t, keys: (did.append(("hold", t, set(keys))),
                                                                   lock(c, t, keys))[1])
    monkeypatch.setattr(marks, "mark", lambda c, t, ids, new=(), request=None: (
        did.append(("mark", t, bool(new))), mark(c, t, ids, new, request))[1])
    cite(con, page)
    at = did.index(("mark", "page", True))
    assert ("hold", "page", {text_id}) in did[:at]


def test_the_mark_of_a_reply_read_again_is_the_one_it_had(con):
    """Through the code that reads replies: once when it arrives, then on request, with the same text."""
    raw = {"results": [{"json": {"markdown_text": f"{HALL} is lovely.", "response_text": f"{HALL} is lovely.",
                                 "citations": []}}]}
    builders.received(con, builders.collection(con), raw, engine="gemini")
    assert reading.read_received(con) == {"read": 1}
    assert [tuple(r) for r in con.execute("SELECT needed, wanted_version FROM marks")] == [(1, "v1")]
    assert builders.read_again(con)["read"] == 1
    assert [tuple(r) for r in con.execute("SELECT needed, wanted_version, waits FROM marks")] == [(1, "v1", 0)]
    assert con.execute("SELECT m.answer_id FROM marks m JOIN replies r ON r.answer_id = m.answer_id").fetchall()[0][0] == 2


# ---- In step ---------------------------------------------------------------------------------------------------------

@ITEMS
def test_a_brand_edit_and_a_redo_put_out_of_step_only_what_sends_the_brands(con, item_type):
    ct.switch_analysis(con, ED, "plain", [1], True)
    item = record(con, item_type, f"{HALL} beside the Zeta Arboretum.")
    for name in ("tone", "plain"):
        output(con, item_type, item, name)
    ct.save_brand(con, ED, "Zeta Arboretum", "competitor", ["zeta arboretum"])
    assert counts(con, item_type, item) == ("v1", 0)                      # an edit reaches no past record by itself
    builders.light_again(con)
    assert counts(con, item_type, item) == ("v1", 1) and counts(con, item_type, item, "plain") == ("v1", 0)
    ct.delete_brand(con, ED, "Zeta Arboretum")
    builders.light_again(con)
    assert counts(con, item_type, item) == ("v1", 0)                      # it gives again what was sent


def test_what_a_version_names_decides_what_is_compared():
    ctx = {"content": "c", "question": "q", "brands_found": "x", "brands_found_list": ["x"]}
    other = {**ctx, "brands_found": "y", "brands_found_list": ["y"]}

    def d(prompt="", message="{{content}}", schema=None):
        return {"prompt": prompt, "config": {"message": {"answer": message, "page": "{{question}}"}}, "schema": schema or {}}

    def differ(definition):
        return marks.input_hash(definition, "answer", ctx) != marks.input_hash(definition, "answer", other)
    assert not differ(d())
    assert differ(d(prompt="{{brands_found}}")) and differ(d(message="{{brands_found}}"))
    assert differ(d(schema={"items": {"enum": "{{brands_found_list}}"}}))


# ---- Set by hand -----------------------------------------------------------------------------------------------------

@ITEMS
def test_a_version_set_by_hand_counts_through_a_new_version_and_a_redo(con, item_type):
    item = record(con, item_type)
    output(con, item_type, item)
    new_version(con, "v2")
    output(con, item_type, item, version="v2")
    assert counts(con, item_type, item) == ("v2", 0)
    assert marks.pin(con, ED, "tone", item_type, item, "v1") and not marks.pin(con, ED, "tone", item_type, item, "v1")
    new_version(con, "v3")
    output(con, item_type, item, version="v3")
    builders.light_again(con)
    assert counts(con, item_type, item) == ("v1", 0)
    assert marks.pin(con, ED, "tone", item_type, item, None)
    assert counts(con, item_type, item) == ("v3", 0)
    logged = [(json.loads(r[0])["pinned_version"], json.loads(r[1])["pinned_version"], r[2]) for r in con.execute(
        "SELECT old, new, editor FROM config_changes WHERE table_name = 'marks' ORDER BY id")]
    assert logged == [(None, "v1", ED), ("v1", None, ED)]


def test_a_version_without_an_output_cannot_be_set_by_hand(con):
    a = record(con, "answer")
    with pytest.raises(ct.ConfigError, match="no output of version v1"):
        marks.pin(con, ED, "tone", "answer", a, "v1")
    with pytest.raises(ct.ConfigError, match="no mark"):
        marks.pin(con, ED, "plain", "answer", a, "v1")


# ---- How far a mark is -----------------------------------------------------------------------------------------------

STATES = {"not needed": lambda c, i, m: c.execute("UPDATE marks SET needed = 0 WHERE id = ?", (m,)),
          "waiting for OK": lambda c, i, m: request(c, *i),
          "declined": lambda c, i, m: request(c, *i, declined_at=ct.now()),
          "due": lambda c, i, m: (request(c, *i, approved_at=ct.now()), c.execute("UPDATE marks SET waits = 0 WHERE id = ?", (m,))),
          "under way": lambda c, i, m: job(c, i, m, "queued"),
          "failed": lambda c, i, m: job(c, i, m, "failed", last_error="why"),
          "done": lambda c, i, m: output(c, *i)}


def job(con, item, mark_id, status, version="v1", **more):
    return builders.job(con, f"analyse_{item[0]}", str(mark_id), version, status, **more)


@ITEMS
@pytest.mark.parametrize("state", STATES)
def test_a_mark_has_one_state(con, item_type, state):
    item = record(con, item_type)
    mark_id, now = con.execute("SELECT mark_id, state FROM mark_states").fetchone()
    assert now == "due"
    STATES[state](con, (item_type, item), mark_id)
    row = con.execute("SELECT state, reason, other_version FROM mark_states").fetchone()
    assert tuple(row) == (state, "why" if state == "failed" else None, 0)


@ITEMS
def test_a_mark_tells_the_output_that_counts_as_the_figures_do(con, item_type):
    """mark_states finds it by itself, not through current_outputs."""
    item = record(con, item_type)

    def same():
        states, figures = ([tuple(r) for r in con.execute(
            f"SELECT mark_id, output_id, version, out_of_step FROM {view} WHERE output_id IS NOT NULL")]
            for view in ("mark_states", "current_outputs"))
        return states == figures

    def seen():
        return tuple(con.execute("SELECT version, other_version FROM mark_states").fetchone())
    output(con, item_type, item)
    new_version(con, "v2")
    assert same() and seen() == ("v1", 0)
    output(con, item_type, item, version="v2")
    assert same() and seen() == ("v2", 0)
    marks.pin(con, ED, "tone", item_type, item, "v1")
    assert same() and seen() == ("v1", 1)
    con.execute("UPDATE marks SET needed = 0")
    assert same() and seen() == (None, 0)


def test_the_marks_are_read_once_for_their_states(con):
    """However many there are and whatever the database knows of them: joined with themselves, a plan made without
    statistics compares each with each."""
    if db.is_postgres():
        plan = [r[0] for r in con.execute("EXPLAIN SELECT * FROM mark_states")]
        assert sum(bool(re.search(r"Scan.* on marks", line)) for line in plan) == 1, plan
    else:
        plan = [r[3] for r in con.execute("EXPLAIN QUERY PLAN SELECT * FROM mark_states")]
        assert sum(bool(re.match(r"(SCAN|SEARCH) (TABLE )?(m|marks)\b", line)) for line in plan) == 1, plan


@ITEMS
def test_a_queued_job_finds_its_mark_by_its_id(con, item_type):
    """Not by a join with every mark, which a plan made without statistics may walk through for every job."""
    record(con, item_type)
    wanted = f"SELECT id FROM jobs WHERE {jobqueue.TASKS[marks.TASKS[item_type]]['wanted']}"
    if db.is_postgres():
        con.execute("SET LOCAL enable_seqscan = off")   # so few marks are quicker read whole: can the index be used?
        plan = [r[0] for r in con.execute(f"EXPLAIN {wanted}")]
        assert any("using marks_pkey on marks" in line for line in plan), plan
        assert not any(re.search("Join|Loop", line) for line in plan), plan
    else:
        plan = [r[3] for r in con.execute(f"EXPLAIN QUERY PLAN {wanted}")]
        assert any(line.startswith("SEARCH m USING INTEGER PRIMARY KEY") for line in plan), plan


@ITEMS
def test_a_job_made_again_that_fails_is_failed_and_its_output_counts(con, item_type):
    """On every page, and under Failed work."""
    item = record(con, item_type)
    output(con, item_type, item)
    con.execute("UPDATE jobs SET status = 'failed', last_error = 'why'")
    assert tuple(con.execute("SELECT state, reason, version FROM mark_states").fetchone()) == ("failed", "why", "v1")
    assert len(retries.failed(con)) == 1 and counts(con, item_type, item) == ("v1", 0)
    assert jobqueue.sweep(con, marks.TASKS[item_type], dry_run=True) == 0


@ITEMS
def test_a_job_of_another_version_is_not_the_marks(con, item_type):
    item = record(con, item_type)
    mark_id = con.execute("SELECT id FROM marks").fetchone()[0]
    output(con, item_type, item)
    con.execute("UPDATE marks SET wanted_version = 'v2'")
    new_version(con, "v2")
    assert tuple(con.execute("SELECT state, version, other_version FROM mark_states").fetchone()) == ("due", "v1", 1)
    for status in ("queued", "running", "waiting"):
        con.execute("DELETE FROM jobs WHERE version = 'v2'")
        job(con, (item_type, item), mark_id, status, "v2")
        assert con.execute("SELECT state FROM mark_states").fetchone()[0] == "under way"
    con.execute("UPDATE jobs SET status = 'skipped' WHERE version = 'v2'")
    assert con.execute("SELECT state FROM mark_states").fetchone()[0] == "due"
