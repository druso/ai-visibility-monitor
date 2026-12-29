"""What we changed ourselves between two compared windows (windows.setup_changes(), definitions.setup_text()): which
collections count, which prompts and engines are reported, the sentence, the Overview page and the MCP server's get_metric.
Run with: .venv/bin/pytest"""
import json

import builders
import pytest
import streamlit as st
from conftest import DATABASES, database

from analysis import light
from figures import basis, definitions, metrics, windows
from mcpserver import tools
from storage import config_tables, db
from tasks import analyse

# Windows of 2 weeks: previous 2026-10-12 .. 2026-10-25, current 2026-10-26 .. 2026-11-08; one collection a week.
F = basis.Filters("oxylabs", "2026-11-08", 2)
DATES = ["2026-10-13", "2026-10-20", "2026-10-27", "2026-11-03"]
ENGINES = ("chatgpt", "gemini")
STEADY = (1, 2, 7)      # prompts asked in every collection: two non-branded, one naming Orchard Hall
HALL, GATE = "Orchard Hall", "The Gatehouse"      # prompt 11 names The Gatehouse only


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        analyse.sync_definitions(c)
        c.commit()
        yield c


def switched_on(con, date, number=None):
    """The analyses of the prompt (all of them without a number) were switched on that day."""
    con.execute("INSERT INTO config_changes (at, editor, table_name, key, new) SELECT ?, 'tester', 'prompt_analyses', "
                "CAST(a.prompt_id AS TEXT) || ':' || a.analysis, '{}' FROM prompt_analyses a JOIN prompts p "
                "ON p.id = a.prompt_id WHERE p.number = COALESCE(?, p.number)", (f"{date}T09:00:00+00:00", number))


def collect(con, date, prompts=STEADY, answers=None, **more):
    """A collection asking these prompts (numbers) on both engines, each answered unless `answers` says otherwise:
    {(number, engine) or engine: "no_answer" or the state of a reply without an answer}."""
    collection = builders.collection(con, date, **more)
    for number in prompts:
        for engine in ENGINES:
            came = (answers or {}).get((number, engine)) or (answers or {}).get(engine)
            if came in (None, "no_answer"):
                builders.answer(con, collection, number, engine, has_answer=int(came is None))
            else:
                builders.reply(con, collection, number, engine, came)
    con.commit()
    return collection


def fail(con, collection, where="1 = 1"):
    con.execute(f"UPDATE replies SET status = 'failed', answer_id = NULL WHERE collection_id = ? AND {where}",
                (collection,))


def changes(con, key="visibility", f=F):
    return windows.setup_changes(con, f, key, "orchard_hall" if key == "headline_rate" else None)


def only_prompts(total, **counts):
    return {"collections": total, "prompts": [{"number": int(k[1:]), "collections": n} for k, n in counts.items()], "engines": []}


# ---- Which prompts and engines ---------------------------------------------------------------------------------------

def test_a_prompt_added_midway_is_reported_with_its_collections(con):
    for date, prompts in zip(DATES, (STEADY, STEADY, STEADY, (*STEADY, 3))):
        collect(con, date, prompts)
    assert changes(con) == only_prompts(4, p3=1)
    for key in metrics.METRICS:
        assert changes(con, key) == only_prompts(4, p3=1), key


def test_nothing_is_said_when_everything_was_in_every_collection(con):
    for date in DATES:
        collect(con, date)
    assert [changes(con, key) for key in metrics.METRICS] == [None] * len(metrics.METRICS)


def test_a_failed_answer_is_no_change_and_an_engine_that_failed_for_a_collection_is(con):
    for date in DATES[:3]:
        collect(con, date)
    last = collect(con, DATES[3], answers={(1, "gemini"): "failed", (2, "gemini"): "no_answer"})
    assert changes(con) is None
    fail(con, last, "prompt_id = (SELECT id FROM prompts WHERE number = 1)")
    assert changes(con) is None                             # prompt 1 was asked, and prompt 2 brought Gemini back
    fail(con, last, "engine = 'gemini'")
    assert changes(con) == {"collections": 4, "prompts": [], "engines": [{"engine": "gemini", "collections": 3}]}
    assert changes(con, f=basis.Filters("oxylabs", F.end, 2, engines=("chatgpt",))) is None     # not among the chosen
    fail(con, last)
    assert changes(con) is None                             # nothing came back: the collection doesn't count


