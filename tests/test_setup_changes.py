"""What we changed ourselves between two compared windows (metrics.setup_changes(), definitions.setup_text()): which
runs count, which prompts and engines are reported, the sentence, the Overview page and the MCP server's get_metric.
Run with: .venv/bin/pytest"""
import json

import pytest
import streamlit as st
from conftest import DATABASES, database

from dashboard import definitions
from dashboard.queries import metrics as m
from mcpserver import tools
from storage import config_tables, db, health
from tasks import analyse

# Windows of 2 weeks: previous 2026-10-12 .. 2026-10-25, current 2026-10-26 .. 2026-11-08; one run a week.
F = m.Filters("oxylabs", "2026-11-08", 2)
DATES = ["2026-10-13", "2026-10-20", "2026-10-27", "2026-11-03"]
ENGINES = ("chatgpt", "gemini")
STEADY = (1, 2, 7)      # prompts asked in every run: two non-branded, one naming Orchard Hall
HALL, GATE = "Orchard Hall", "The Gatehouse"      # prompt 11 names The Gatehouse only


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        analyse.sync_definitions(c)
        c.execute("UPDATE prompt_analyses SET since = '2026-01-01'")
        c.commit()
        yield c


def add_run(con, date, prompts=STEADY, status="done", answers=None):
    """A run asking these prompts (numbers) on both engines, each answer `done` unless `answers` says otherwise:
    {(number, engine) or engine: status}."""
    run = con.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES (?, 'oxylabs', ?, ?) "
                      "RETURNING id", (date, date, status)).fetchone()[0]
    for number in prompts:
        for engine in ENGINES:
            came = (answers or {}).get((number, engine)) or (answers or {}).get(engine) or "done"
            con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no, status) "
                        "SELECT ?, id, ?, 'US', 1, ? FROM prompts WHERE number = ?", (run, engine, came, number))
    con.commit()
    return run


def changes(con, key="visibility", f=F):
    return m.setup_changes(con, f, key, "orchard_hall" if key == "headline_rate" else None)


def only_prompts(runs, **counts):
    return {"runs": runs, "prompts": [{"number": int(k[1:]), "runs": n} for k, n in counts.items()], "engines": []}


# ---- Which prompts and engines ---------------------------------------------------------------------------------------

def test_a_prompt_added_midway_is_reported_with_its_runs(con):
    for date, prompts in zip(DATES, (STEADY, STEADY, STEADY, (*STEADY, 3))):
        add_run(con, date, prompts)
    assert changes(con) == only_prompts(4, p3=1)
    for key in m.METRICS:
        assert changes(con, key) == only_prompts(4, p3=1), key


def test_nothing_is_said_when_everything_was_in_every_run(con):
    for date in DATES:
        add_run(con, date)
    assert [changes(con, key) for key in m.METRICS] == [None] * len(m.METRICS)


def test_a_failed_answer_is_no_change_and_an_engine_that_failed_for_a_run_is(con):
    for date in DATES[:3]:
        add_run(con, date)
    last = add_run(con, DATES[3], answers={(1, "gemini"): "failed", (2, "gemini"): "no_answer"})
    assert changes(con) is None
    con.execute("UPDATE responses SET status = 'failed' WHERE run_id = ? AND prompt_id = (SELECT id FROM prompts "
                "WHERE number = 1)", (last,))
    assert changes(con) is None                             # prompt 1 was asked, and prompt 2 brought Gemini back
    con.execute("UPDATE responses SET status = 'failed' WHERE run_id = ? AND engine = 'gemini'", (last,))
    assert changes(con) == {"runs": 4, "prompts": [], "engines": [{"engine": "gemini", "runs": 3}]}
    assert changes(con, f=m.Filters("oxylabs", F.end, 2, engines=("chatgpt",))) is None     # not among the chosen
    con.execute("UPDATE responses SET status = 'failed' WHERE run_id = ?", (last,))
    assert changes(con) is None                             # nothing came back: the run doesn't count


def test_a_prompt_switched_off_or_out_of_the_groups_is_no_change(con):
    for date, prompts in zip(DATES, ((*STEADY, 3, 5), (*STEADY, 3), STEADY, STEADY)):
        add_run(con, date, prompts)
    con.execute("UPDATE prompts SET active = 0 WHERE number = 3")
    assert changes(con) == only_prompts(4, p5=1)
    assert changes(con, f=m.Filters("oxylabs", F.end, 2, groups=("A",))) is None            # 5 is in group B


# ---- Which runs ------------------------------------------------------------------------------------------------------

def test_two_runs_on_one_day_are_two(con):
    add_run(con, DATES[0])
    add_run(con, DATES[2])
    add_run(con, DATES[2], prompts=(1, 7))                  # a run by hand, for a few prompts only
    assert changes(con) == only_prompts(3, p2=2)


