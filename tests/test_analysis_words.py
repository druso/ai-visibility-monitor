"""No word of one analysis is in the core: what the pages, the MCP server and the report's checks say comes from the
analysis and its report settings. On both test worlds, whose analyses have different shapes (tests/worlds.py). The
rules themselves: tests/test_actions.py. Run with: .venv/bin/pytest"""
import ast
import json
import re
from pathlib import Path

import pytest
import streamlit as st
import yaml
from test_mcp import call

import config
import instance
import worlds
from figures import definitions
from llm import flatten
from storage import config_tables as ct
from storage import db

ROOT = Path(__file__).parent.parent
END = "2026-11-08"


@pytest.fixture(params=worlds.WORLDS)
def world(request, tmp_path, monkeypatch):
    with worlds.living_in(request.param) as w:
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
        con = db.connect(config.DB_PATH)
        worlds.build(con, w)
        con.close()
        st.cache_data.clear()
        yield w
        st.cache_data.clear()


def stored(world):
    con = db.connect()
    try:
        return ct.setting(con, f"report.{world.analysis}")
    finally:
        con.close()


def store(key, value):
    """Stored as it is, unchecked."""
    con = db.connect()
    con.execute("DELETE FROM settings WHERE key = ?", (key,))
    con.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    con.commit()
    con.close()
    st.cache_data.clear()


@pytest.fixture
def page(world, tmp_path):
    """page(view, **state): the settings app's page run on the world's database."""
    from streamlit.testing.v1 import AppTest

    def run(view, **state):
        script = tmp_path / f"{view}.py"
        script.write_text(f"from dashboard.views import {view}\n{view}.render()\n")
        at = AppTest.from_file(str(script), default_timeout=60)
        for k, v in state.items():
            at.session_state[k] = v
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        return at
    return run


def said(at):
    return "\n".join(str(x.value) for x in [*at.caption, *at.markdown, *at.info, *at.error, *at.warning])


def without(report, *path):
    """The report less one key."""
    out = json.loads(json.dumps(report))
    inner = out
    for k in path[:-1]:
        inner = inner[k]
    del inner[path[-1]]
    return out


# ---- get_actions ------------------------------------------------------------------------------

def test_the_tool_says_which_rules_are_off_without_a_settings_name(world):
    out = call(config.DB_PATH, "get_actions", end=END)
    assert out["not_in_this_list"] == [] and out["total"] == 9
    store(f"report.{world.analysis}", without(stored(world), "headline", "weak"))
    out = call(config.DB_PATH, "get_actions", end=END)
    said, = out["not_in_this_list"]
    assert said.startswith("lift_on_page (") and said.endswith("because nobody has set which values count as weak")
    assert out["total"] == 8 and "lift_on_page" not in out["actions_per_rule"]


def test_an_analysis_that_isnt_about_the_perspective_is_said(world):
    given = call(config.DB_PATH, "get_actions", end=END, perspective=world.sister)["not_in_this_list"]
    assert [x.split(" ")[0] for x in given] == ["lift_on_page", "counter_risk", "strengthen_page"], given
    assert all("no analysis of the cited pages is about us" in x for x in given)


def test_the_tools_read_either_analysis(world):
    main, = [a for a in call(config.DB_PATH, "get_data_model")["analyses"] if a["main"]]
    assert main["analysis"] == world.analysis
    for field in main["fields"]:
        if "items" not in field:
            call(config.DB_PATH, "get_figures", measures=[field["field"]], end=END)
        call(config.DB_PATH, "find_answers", columns=[field["field"]], end=END)


# ---- Brand candidates ------------------------------------------------------------------------------------------------

def test_no_missed_brands_is_said_apart_from_none_yet(world, page):
    reason = f"The analysis `{world.analysis}` lists no missed brands (`missed_brands_field` in its report settings)."
    report = stored(world)
    captions = [x.value for x in page("configuration", editor="Tester").caption]
    declared = "missed_brands_field" in report
    assert declared == (world is worlds.HALL)
    assert ("None yet." in captions, reason in captions) == (declared, not declared)
    if declared:
        store(f"report.{world.analysis}", without(report, "missed_brands_field"))
        captions = [x.value for x in page("configuration", editor="Tester").caption]
        assert "None yet." not in captions and reason in captions


# ---- Configuration --------------------------------------------------------------------------------------------------

def test_the_action_settings_have_no_word_of_an_analysis(world, page):
    at = page("configuration", cfg_section="Actions", editor="Tester")
    assert not at.text_input and "analysis's report settings" in said(at)
    next(n for n in at.number_input if n.label == "Lift us on a page").set_value(0.0)
    at.button[0].click().run()
    assert not at.exception
    con = db.connect()
    assert ct.setting(con, "actions") == {"levers": {"lift_on_page": 0.0}}
    con.close()


def test_the_app_checks_a_report_against_the_schema(world, page):
    report, name = stored(world), world.analysis
    at = page("configuration", cfg_section="Analyses", editor="Tester")
    area = at.text_area(key=f"cfg_report_{name}")
    assert yaml.safe_load(area.value) == report
    area.set_value(yaml.safe_dump({**report, "headline": {**report["headline"], "weak": ["nowhere"]}}))
    at.button(key="cfg_save_report").click().run()
    assert "headline.weak: 'nowhere' is no value of" in at.error[0].value and stored(world) == report
    at.text_area(key=f"cfg_report_{name}").set_value(yaml.safe_dump(
        {**report, "headline": {**report["headline"], "weak": []}}))
    at.button(key="cfg_save_report").click().run()
    assert not at.exception and stored(world)["headline"]["weak"] == []


# ---- The report's checks --------------------------------------------------------------------------------------------

