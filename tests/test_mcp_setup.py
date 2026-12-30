"""The MCP tools for the set-up and for health (mcpserver/setup.py, health.py), and the reading code under them: the change
log by section, how a collection went, versions side by side."""
import json

import builders
import metrics_db
import pytest
import test_ask
from conftest import DATABASES, database
from tool_calls import call

import config
from figures import basis, compare, fields
from mcpserver import setup as setup_
from mcpserver.reply import Invalid
from operations import collection, sections, setup
from storage import config_tables as ct, db, health

END = "2026-11-08"


def fill(c):
    """test_ask's world, and: `visits` read A1 with its first version too, a test case, scores of the first version, and
    changes to every section by two people."""
    test_ask.fill(c)
    a1 = c.execute("SELECT id FROM answers WHERE answer_md LIKE 'Visit the%'").fetchone()[0]
    test_ask.output(c, a1, {"verdict": "good"}, "old")
    builders.setting(c, "eval.visits", {"version": "old", "date": "20261101", "cases": 1, "runs": 3, "case_pass": 1.0,
                                        "fields": {"verdict": 0.9}})
    ct.put_case(c, "ann", "visits", {"id": "p1-roses", "problem": "P1", "expect": {"verdict": "good"}, "item_type": "answer",
                                     "text": "Roses. " * 1_000, "front": {"item_type": "answer"}, "context": {}, "brands_found": []})
    ct.put_brand(c, "ann", "Elm Court", "competitor", [r"\belm court\b"])
    ct.put_label(c, "ben", "elmcourt.example", "official", "Elm Court", "their site")
    ct.put_annotation(c, "ben", "2026-11-03", "The gate was repainted.")
    ct.change_prompt(c, "ben", c.execute("SELECT id FROM prompts WHERE number = 1").fetchone()[0], weight=2)
    ct.put_setting(c, "ann", "actions", {"min_answers": 3})
    ct.put_setting(c, "ann", "schedule", {"every": "14 days", "start": None})
    c.commit()
    return {"a1": a1}


@pytest.fixture(scope="module", params=DATABASES)
def world(request, tmp_path_factory):
    path = tmp_path_factory.mktemp("setup") / "t.db"
    with database(request.param, path) as c:
        c.close()
        c = metrics_db.build(path if request.param == "sqlite" else None)
        yield c, fill(c)
        c.close()


@pytest.fixture
def con(world):
    return world[0]


def config_(con, *section, **given):
    return call(con, "get_config", **({"section": section[0]} if section else {}), **given)


# ---- get_config ------------------------------------------------------------------------------------------------------

def test_the_sections_say_what_needs_attention(con):
    out = config_(con)["sections"]
    assert list(out) == list(sections.VALUES)
    assert "visits: its test scores are of version old, not of new in use." in out["analyses"]
    assert out["schedule"] == ["The pipeline is paused: nothing is collected."] and out["notes"] == [setup_.NOTHING]
    assert any("cited sites have no label" in line for line in out["sites"])
    assert any("past answers are still read with earlier" in line for line in out["brands"])   # Elm Court came after them


def test_values_are_the_tables_with_who_changed_them_last(con):
    elm, = config_(con, "brands", item="elm court")["rows"]
    assert (elm["kind"], elm["patterns"], elm["answers_naming_it"]) == ("competitor", [r"\belm court\b"], 0)
    assert elm["last_changed"].endswith("by ann")
    prompt, = config_(con, "prompts", item="1")["rows"]
    assert prompt["weight"] == 2 and prompt["names_us"] is False and prompt["last_changed"].endswith("by ben")
    site, = config_(con, "sites", item="elmcourt.example")["rows"]
    assert (site["type"], site["brand"], site["note"]) == ("official", "Elm Court", "their site")
    assert config_(con, "notes")["rows"][0]["text"] == "The gate was repainted."
    assert config_(con, "actions")["values"] == ct.actions_settings(con)
    assert config_(con, "schedule")["collects_every"] == "14 days"
    assert {r["analysis"]: r["test_scores"] for r in config_(con, "analyses")["rows"]}["visits"] == "of an earlier version"


def test_every_row_of_a_section_is_given_once(con):
    every = [r["site"] for r in sections.VALUES["sites"](con)["rows"]]
    seen, start = [], 0
    while start is not None:
        out = config_(con, "sites", limit=2, from_row=start)
        seen, start = seen + [r["site"] for r in out["rows"]], out.get("next_from")
    assert seen == every and out["total"] == len(every)


