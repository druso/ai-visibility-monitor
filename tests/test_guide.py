"""The guide (questions/guide.py, src/guide/): the reply, the form of a topic (docs/guide_sources.md), and that it stays
grounded in the tool: every claim says where to look, and every call it names runs as written and replies with the fields
it speaks of. Run with: .venv/bin/pytest"""
import ast
import inspect
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
import test_mcp
import worlds
from pydantic import TypeAdapter
from test_mcp import full   # noqa: F401  (a database with something for every tool)
from tool_calls import TOOLS, call

import config
from conftest import database
from figures import actions, ask, metrics
from questions import guide
from questions.reply import Invalid
from storage import db

ROOT = Path(__file__).parent.parent
TOPICS = guide.topics()
MAX_CHARS = 4_500
MONTH = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
CLAIM = re.compile(rf"- \[(tested|lab|stated|observed|contested)\] .+ \([^()]*{MONTH} \d{{4}}[^()]*\)")
CANT = "the data can't show"
# What stands for a value the reader fills in (docs/guide_sources.md), as the test's database has it.
VALUES = {"measure": "visibility", "field": "visits.verdict", "targets": [1], "controls": [2], "moved": [1],
          "comparing": [7], "competitor": "Rosewood Gardens", "our_site": "orchardhall.com",
          "review_site": "guide.example", "page_id": 5,
          "answer_id": 1, "date": test_mcp.END["end"]}
SAID = {"up", "down", "third_party", "error", "age_days", "ours"}   # what a reply holds only when the data gives it


def spans(text):
    return re.findall(r"`([^`]+)`", text)


def calls(text):
    """[(tool, {parameter: value})] of the calls written in this text."""
    out = []
    for span in spans(text):
        if "(" not in span:
            continue
        node = ast.parse(span, mode="eval").body
        assert isinstance(node, ast.Call) and not node.args, f"{span}: a call, its parameters by name"
        out.append((node.func.id, {k.arg: _value(k.value) for k in node.keywords}))
    return out


def _value(node):
    if isinstance(node, ast.Name):
        return VALUES[node.id]
    return [_value(x) for x in node.elts] if isinstance(node, ast.List) else ast.literal_eval(node)


def keys(value):
    """Every key in a reply, at any depth."""
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys(v)}
    return {k for v in value for k in keys(v)} if isinstance(value, list) else set()


def test_the_list_and_every_topic():
    listed = guide.reply(None, date(2027, 1, 1))["topics"]
    assert [t["topic"] for t in listed] == list(TOPICS) and len(listed) == 8
    for t in listed:
        assert t["kind"] in ("data", "practice") and t["about"]
        found = guide.reply(t["topic"], date.fromisoformat(t["reviewed"]))
        assert found["text"].startswith("# ") and "old" not in found
        assert ("next" in found) == (t["kind"] == "practice")   # sends to the project's data before any advice


def test_an_unknown_topic_names_the_known_ones():
    with pytest.raises(Invalid, match=f"no guide topic 'x'. Topics: {', '.join(TOPICS)}"):
        guide.reply("x", date(2027, 1, 1))


def test_a_topic_long_unreviewed_says_so():
    reviewed = TOPICS["own_pages"]["reviewed"]
    later = date.fromisoformat(reviewed) + guide.OLD_AFTER
    assert "old" not in guide.reply("own_pages", later)
    assert guide.reply("own_pages", later + timedelta(days=1))["old"] == f"not reviewed since {reviewed}: say so"


@pytest.mark.parametrize("topic", TOPICS)
def test_a_topic_is_short_and_says_where_to_look(topic):
    kind, text = TOPICS[topic]["kind"], TOPICS[topic]["text"]
    assert len(text) <= MAX_CHARS
    lines = [x for x in text.splitlines() if x]
    for i, line in enumerate(lines):
        if line.startswith("- "):
            assert CLAIM.fullmatch(line), f"a claim says its strength, who and when: {line}"
            here = lines[i + 1] if i + 1 < len(lines) else ""
            assert here.startswith("  Here: "), f"a claim without where to look: {line}"
            said = here.removeprefix("  Here: ")
            assert said.startswith(CANT) or said.startswith("`") and calls(said), here
        elif re.match(r"\d+\. ", line):
            assert calls(line), f"a step without its call: {line}"
        elif line.startswith("  Here: "):
            assert lines[i - 1].startswith("- "), line
        elif kind == "practice":
            assert line.startswith(("# ", "Sources: ")) or calls(line), f"advice without where to look: {line}"