def test_both_worlds_are_valid():
    for w in (worlds.HALL, worlds.BICYCLES):
        assert instance.check(w.folder) == ([], [])


SCHEMA = {"type": "object", "properties": {
    "level": {"type": "integer", "enum": [0, 1, 2]},
    "listed": {"type": "string", "enum": ["yes", "no"]},
    "names": {"type": "array", "items": {"type": "string"}},
    "scores": {"type": "array", "items": {"type": "integer"}},
    "gaps": {"type": "array", "items": {"type": ["string", "null"]}},
    "remark": {"type": "string"},
    "faults": {"type": "array", "items": {"type": "object", "properties": {
        "fault": {"type": "string", "enum": ["late", "far"]}}}},
    "sides": {"type": "object", "properties": {
        "left": {"type": "object", "properties": {"view": {"type": "string", "enum": ["good", "bad"]}}}}}}}


@pytest.mark.parametrize("report, problem", [
    ({"headline": {"field": "listed", "value": "yes", "weak": ["no"]}}, None),
    ({"headline": {"field": "listed", "value": "yes", "weak": []}}, None),
    ({"headline": {"field": "level", "value": 2, "weak": [0, 1]}}, None),
    ({"stances": {"field": "sides", "weak": ["bad"]}, "missed_brands_field": "names"}, None),
    ({"headline": {"field": "listed", "value": "yes", "weak": [False]}},
     "headline.weak: False is no value of listed (yes, no): YAML reads a bare yes, no, on or off as true or false, put "
     "it in quotes"),
    ({"headline": {"field": "level", "value": 2, "weak": [False]}}, "headline.weak: False is no value of level"),
    ({"headline": {"field": "level", "value": 2, "weak": ["1"]}}, "headline.weak: '1' is no value of level"),
    ({"headline": {"field": "listed", "value": "yes", "weak": ["no", "yes"]}},
     "headline.weak: 'yes' is the headline value, not a weak one"),
    ({"stances": {"field": "sides", "weak": ["none"]}}, "stances.weak: 'none' is no value of sides (good, bad)"),
    ({"stances": {"field": "names", "weak": []}}, "stances.field: the schema has no object 'names' of objects"),
    ({"risks": {"field": "faults", "enum": "fault", "ignore": ["late"]}}, None),
    ({"risks": {"field": "faults", "enum": "fault", "ignore": []}}, None),
    ({"risks": {"field": "faults", "enum": "fault", "ignore": ["late", "dear"]}},
     "risks.ignore: 'dear' is no value of faults (late, far)"),
    ({"missed_brands_field": "nowhere"}, "missed_brands_field: the schema has no top-level list of texts 'nowhere'"),
    ({"missed_brands_field": "remark"}, "missed_brands_field: the schema has no top-level list of texts 'remark'"),
    ({"missed_brands_field": "scores"}, "missed_brands_field: the schema has no top-level list of texts 'scores'"),
    ({"missed_brands_field": "gaps"}, "missed_brands_field: the schema has no top-level list of texts 'gaps'"),
    ({"missed_brands_field": "sides"}, "missed_brands_field: the schema has no top-level list of texts 'sides'")])
def test_what_a_report_names_is_in_the_schema(report, problem):
    found = ct.report_problems(report, flatten.fields(SCHEMA))
    assert found == [] if problem is None else len(found) == 1 and found[0].startswith(problem), found
    assert ct.report_problems(report) == [] and ct.report_warnings(report) == []   # the form alone is right


@pytest.mark.parametrize("report, problem", [
    ({"headline": {"field": "a", "value": "b", "weak": "c"}}, "headline.weak must be a list of values"),
    ({"headline": {"field": "a", "value": "b", "weak": None}}, "headline.weak must be a list of values"),
    ({"stances": {"field": "a", "weak": [["c"]]}}, "stances.weak must be a list of values"),
    ({"stances": {"field": "a", "weak": [None]}}, "stances.weak must be a list of values"),
    ({"risks": {"field": "a", "enum": "b", "ignore": "c"}}, "risks.ignore must be a list of values"),
    ({"risks": {"field": "a", "enum": "b", "ignore": None}}, "risks.ignore must be a list of values"),
    ({"missed_brands_field": None}, "missed_brands_field must be a text"),
    ({"missed_brands_field": ["names"]}, "missed_brands_field must be a text"),
    ({"missed_brands_field": 3}, "missed_brands_field must be a text")])
def test_the_form_of_the_new_keys(report, problem):
    found = ct.report_problems(report)
    assert len(found) == 1 and found[0].startswith(problem), found


def test_weak_belongs_to_two_sections():
    assert ct.report_warnings({"risks": {"field": "a", "enum": "b", "weak": []}}) == ["unknown key risks.weak, ignored"]


# ---- The code -------------------------------------------------------------------------------------------------------

WORDS = re.compile(r"\b(passing|missed_brands|lift_value)\b")


def _texts(path):
    """A Python file's texts but its docstrings, or an SQL file less its comments."""
    source = path.read_text(encoding="utf-8")
    if path.suffix == ".sql":
        return [re.sub(r"--.*", "", source)]
    tree = ast.parse(source)
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)) and node.body
            and isinstance(node.body[0], ast.Expr)}
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs]


def test_no_text_of_the_code_holds_a_word_of_an_analysis():
    files = [p for p in (ROOT / "src").rglob("*") if p.suffix in (".py", ".sql")]
    found = [f"{p.relative_to(ROOT)}: {t[:80]}" for p in files for t in _texts(p) if WORDS.search(t)]
    assert files and not found, "\n".join(found)


def test_the_rules_texts_name_no_value():
    for d in definitions.RULES.values():
        assert not re.search(r"`(none|negative|positive|key)`|passing", f"{d.short} {d.full}"), d.name