def test_a_prompt_switched_off_is_a_change_and_one_out_of_the_groups_is_not(con):
    """The answers to a prompt switched off since stay in the figures."""
    for date, prompts in zip(DATES, ((*STEADY, 3, 5), (*STEADY, 3), STEADY, STEADY)):
        collect(con, date, prompts)
    con.execute("UPDATE prompts SET active = 0 WHERE number = 3")
    assert changes(con) == only_prompts(4, p3=2, p5=1)
    assert changes(con, f=basis.Filters("oxylabs", F.end, 2, groups=("A",))) == only_prompts(4, p3=2)   # 5 is in group B


# ---- Which collections ------------------------------------------------------------------------------------------------------

def test_two_collections_on_one_day_are_two(con):
    collect(con, DATES[0])
    collect(con, DATES[2])
    collect(con, DATES[2], prompts=(1, 7), kind="manual")   # by hand, for a few prompts only
    assert changes(con) == only_prompts(3, p2=2)


@pytest.mark.parametrize("still", ["queued", "pending", "received"])
def test_a_collection_under_way_is_not_counted(con, still):
    for date in DATES[:3]:
        collect(con, date)
    late = collect(con, DATES[3], (*STEADY, 3), {(1, "gemini"): still}, ended_at=None)
    assert changes(con) is None
    con.execute("UPDATE collections SET ended_at = ? WHERE id = ?", (DATES[3], late))
    assert changes(con) == only_prompts(4, p3=1)


def test_a_collection_in_which_nothing_came_back_is_not_counted_for_its_prompts_either(con):
    for date, prompts in zip(DATES, (STEADY, (*STEADY, 3), (*STEADY, 3), (*STEADY, 3))):
        collect(con, date, prompts)
    collect(con, "2026-11-05", (*STEADY, 3), answers=dict.fromkeys(ENGINES, "failed"))
    assert changes(con) == only_prompts(4, p3=3)


def test_a_collection_on_the_day_the_window_starts_is_in_it(con):
    assert F.window.start == "2026-10-26"                   # a Monday
    collect(con, DATES[1])
    collect(con, F.window.start, (*STEADY, 3))
    assert changes(con) == only_prompts(2, p3=1)


def test_a_window_without_a_counted_collection_has_nothing_to_compare(con):
    assert changes(con) is None                             # no collection at all
    collect(con, DATES[2])
    collect(con, DATES[3], (*STEADY, 3))
    assert changes(con) is None                             # none in the previous window
    collect(con, "2026-10-11")                              # the day before it starts
    assert changes(con) is None
    first = collect(con, DATES[0], ended_at=None)
    assert changes(con) is None
    con.execute("UPDATE collections SET ended_at = ? WHERE id = ?", (DATES[0], first))
    assert changes(con) == only_prompts(3, p3=1)
    assert changes(con, f=basis.Filters("oxylabs", "2026-11-22", 2)) is None                    # none in the current one


# ---- The base set is the metric's own --------------------------------------------------------------------------------

def test_a_new_branded_prompt_shows_where_branded_prompts_count(con):
    for date, prompts in zip(DATES, (STEADY, STEADY, STEADY, (*STEADY, 11))):
        collect(con, date, prompts)
    new = only_prompts(4, p11=1)
    assert changes(con, "ai_answer_rate") == new and changes(con) is None
    hall, gate = basis.with_perspective(con, F, HALL), basis.with_perspective(con, F, GATE)
    assert changes(con, f=hall) == new                      # it doesn't name Orchard Hall
    assert changes(con, f=gate) is None and changes(con, "ai_answer_rate", gate) == new


def test_an_analysis_switched_on_midway_shows_for_the_headline_only(con):
    for date in DATES:
        collect(con, date)
    switched_on(con, DATES[2], 2)                           # the collection of that day included
    assert changes(con, "headline_rate") == only_prompts(4, p2=2)
    assert [k for k in metrics.METRICS if changes(con, k)] == ["headline_rate"]
    switched_on(con, DATES[2])
    assert changes(con, "headline_rate") is None            # nothing analysed in the previous window: no comparison


# ---- The sentence ----------------------------------------------------------------------------------------------------

def said(prompts=(), engines=(), key="visibility", total=7):
    text = definitions.setup_text({"collections": total, "prompts": [{"number": n, "collections": r} for n, r in prompts],
                                   "engines": [{"engine": e, "collections": r} for e, r in engines]}, key)
    start, end = "**Our own set-up changed between these two windows:** ", ". Part of a change can come from that."
    assert text.startswith(start) and text.endswith(end)
    return text[len(start):-len(end)]