@pytest.mark.parametrize("open_run", [{"status": "running"}, {"answers": {(1, "gemini"): "queued"}},
                                      {"status": "partial", "answers": {(1, "gemini"): "pending"}}])
def test_an_unfinished_run_is_not_counted(con, open_run):
    for date in DATES[:3]:
        add_run(con, date)
    late = add_run(con, DATES[3], (*STEADY, 3), **open_run)
    assert changes(con) is None
    con.execute("UPDATE runs SET status = 'done' WHERE id = ?", (late,))
    con.execute("UPDATE responses SET status = 'done' WHERE run_id = ?", (late,))
    assert changes(con) == only_prompts(4, p3=1)


def test_a_run_in_which_nothing_came_back_is_not_counted_for_its_prompts_either(con):
    for date, prompts in zip(DATES, (STEADY, (*STEADY, 3), (*STEADY, 3), (*STEADY, 3))):
        add_run(con, date, prompts)
    add_run(con, "2026-11-05", (*STEADY, 3), answers=dict.fromkeys(ENGINES, "failed"))
    assert changes(con) == only_prompts(4, p3=3)


def test_a_run_on_the_day_the_window_starts_is_in_it(con):
    assert F.window.start == "2026-10-26"                   # a Monday
    add_run(con, DATES[1])
    add_run(con, F.window.start, (*STEADY, 3))
    assert changes(con) == only_prompts(2, p3=1)


@pytest.mark.parametrize("key", ["visibility", "headline_rate"])
def test_whether_a_run_is_finished_is_asked_per_run_not_per_answer(con, key):
    """Asked in the query that reads the answers, it takes about a second on a database without statistics."""
    asked = []

    class Recorded:
        def execute(self, sql, params=()):
            asked.append(sql)
            return con.execute(sql, params)
    for date in DATES:
        add_run(con, date)
    m.setup_changes(Recorded(), F, key, "orchard_hall")
    rule = [sql for sql in asked if health.FINISHED in sql]
    assert len(rule) == 1 and "prompts" not in rule[0] and "r.engine" not in rule[0]


def test_a_window_without_a_counted_run_has_nothing_to_compare(con):
    assert changes(con) is None                             # no run at all
    add_run(con, DATES[2])
    add_run(con, DATES[3], (*STEADY, 3))
    assert changes(con) is None                             # none in the previous window
    add_run(con, "2026-10-11")                              # the day before it starts
    assert changes(con) is None
    first = add_run(con, DATES[0], status="running")
    assert changes(con) is None
    con.execute("UPDATE runs SET status = 'done' WHERE id = ?", (first,))
    assert changes(con) == only_prompts(3, p3=1)
    assert changes(con, f=m.Filters("oxylabs", "2026-11-22", 2)) is None                    # none in the current one


# ---- The base set is the metric's own --------------------------------------------------------------------------------

def test_a_new_branded_prompt_shows_where_branded_prompts_count(con):
    for date, prompts in zip(DATES, (STEADY, STEADY, STEADY, (*STEADY, 11))):
        add_run(con, date, prompts)
    new = only_prompts(4, p11=1)
    assert changes(con, "ai_answer_rate") == new and changes(con) is None
    hall, gate = m.with_perspective(con, F, HALL), m.with_perspective(con, F, GATE)
    assert changes(con, f=hall) == new                      # it doesn't name Orchard Hall
    assert changes(con, f=gate) is None and changes(con, "ai_answer_rate", gate) == new


def test_an_analysis_switched_on_midway_shows_for_the_headline_only(con):
    for date in DATES:
        add_run(con, date)
    con.execute("UPDATE prompt_analyses SET since = ? WHERE prompt_id = (SELECT id FROM prompts WHERE number = 2)",
                (DATES[2],))                                # the run of that day included
    assert changes(con, "headline_rate") == only_prompts(4, p2=2)
    assert [k for k in m.METRICS if changes(con, k)] == ["headline_rate"]
    con.execute("UPDATE prompt_analyses SET since = ?", (DATES[2],))
    assert changes(con, "headline_rate") is None            # nothing analysed in the previous window: no comparison


# ---- The sentence ----------------------------------------------------------------------------------------------------

def said(prompts=(), engines=(), key="visibility", runs=7):
    text = definitions.setup_text({"runs": runs, "prompts": [{"number": n, "runs": r} for n, r in prompts],
                                   "engines": [{"engine": e, "runs": r} for e, r in engines]}, key)
    start, end = "**Our own set-up changed between these two windows:** ", ". Part of a change can come from that."
    assert text.startswith(start) and text.endswith(end)
    return text[len(start):-len(end)]


