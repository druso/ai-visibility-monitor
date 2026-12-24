"""An analysis read on branded prompts and per prompt (docs/llm_analysis.md, "Results"): the queries, the Analysis
explorer, Examples, Perception and the MCP tools. On the fixture of tests/metrics_db.py plus `visit_verdict`, an
answers-only analysis with two lists (objections, strengths), and more answers to the branded prompts.
Run with: DATABASE_URL= .venv/bin/pytest"""
import json

import metrics_db
import pytest
import streamlit as st
from test_mcp import call, error

from analysis import apply_config
from dashboard.queries import analyses as qa
from dashboard.queries import metrics as m
from storage import config_tables as ct
from storage import db

F = m.Filters("oxylabs", "2026-11-08", 4)
NAME = "visit_verdict"
END = {"analysis": NAME, "end": "2026-11-08"}


def _listed(enum, values):
    return {"type": "array", "items": {"type": "object", "properties": {
        enum: {"type": "string", "enum": values}, "quote": {"type": "string"}}}}


SCHEMA = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["recommended", "mixed", "advised_against"]},
    "objections": _listed("objection", ["price", "crowds"]),
    "strengths": _listed("strength", ["roses", "tea_room"]),
    "themes": {"type": "array", "items": {"type": "string"}}}}
REPORT = {"headline": {"field": "verdict", "value": "recommended", "label": "Recommended rate"},
          "risks": {"field": "objections", "enum": "objection", "quote": "quote"},
          "strengths": {"field": "strengths", "enum": "strength", "quote": "quote"}}


@pytest.fixture(scope="module")
def path(tmp_path_factory):
    """Non-branded: A1 recommended. Branded prompt 7: recommended (roses), mixed (price, tea room); prompt 8: mixed."""
    p = tmp_path_factory.mktemp("branded") / "t.db"
    c = metrics_db.build(p)
    c.execute("INSERT INTO analyses (name, version, is_current, config, prompt, schema) VALUES (?, 'v', 1, ?, '', ?)",
              (NAME, json.dumps({"applies_to": ["answer"], "trigger": {"brands": ["Orchard Hall"]}}),
               json.dumps(SCHEMA)))
    c.execute("INSERT INTO prompt_analyses (prompt_id, analysis, since) SELECT id, ?, '2026-01-01' FROM prompts",
              (NAME,))
    ct.set_setting(c, "test", f"report.{NAME}", REPORT)
    run, a1 = c.execute("SELECT run_id, id FROM responses WHERE answer_md LIKE 'Visit the Orchard%'").fetchone()
    b1 = c.execute("SELECT id FROM responses WHERE answer_md LIKE 'The Orchard Hall is in%'").fetchone()[0]
    prompt = dict(c.execute("SELECT number, id FROM prompts").fetchall())
    job = c.execute("SELECT id FROM jobs").fetchone()[0]

    def answer(number, sample, text):
        return c.execute("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no, status, answer_md, "
                         "extracted_hash) VALUES (?, ?, 'gemini', 'US', ?, 'done', ?, 'h') RETURNING id",
                         (run, prompt[number], sample, text)).fetchone()[0]

    def result(resp, verdict, entries=(), theme="visits"):
        rid = c.execute("INSERT INTO analysis_results (analysis, version, item_type, response_id, job_id, model, "
                        "status, output) VALUES (?, 'v', 'answer', ?, ?, 'm', 'ok', '{}') RETURNING id",
                        (NAME, resp, job)).fetchone()[0]
        rows = [("", 0, "verdict", 0, verdict), ("themes", 0, "", 1, theme)]
        for record, enum, value, quote in entries:
            rows += [(record, 1, enum, 0, value), (record, 1, "quote", 0, quote)]
        c.executemany("INSERT INTO analysis_fields (result_id, record, position, field, n, value) "
                      "VALUES (?, ?, ?, ?, ?, ?)", [(rid, *r) for r in rows])

    result(a1, "recommended")
    result(b1, "recommended", [("strengths", "strength", "roses", "the roses are a joy")], theme="families")
    result(answer(7, 50, "Orchard Hall is lovely but dear."), "mixed",
           [("objections", "objection", "price", "but dear"), ("strengths", "strength", "tea_room", "lovely")])
    result(answer(8, 51, "Orchard Hall costs 20 crowns."), "mixed")
    c.commit()
    apply_config(c)   # the new answers' brand mentions
    c.close()
    return p


@pytest.fixture
def con(path):
    c = db.connect_readonly(path)
    yield c
    c.close()


# ---- Per prompt ----------------------------------------------------------------------------------------------------