def test_what_only_a_deploy_changes_is_shown_without_a_key(con, monkeypatch):
    monkeypatch.setenv("oxylabs_username", "someone-secret")
    monkeypatch.setattr(config, "LLM_MONTHLY_LIMIT_USD", 7)
    out = config_(con, "deployment")
    assert set(out["settings"]) == {k.lower() for k in config.OVERRIDABLE}
    assert "llm_monthly_limit_usd" in out["changed_from_the_core"] and "secret" not in json.dumps(out)


def test_to_review_gives_the_list_behind_a_line(con):
    out = config_(con, "sites", show="to_review")
    assert out["web"] and "guide.example" in {r["site"] for r in out["rows"]}
    assert config_(con, "schedule", show="to_review").get("web") is None


@pytest.mark.parametrize("given, said", [
    ({"item": "Elm Court"}, "in which section"), ({"section": "brands", "item": "Oak"}, "no brand 'Oak'"),
    ({"section": "actions", "item": "x"}, "has no items"), ({"section": "sites", "show": "to_review", "item": "x"}, "leave item out"),
    ({"section": "sites", "from_row": 9999}, "past the end")])
def test_a_wrong_question_about_the_set_up_says_what_to_ask(con, given, said):
    with pytest.raises((Invalid, fields.CannotAnswer), match=said):
        config_(con, **given)


# ---- get_analysis_setup ----------------------------------------------------------------------------------------------

def test_an_analysis_with_its_versions_and_scores(con):
    out = call(con, "get_analysis_setup", analysis="visits")
    assert (out["version"], out["in_use"], [v["version"] for v in out["versions"]]) == ("new", True, ["new", "old"])
    assert out["scores"]["of_version"] == "old" and out["scores"]["up_to_date"] is False and out["scores"]["by_field"] == {"verdict": 0.9}
    old = call(con, "get_analysis_setup", analysis="visits", version="old", include=["schema"])
    assert json.loads(old["text"]) == test_ask.OLD and old["in_use"] is False and "versions" not in old
    assert call(con, "get_analysis_setup")["analysis"] == ct.main_analysis(con)


def test_two_versions_say_which_fields_came_went_and_changed(con):
    out = call(con, "get_analysis_setup", analysis="visits", compare_to="old")
    assert "worth" in out["fields_added"] and out["fields_gone"] == [] and out["fields_changed"] == ["verdict"]
    assert "--- schema of old" in out["text"] and '+        "mixed"' in out["text"].replace("\t", " ")
    assert call(con, "get_analysis_setup", analysis="visits", compare_to="new")["text"] == "The two versions say the same."


def test_a_test_case_is_read_to_its_end(con):
    out = call(con, "get_analysis_setup", analysis="visits", include=["test_cases"])
    assert out["web"] and out["test_cases"]["rows"][0]["expected"] == '{"verdict": "good"}'
    text, start = "", 0
    while start is not None:
        out = call(con, "get_analysis_setup", analysis="visits", case="p1-roses", from_char=start, max_chars=3000)
        text, start = text + out["text"], out.get("next_from_char")
    assert text == ct.eval_cases(con, "visits")[0]["text"] and out["web"]


@pytest.mark.parametrize("given, said", [
    ({"analysis": "nope"}, "no analysis 'nope': "), ({"analysis": "visits", "version": "x"}, "no version 'x': new, old"),
    ({"analysis": "visits", "compare_to": "x"}, "no version 'x'"), ({"analysis": "visits", "case": "x"}, "no test case 'x'"),
    ({"include": ["prompt", "schema"]}, "one a call")])
def test_a_wrong_question_about_an_analysis_says_what_there_is(con, given, said):
    with pytest.raises(Invalid, match=said):
        call(con, "get_analysis_setup", **given)


# ---- compare_analyses ------------------------------------------------------------------------------------------------

def test_two_versions_are_compared_on_what_both_read(con, world):
    out = call(con, "compare_analyses", first="visits@old", second="visits", end=END)
    assert (out["first"], out["second"], out["read_by_both"], out["prompts"]) == ("visits old", "visits new", 1, "both")
    assert [(r["field"], r["kind"], r["agreement"]) for r in out["rows"]] == [("verdict", "one of a list", 0)]
    assert "worth" in out["not_compared"] and "web" not in out
    out = call(con, "compare_analyses", first="visits@old", second="visits", field="verdict", end=END)
    assert [(r["answer_id"], r["first"], r["second"]) for r in out["rows"]] == [(world[1]["a1"], "good", "mixed")]
    assert {r["value"]: (r["first"], r["second"]) for r in out["values"]["rows"]} == {"good": (1, 0), "bad": (0, 0), "mixed": (0, 1)}