@pytest.mark.parametrize("topic", TOPICS)
def test_every_source_is_in_the_evidence(topic):
    evidence = (ROOT / "docs" / "guide_sources.md").read_text()
    for line in TOPICS[topic]["text"].splitlines():
        if line.startswith("Sources: "):
            for address in line.removeprefix("Sources: ").split(" · "):
                assert re.search(rf"https://(www\.)?{re.escape(address)}\)", evidence), address


def checked(tool, given):
    """The call's parameters and values are the tool's own."""
    assert tool in TOOLS, f"no tool {tool}"
    parameters = inspect.signature(TOOLS[tool]).parameters
    for name, value in given.items():
        assert name in parameters and name != "con", f"{tool} has no parameter {name}"
        TypeAdapter(parameters[name].annotation).validate_python(value, strict=True)
    assert set(given.get("measures", [])) <= {*metrics.METRICS, VALUES["field"]}, given
    assert set(given.get("by", [])) <= set(ask.BY), given
    assert set(given.get("engines", [])) <= set(config.ENGINES), given
    assert given.get("rule") is None or given["rule"] in actions.RULES
    assert given.get("type") is None or given["type"] in actions.TYPES
    assert tool != "get_guide" or given.get("topic") in TOPICS


@pytest.fixture(scope="module")
def listed_actions(tmp_path_factory):
    """A list of actions that has some, of every rule."""
    with worlds.living_in(worlds.HALL) as world, database("sqlite", tmp_path_factory.mktemp("w") / "t.db") as con:
        worlds.build(con, world)
        return call(con, "get_actions", end="2026-11-08", limit=50)


@pytest.mark.parametrize("topic", TOPICS)
def test_every_call_runs_and_every_name_exists(topic, full, listed_actions):   # noqa: F811
    text = TOPICS[topic]["text"]
    con = db.connect_readonly(full)
    known = keys(listed_actions)
    try:
        for tool, given in calls(text):
            checked(tool, given)
            known |= keys(call(con, tool, **given))
    finally:
        con.close()
    parameters = {p for fn in TOOLS.values() for p in inspect.signature(fn).parameters}
    names = {*TOOLS, *TOPICS, *metrics.METRICS, *ask.BY, *actions.RULES, *parameters, *known, *SAID}
    assert {s for s in spans(text) if "(" not in s} - names == set()


def test_every_reply_points_to_a_topic_that_exists():
    assert set(guide.RULE_TOPICS) == set(actions.RULES)
    assert {*guide.RULE_TOPICS.values(), guide.JUDGE} <= set(TOPICS)
    said = "".join(p.read_text() for p in (ROOT / "src" / "questions").glob("*.py"))
    assert set(re.findall(r"get_guide (\w+)[.,]", said)) <= set(TOPICS)


def test_the_replies_point_to_the_guide(full):   # noqa: F811
    con = db.connect_readonly(full)
    try:
        assert call(con, "get_overview")["guide"].endswith("get_guide monthly_review.")
        assert "guide" not in call(con, "get_figures", measures=["visibility"], **test_mcp.END)
        assert "get_guide competitors" in call(con, "get_figures", measures=["visibility"], by=["brand"])["guide"]
        assert "get_guide competitors" in call(con, "get_figures", measures=["visibility"],
                                               brand=["Orchard Hall"])["guide"]
        assert "earned_mentions" in call(con, "get_sources", view="gaps")["guide"]
        assert "guide" not in call(con, "get_sources", view="sites")
    finally:
        con.close()


def test_a_list_of_actions_points_to_the_guide(listed_actions):
    assert listed_actions["guide"] == ("Before advising on these: get_guide " + ", ".join(dict.fromkeys(
        guide.RULE_TOPICS[a["rule"]] for a in listed_actions["rows"])) + ". To judge one afterwards: check_an_action.")


def test_actions_point_to_the_topics_of_their_rules():
    assert guide.before_advice([]) == {}
    assert guide.before_advice(["strengthen_page", "lift_on_page", "own_the_source"]) == {
        "guide": "Before advising on these: get_guide own_pages, earned_mentions. To judge one afterwards: "
                 "check_an_action."}