def test_by_prompt_counts_each_value_over_the_prompts_analysed_answers(con):
    kw = {"values": SCHEMA["properties"]["verdict"]["enum"]}
    d = qa.by_prompt(con, F, NAME, "", "verdict", branded=1, **kw)
    assert [(r.number, r.prompt, r.n, r.counts) for r in d.itertuples()] == [
        (7, "Is Orchard Hall worth it?", 2, {"recommended": 1, "mixed": 1, "advised_against": 0}),
        (8, "How much does Orchard Hall cost?", 1, {"recommended": 0, "mixed": 1, "advised_against": 0})]
    pooled = qa.distribution(con, F, NAME, "", "verdict", branded=1, **kw).set_index("value")
    assert {v: sum(n[v] for n in d["counts"]) for v in kw["values"]} == pooled["k"].to_dict()
    assert d["n"].sum() == pooled["n"].iloc[0] == 3
    default = qa.by_prompt(con, F, NAME, "", "verdict", **kw)
    assert [(r.number, r.n, r.counts["recommended"]) for r in default.itertuples()] == [(1, 1, 1)]
    assert qa.by_prompt(con, m.Filters("oxylabs", "2026-01-04", 4), NAME, "", "verdict", **kw).empty


# ---- MCP -----------------------------------------------------------------------------------------------------------

def test_mcp_analysis_reads_the_prompts_asked_for(path):
    default = call(path, "get_analysis", field="verdict", **END)
    assert default["filters"]["prompts"] == "non-branded"
    assert [(r["value"], r["k"], r["n"]) for r in default["rates"]["rows"]][0] == ("recommended", 1, 1)
    out = call(path, "get_analysis", field="verdict", prompts="branded", **END)
    assert out["filters"]["prompts"] == "branded"
    assert {r["value"]: (r["k"], r["n"]) for r in out["rates"]["rows"]} == {
        "recommended": (1, 3), "mixed": (2, 3), "advised_against": (0, 3)}
    strengths = call(path, "get_analysis", field="strengths", prompts="branded", **END)
    assert {q["quote"] for q in strengths["quotes"]["rows"]} == {"the roses are a joy", "lovely"}
    themes = call(path, "get_analysis", field="themes", prompts="branded", **END)
    assert {r["value"]: r["k"] for r in themes["rates"]["rows"]} == {"visits": 2, "families": 1}
    fields = call(path, "get_analysis", prompts="branded", **END)
    assert fields["coverage"] == {"answers": 3, "analysed": 3, "ok": 3, "eligible": 3}
    assert fields["report"]["strengths"] == REPORT["strengths"]


def test_mcp_analysis_per_prompt(path):
    out = call(path, "get_analysis", field="verdict", by="prompt_id", prompts="branded", **END)
    assert [(r["number"], r["n"], r["counts"]["mixed"]) for r in out["by_prompt"]["rows"]] == [(7, 2, 1), (8, 1, 1)]
    assert "rates" not in out
    assert [r["number"] for r in call(path, "get_analysis", field="verdict", by="prompt_id", **END)["by_prompt"]["rows"]
            ] == [1]


def test_mcp_examples_read_the_prompts_asked_for(path):
    field = {"kind": "field", "field": "verdict", "value": "mixed", **END}
    assert call(path, "get_examples", **field)["total"] == 0
    out = call(path, "get_examples", prompts="branded", **field)
    assert out["filters"]["prompts"] == "branded" and sorted(r["number"] for r in out["rows"]) == [7, 8]
    brand = {"kind": "brand", "brand": "Orchard Hall", "end": "2026-11-08"}
    assert {r["number"] for r in call(path, "get_examples", **brand)["rows"]} == {1}
    assert {r["number"] for r in call(path, "get_examples", prompts="branded", **brand)["rows"]} == {7, 8}
    assert call(path, "get_examples", kind="citation", end="2026-11-08")["filters"]["prompts"] == "non-branded"


@pytest.mark.parametrize("tool, args, says", [
    ("get_examples", {"kind": "citation", "prompts": "branded"}, "non-branded prompts only"),
    ("get_examples", {"kind": "field", "field": "prominence", "value": "key", "item_type": "page",
                      "prompts": "branded"}, "answers only"),
    ("get_analysis", {"item_type": "page", "prompts": "branded"}, "answers only"),
    ("get_analysis", {"by": "prompt_id"}, "needs an enum"),
    ("get_analysis", {"by": "prompt_id", "field": "prominence", "item_type": "page"}, "on answers"),
    ("get_analysis", {"by": "prompt_id", "field": "risks"}, "enum fields: ['prominence', 'sentiment']"),
])
def test_mcp_refuses_what_has_no_such_reading(path, tool, args, says):
    assert says in error(path, tool, **args)