def test_the_sentence():
    five = [(n, 2) for n in range(14, 19)]
    assert definitions.setup_text(None, "visibility") is None
    assert said(five, [("chatgpt", 6)]) == ("prompts #14 to #18 were asked in 2 of 7 runs; "
                                            "ChatGPT answered in 6 of 7 runs")
    assert said([(3, 2), (9, 4), *five]) == ("prompts #3, #14 to #18 were asked in 2 of 7 runs; "
                                             "prompt #9 was asked in 4 of 7 runs")
    assert said([(1, 2), (2, 2), (7, 2)]) == "prompts #1, #2, #7 were asked in 2 of 7 runs"      # a range from three on
    assert said([(1, 2), (2, 2), (3, 2)]) == "prompts #1 to #3 were asked in 2 of 7 runs"
    assert said([(3, 1)]) == "prompt #3 was asked in 1 of 7 runs"
    assert said(five, key="headline_rate") == "prompts #14 to #18 were analysed in 2 of 7 runs"
    assert said(engines=[("google_ai_mode", 6)]) == "Google AI Mode answered in 6 of 7 runs"


def test_the_sentence_stops_after_five_groups():
    counts = [(1, 1), (3, 2), (5, 3), (7, 4), (9, 5)]
    assert said(counts).count("asked in") == 5 and "more" not in said(counts)
    text = said([*counts, (11, 6), (12, 6), (13, 7)], [("gemini", 6)], runs=8)
    assert text.count("asked in") == 5 and "#11" not in text
    assert text.endswith("prompt #9 was asked in 5 of 8 runs; and 3 more prompts; Gemini answered in 6 of 8 runs")
    assert said([*counts, (11, 6)]).endswith("; and 1 more prompt")


# ---- Where it shows --------------------------------------------------------------------------------------------------

def test_get_metric_gives_it_in_mode_compare_only(con):
    for date, prompts in zip(DATES, (STEADY, STEADY, STEADY, (*STEADY, 3))):
        add_run(con, date, prompts)
    ask = dict(end=F.end, weeks=2)
    got = tools.get_metric(con, "visibility", **ask)["setup_changes"]
    assert got == {**only_prompts(4, p3=1), "text": definitions.setup_text(changes(con), "visibility")}
    assert json.loads(json.dumps(got)) == got
    head = tools.get_metric(con, "headline_rate", **ask)["setup_changes"]
    assert "prompt #3 was analysed in 1 of 4 runs" in head["text"]
    for mode in ("window", "trend"):
        assert "setup_changes" not in tools.get_metric(con, "visibility", mode=mode, **ask)
    con.execute("UPDATE prompts SET active = 0 WHERE number = 3")
    assert tools.get_metric(con, "visibility", **ask)["setup_changes"] is None


def lines(tmp_path, monkeypatch, perspective=None):
    """The set-up lines of the Overview page."""
    from streamlit.testing.v1 import AppTest

    import config
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")

    def page(perspective):
        from dashboard.queries import metrics as m
        from dashboard.views import overview
        from storage import db
        con = db.connect_readonly()
        f = m.with_perspective(con, m.Filters("oxylabs", "2026-11-08", 2), perspective)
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
        add_run(con, date)
    last = add_run(con, DATES[3])
    hall = con.execute("SELECT id FROM brands WHERE name = ?", (HALL,)).fetchone()[0]
    con.execute("INSERT INTO mentions (response_id, brand_id, first_pos, first_char, mention_count) "
                "SELECT MIN(id), ?, 1, 0, 1 FROM responses WHERE run_id = ?", (hall, last))   # the table needs a brand
    con.commit()
    assert lines(tmp_path, monkeypatch) == []

    def ask(number):
        con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no, status) "
                    "SELECT ?, id, 'chatgpt', 'US', 1, 'done' FROM prompts WHERE number = ?", (last, number))
        con.commit()
    ask(3)
    everywhere = definitions.setup_text(changes(con), "visibility")
    assert lines(tmp_path, monkeypatch) == [everywhere] * 2                    # the tiles', then the table's
    ask(8)                                                                     # names Orchard Hall
    con.execute("UPDATE prompt_analyses SET since = ? WHERE prompt_id = (SELECT id FROM prompts WHERE number = 2)",
                (DATES[2],))
    con.commit()
    label = m.report(con, config_tables.main_analysis(con))["headline"]["label"]
    assert lines(tmp_path, monkeypatch) == [
        everywhere, f"{label}: " + definitions.setup_text(changes(con, "headline_rate"), "headline_rate"),
        "AI answer rate: " + definitions.setup_text(changes(con, "ai_answer_rate"), "ai_answer_rate"), everywhere]
    assert "prompts #3, #8 were asked in 1 of 4 runs" in lines(tmp_path, monkeypatch)[2]
    assert lines(tmp_path, monkeypatch, GATE)[0].count("#3, #8") == 1          # 8 names another of our brands