def test_the_sentence():
    five = [(n, 2) for n in range(14, 19)]
    assert definitions.setup_text(None, "visibility") is None
    assert said(five, [("chatgpt", 6)]) == ("prompts #14 to #18 were asked in 2 of 7 collections; "
                                            "ChatGPT answered in 6 of 7 collections")
    assert said([(3, 2), (9, 4), *five]) == ("prompts #3, #14 to #18 were asked in 2 of 7 collections; "
                                             "prompt #9 was asked in 4 of 7 collections")
    assert said([(1, 2), (2, 2), (7, 2)]) == "prompts #1, #2, #7 were asked in 2 of 7 collections"      # a range from three on
    assert said([(1, 2), (2, 2), (3, 2)]) == "prompts #1 to #3 were asked in 2 of 7 collections"
    assert said([(3, 1)]) == "prompt #3 was asked in 1 of 7 collections"
    assert said(five, key="headline_rate") == "prompts #14 to #18 were analysed in 2 of 7 collections"
    assert said(engines=[("google_ai_mode", 6)]) == "Google AI Mode answered in 6 of 7 collections"


def test_the_sentence_stops_after_five_groups():
    counts = [(1, 1), (3, 2), (5, 3), (7, 4), (9, 5)]
    assert said(counts).count("asked in") == 5 and "more" not in said(counts)
    text = said([*counts, (11, 6), (12, 6), (13, 7)], [("gemini", 6)], total=8)
    assert text.count("asked in") == 5 and "#11" not in text
    assert text.endswith("prompt #9 was asked in 5 of 8 collections; and 3 more prompts; Gemini answered in 6 of 8 collections")
    assert said([*counts, (11, 6)]).endswith("; and 1 more prompt")


# ---- Where it shows --------------------------------------------------------------------------------------------------

def test_get_metric_gives_it_in_mode_compare_only(con):
    for date, prompts in zip(DATES, (STEADY, STEADY, STEADY, (*STEADY, 3))):
        collect(con, date, prompts)
    ask = dict(end=F.end, weeks=2)
    got = tools.get_metric(con, "visibility", **ask)["setup_changes"]
    assert got == {**only_prompts(4, p3=1), "text": definitions.setup_text(changes(con), "visibility")}
    assert json.loads(json.dumps(got)) == got
    head = tools.get_metric(con, "headline_rate", **ask)["setup_changes"]
    assert "prompt #3 was analysed in 1 of 4 collections" in head["text"]
    for mode in ("window", "trend"):
        assert "setup_changes" not in tools.get_metric(con, "visibility", mode=mode, **ask)
    assert tools.get_metric(con, "visibility", end=DATES[1], weeks=1)["setup_changes"] is None


def lines(tmp_path, monkeypatch, perspective=None):
    """The set-up lines of the Overview page."""
    from streamlit.testing.v1 import AppTest

    import config
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")

    def page(perspective):
        from figures import basis
        from dashboard.views import overview
        from storage import db
        con = db.connect_readonly()
        f = basis.with_perspective(con, basis.Filters("oxylabs", "2026-11-08", 2), perspective)
        con.close()
        overview.render(f)
    st.cache_data.clear()
    try:
        at = AppTest.from_function(page, default_timeout=60, args=(perspective,)).run()
    finally:
        st.cache_data.clear()
    assert not at.exception, [e.value for e in at.exception]
    return [c.value.removeprefix(":material/tune: ") for c in at.caption if "Our own set-up changed" in c.value]


def test_the_overview_says_it_under_the_tiles_and_the_table(con, tmp_path, monkeypatch):
    for date in DATES[:3]:
        collect(con, date)
    last = collect(con, DATES[3])
    answer = con.execute("SELECT MIN(answer_id) FROM replies WHERE collection_id = ?", (last,)).fetchone()[0]
    con.execute("UPDATE answers SET answer_md = ? WHERE id = ?", (HALL, answer))
    light.answers(con, [answer], light.load(con))   # the table needs a brand
    con.commit()
    assert lines(tmp_path, monkeypatch) == []

    def ask(number):
        builders.answer(con, last, number)
        con.commit()
    ask(3)
    everywhere = definitions.setup_text(changes(con), "visibility")
    assert lines(tmp_path, monkeypatch) == [everywhere] * 2                    # the tiles', then the table's
    ask(8)                                                                     # names Orchard Hall
    switched_on(con, DATES[2], 2)
    con.commit()
    label = metrics.report(con, config_tables.main_analysis(con))["headline"]["label"]
    assert lines(tmp_path, monkeypatch) == [
        everywhere, f"{label}: " + definitions.setup_text(changes(con, "headline_rate"), "headline_rate"),
        "AI answer rate: " + definitions.setup_text(changes(con, "ai_answer_rate"), "ai_answer_rate"), everywhere]
    assert "prompts #3, #8 were asked in 1 of 4 collections" in lines(tmp_path, monkeypatch)[2]
    assert lines(tmp_path, monkeypatch, GATE)[0].count("#3, #8") == 1          # 8 names another of our brands