# ---- The report settings -------------------------------------------------------------------------------------------

def test_strengths_is_checked_like_risks():
    assert ct.report_problems(REPORT) == []
    assert ct.report_problems({"strengths": {"field": "strengths"}}) == ["strengths needs enum"]
    assert ct.report_problems({"strengths": "roses"}) == ["strengths must be a mapping (field: …, enum: …)"]
    assert ct.report_problems({"strengths": {**REPORT["strengths"], "quote": ["a"]}}) == [
        "strengths.quote must be a text"]


# ---- Pages ---------------------------------------------------------------------------------------------------------

@pytest.fixture
def page(path, tmp_path, monkeypatch):
    """page(view, **state): the view run on the fixture, with its links to Examples stored in state["opened"]."""
    from streamlit.testing.v1 import AppTest

    import config
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.setattr(config, "DATABASE_URL", None)

    def run(view, **state):
        script = tmp_path / f"{view}.py"
        script.write_text(
            "import streamlit as st\nfrom dashboard.queries import metrics as m\n"
            f"from dashboard.views import common, {view}\n"
            "common.PAGES['examples'] = None\n"
            "common.go = lambda path, **s: st.session_state.update(opened=s['examples_preset'])\n"
            f"{view}.render(m.Filters('oxylabs', '2026-11-08', 4))\n")
        at = AppTest.from_file(str(script), default_timeout=60)
        for k, v in state.items():
            at.session_state[k] = v
        return at.run()
    from dashboard.views import common
    monkeypatch.setattr(common, "PAGES", {})
    monkeypatch.setattr(common, "go", common.go)
    st.cache_data.clear()
    yield run
    st.cache_data.clear()


def test_the_explorer_reads_the_chosen_prompts_and_links_with_them(page):
    at = page("explorer", ex_analysis=NAME)
    assert not at.exception
    assert at.radio(key="ex_prompts").value == 0
    assert "to non-branded prompts); 1 analysed so far" in at.caption[0].value
    at.radio(key="ex_prompts").set_value(1).run()
    assert not at.exception
    assert "to branded prompts); all analysed · 3 in" in at.caption[0].value
    at.button(key="ex_explorer_verdict").click().run()
    assert at.session_state["opened"] == {"kind": "field", "analysis": NAME, "field": "verdict", "item_type": "answer",
                                          "branded": 1}


def test_the_explorer_offers_no_prompts_choice_on_pages(page):
    at = page("explorer", ex_analysis="orchard_hall", ex_items="page")
    assert not at.exception and "ex_prompts" not in {r.key for r in at.radio}


def test_examples_offers_the_values_of_the_chosen_prompts(page):
    preset = {"kind": "field", "analysis": NAME, "field": "themes", "item_type": "answer"}
    assert page("examples", examples_preset={**preset, "branded": 0}).selectbox(key="ex_value").options == ["visits"]
    at = page("examples", examples_preset={**preset, "branded": 1})
    assert not at.exception and at.selectbox(key="ex_value").options == ["visits", "families"]


def test_perception_of_an_answers_only_analysis(page):
    at = page("perception", perception_analysis=NAME)
    assert not at.exception, [e.value for e in at.exception]
    assert [s.value for s in at.subheader] == ["AI answers", "Brand description: branded prompts"]
    assert not any("cited page" in c.value for c in at.caption)
    texts = [x.value for x in at.markdown]
    assert "**objections**: share of items raising each" in texts
    assert "**strengths**: share of items giving each" in texts
    assert [d.value.values.tolist() for d in at.dataframe] == [
        [[1, "What are the best gardens in Valdoria right now?", 1, 0, 0, 1]],
        [[7, "Is Orchard Hall worth it?", 1, 1, 0, 2], [8, "How much does Orchard Hall cost?", 0, 1, 0, 1]]]
    assert any("the roses are a joy" in c.value for c in at.caption)
    at.button(key="ex_answer1_strengths_roses").click().run()
    assert at.session_state["opened"] == {"kind": "field", "analysis": NAME, "field": "strengths", "value": "roses",
                                          "item_type": "answer", "branded": 1}


def test_perception_keeps_both_columns_for_an_analysis_of_pages_too(page):
    at = page("perception", perception_analysis="orchard_hall")
    assert not at.exception
    assert [s.value for s in at.subheader][:2] == ["AI answers", "Cited pages"]