def test_the_filters_choose_the_answers_compared(con):
    out = call(con, "compare_analyses", first="visits@old", second="visits", engines=["gemini"], end=END)
    assert out["read_by_both"] == 0 and "read by both" in out["note"]


@pytest.mark.parametrize("given, said", [
    ({"first": "visits", "second": "visits@new"}, "are the same.*new, old"), ({"first": "nope", "second": "visits"}, "no analysis"),
    ({"first": "visits@x", "second": "visits"}, "no version 'x'"),
    ({"first": "visits@old", "second": "visits", "field": "worth"}, "no field 'worth' in both: verdict")])
def test_a_wrong_comparison_says_what_can_be_compared(con, given, said):
    with pytest.raises(Invalid, match=said):
        call(con, "compare_analyses", end=END, **given)


def test_a_side_without_a_version_is_the_current_one(con):
    assert compare.side(con, "visits") == ("visits", "new") and compare.side(con, "visits@old") == ("visits", "old")
    assert compare.side(con, "nope") == ("nope", None) and compare.side(con, "visits@x") == ("visits", None)


# ---- get_history -----------------------------------------------------------------------------------------------------

def test_every_change_has_a_section_and_is_listed_once(con):
    every = setup.history(con)
    assert len(every) == con.execute("SELECT COUNT(*) FROM config_changes").fetchone()[0]
    assert {r["section"] for r in every} >= {"brands", "prompts", "sites", "analyses", "actions", "schedule", "notes"}
    assert "settings" not in {r["section"] for r in every}
    seen, start = [], 0
    while start is not None:
        out = call(con, "get_history", limit=3, from_row=start)
        seen, start = seen + [r["change"] for r in out["rows"]], out.get("next_from")
    assert seen == [r["id"] for r in every]


def test_changes_are_found_by_section_item_editor_and_day(con):
    def items(**given):
        return [r["item"] for r in call(con, "get_history", **given)["rows"]]
    assert items(section="sites", item="elmcourt.example") == ["elmcourt.example"]
    assert items(item="p1-roses") == ["visits/p1-roses"] and "Elm Court" in items(editor="Ann")
    assert items(section="prompts", item="1", editor="ben")[0].startswith("1: ")
    assert items(since="2999-01-01") == [] and "Editors in it: ann, ben" in call(con, "get_history", editor="zoe")["note"]


def test_a_change_says_what_differs_and_is_given_in_full(con):
    row, = call(con, "get_history", section="prompts", editor="ben")["rows"]
    assert row["changed"] == ["weight: 1.0 → 2"]
    full = call(con, "get_history", change=row["change"])
    assert json.loads(full["text"]) == {"before": {"weight": 1.0}, "after": {"weight": 2}}
    added, = call(con, "get_history", section="brands", item="Elm Court")["rows"]
    assert added["changed"][0].startswith("added: ")
    with pytest.raises(Invalid, match="no change 99999"):
        call(con, "get_history", change=99999)
    with pytest.raises(fields.CannotAnswer, match="YYYY-MM-DD"):
        call(con, "get_history", since="last week")


# ---- get_health ------------------------------------------------------------------------------------------------------

def test_the_status_never_gives_the_databases_address(con):
    out = call(con, "get_health")
    assert out["running"] is False and out["ready"] is False and len(out["rows"]) == 2
    assert not any(db.location() in line for line in out["not_ok"]) and db.location() not in json.dumps(out)


def test_how_a_collection_went(con):
    first = con.execute("SELECT MIN(id) FROM collections").fetchone()[0]
    out = call(con, "get_health", view="collection", collection=first)
    assert (out["asked"], out["citations"]) == (7, 3)
    by = {r["engine"]: r for r in out["engines"]["rows"]}
    assert (by["chatgpt"]["asked"], by["chatgpt"]["answered"], by["chatgpt"]["failed"], by["chatgpt"]["short_answers"]) == (4, 3, 1, 3)
    assert by["google_ai_overview"]["no_answer"] == 1 and by["gemini"]["still_open"] == 0
    assert {(r["engine"], r["outcome"], r.get("error")) for r in out["without_an_answer"]["rows"]} == {
        ("chatgpt", "failed", "boom"), ("google_ai_overview", "no_answer", None)}
    assert {r["brand"]: (r["non_branded"], r["branded"]) for r in out["brands"]["rows"]} == {
        "Orchard Hall": (2, 1), "Rosewood Gardens": (2, 0), "Hidden Garden": (1, 0)}
    assert {(r["owner"], r["citations"]) for r in out["cited"]["rows"]} == {("ours", 1), ("competitor", 1), ("third_party", 1)}
    assert out["share_without_a_label"] == pytest.approx(1 / 3, abs=0.001)
    assert sum(r["pages"] for r in out["pages"]["rows"]) == 3


