"""An analysis read on branded prompts and per prompt (docs/llm_analysis.md, "Results"), through the MCP tools. On the fixture of tests/metrics_db.py plus `visit_verdict`, an
answers-only analysis with two lists (objections, strengths), and more answers to the branded prompts.
Run with: .venv/bin/pytest"""

import builders
import metrics_db
import pytest
from test_mcp import call, error

from figures import basis
from storage import config_tables as ct

F = basis.Filters("oxylabs", "2026-11-08", 4)
NAME = "visit_verdict"


def _listed(enum, values):
    return {"type": "array", "items": {"type": "object", "properties": {
        enum: {"type": "string", "enum": values}, "quote": {"type": "string"}}}}


SCHEMA = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["recommended", "mixed", "advised_against"]},
    "objections": _listed("objection", ["price", "crowds"]),
    "strengths": _listed("strength", ["roses", "tea_room"]),
    "themes": {"type": "array", "items": {"type": "string"}}}}
REPORT = {"headline": {"field": "verdict", "value": "recommended"},
          "risks": {"field": "objections", "enum": "objection", "quote": "quote"}}


@pytest.fixture(scope="module")
def path(tmp_path_factory):
    """Non-branded: A1 recommended. Branded prompt 7: recommended (roses), mixed (price, tea room); prompt 8: mixed."""
    p = tmp_path_factory.mktemp("branded") / "t.db"
    c = metrics_db.build(p)
    builders.analysis(c, NAME, {"applies_to": ["answer"], "trigger": {"brands": ["Orchard Hall"]}}, SCHEMA)
    c.execute("INSERT INTO prompt_analyses (prompt_id, analysis) SELECT id, ? FROM prompts", (NAME,))
    ct.set_setting(c, "test", f"report.{NAME}", REPORT)
    collection, a1 = c.execute("SELECT collection_id, answer_id FROM current_answers WHERE answer_md LIKE 'Visit the Orchard%'").fetchone()
    b1 = c.execute("SELECT id FROM answers WHERE answer_md LIKE 'The Orchard Hall is in%'").fetchone()[0]

    def output(resp, verdict, entries=(), theme="visits"):
        fields = [("", 0, "verdict", 0, verdict), ("themes", 0, "", 1, theme)]
        for record, enum, value, quote in entries:
            fields += [(record, 1, enum, 0, value), (record, 1, "quote", 0, quote)]
        builders.output(c, NAME, fields, answer_id=resp)

    output(a1, "recommended")
    output(b1, "recommended", [("strengths", "strength", "roses", "the roses are a joy")], theme="families")
    output(builders.answer(c, collection, 7, "gemini", "Orchard Hall is lovely but dear."), "mixed",
           [("objections", "objection", "price", "but dear"), ("strengths", "strength", "tea_room", "lovely")])
    output(builders.answer(c, collection, 8, "gemini", "Orchard Hall costs 20 crowns."), "mixed")
    c.commit()
    c.close()
    return p


# ---- MCP -----------------------------------------------------------------------------------------------------------

def verdicts(path, branded, **given):
    return call(path, "get_figures", measures=[f"{NAME}.verdict"], branded=branded, end=F.end, **given)


def test_the_tools_read_the_prompts_asked_for(path):
    out = verdicts(path, "non-branded")
    assert out["prompts"] == "non-branded"
    assert {r["value"]: (r["k"], r["n"]) for r in out["rows"]}["recommended"] == (1, 1)
    out = verdicts(path, "branded")
    assert out["prompts"] == "branded" and {r["value"]: (r["k"], r["n"]) for r in out["rows"]} == {
        "recommended": (1, 3), "mixed": (2, 3), "advised_against": (0, 3)}
    per_prompt = {(r["prompt"].split(":")[0], r["value"]): (r["k"], r["n"]) for r in verdicts(path, "branded", by=["prompt"])["rows"]}
    assert per_prompt["7", "mixed"] == (1, 2) and per_prompt["8", "mixed"] == (1, 1)
    assert "never pooled" in error(path, "get_figures", measures=[f"{NAME}.verdict"], branded="both", end=F.end)


def test_the_answers_behind_a_value_say_whether_their_prompt_names_us(path):
    given = {"fields": [f"{NAME}.verdict=mixed"], "columns": [f"{NAME}.strengths"], "end": F.end}
    assert call(path, "find_answers", branded="non-branded", **given)["total"] == 0
    out = call(path, "find_answers", **given)
    assert out["prompts"] == "both" and sorted(r["prompt"].split(":")[0] for r in out["rows"]) == ["7", "8"]
    assert "lovely" in str(out["rows"])