def test_two_collections_side_by_side(con):
    first, last = (con.execute(f"SELECT {x}(id) FROM collections").fetchone()[0] for x in ("MIN", "MAX"))
    assert call(con, "get_health", view="collection")["collection"]["id"] == last   # the one that ended last
    out = call(con, "get_health", view="collection", collection=last, compare_to=first)
    by = {r["engine"]: r for r in out["engines"]["rows"]}
    assert (by["chatgpt"]["asked"], by["chatgpt"]["other"]["asked"]) == (1, 4)
    assert "asked" not in by["gemini"] and by["gemini"]["other"]["asked"] == 2   # only the first asked it
    assert out["other"]["collection"]["id"] == first and out["other"]["citations"] == 3
    alone = collection.report(con, basis.Filters("oxylabs", END), collection.pick(con, last))
    assert all(r["other"] == {k: v for k, v in r.items() if k not in ("engine", "other")}
               for r in collection.side_by_side(alone, alone)["engines"])


@pytest.mark.parametrize("view", ["failures", "analyses", "quality", "costs"])
def test_every_other_view_answers(con, view):
    out = call(con, "get_health", view=view)
    assert out["view"] == view and "rows" in out


def test_what_failed_says_why(con):
    out = call(con, "get_health", view="failures", since="2020-01-01")
    assert out["web"]   # a rejected reply's reason quotes the page
    assert call(con, "get_health", view="failures", since="2999-01-01")["trying_all_again"] == "nothing failed for good"


@pytest.mark.parametrize("given, said", [
    ({"view": "collection", "collection": 999}, "no collection 999"), ({"collection": 1}, "go with view collection"),
    ({"view": "quality", "since": "2026-11-01"}, "since goes with"), ({"since": "x"}, "YYYY-MM-DD")])
def test_a_wrong_question_about_health_says_what_to_ask(con, given, said):
    with pytest.raises((Invalid, fields.CannotAnswer), match=said):
        call(con, "get_health", **given)


# ---- Unusually low, from the first collection on ------------------------------------------------------------------------

@pytest.mark.parametrize("cited, low", [(0, True), (4, True), (5, False), (10, False)])
def test_a_first_collection_whose_answers_cite_too_little_is_unusually_low(tmp_path, monkeypatch, cited, low):
    monkeypatch.setattr(config, "DATABASE_URL", None)   # the shared Postgres fixture may be open
    c = db.connect(tmp_path / "low.db")
    db.seed(c)
    run, page = builders.collection(c), builders.page(c, "gardens.example/visit")
    for i in range(10):
        a = builders.answer(c, run, 1, "gemini", "The Orchard Hall.")
        if i < cited:
            builders.source(c, a, page)
    c.commit()
    row, = health.history(c)
    assert row["low"] is low and row["state"] == "not enough history"   # the state is only against its own past
    lines, engine = health.unusually_low(c), call(c, "get_health", view="collection")["engines"]["rows"][0]
    assert bool(lines) is low and engine.get("unusually_low", False) is low
    assert (lines or [""])[0] in call(c, "get_health")["not_ok"] or not low
    c.close()


def test_every_view_answers_on_an_empty_database(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    c = db.connect(tmp_path / "empty.db")
    for view in ("status", "failures", "analyses", "costs"):
        call(c, "get_health", view=view)
    for section in sections.VALUES:
        for show in ("values", "to_review"):
            config_(c, section, show=show)
    assert config_(c)["sections"] and call(c, "get_history")["rows"] == []
    for tool, given in (("get_health", {"view": "collection"}), ("get_health", {"view": "quality"}), ("get_analysis_setup", {})):
        with pytest.raises((Invalid, fields.CannotAnswer), match="yet"):
            call(c, tool, **given)
    c.close()
