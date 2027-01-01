"""The action rules (figures/actions.py) on the hand-made database of tests/worlds.py, in both worlds: each
rule fires on its case and not on its near miss; the score's inputs; stable ids; what turns a rule off; every rule
defined. Run with: .venv/bin/pytest"""
import json
import re
from urllib.parse import parse_qs, urlsplit

import builders
import pytest

import worlds
from conftest import DATABASES, database
from figures import ask, basis, definitions
from figures import actions as qa
from llm import flatten
from questions import content, findings
from storage import config_tables


@pytest.fixture(scope="module", params=worlds.WORLDS)
def world(request):
    with worlds.living_in(request.param) as w:
        yield w


@pytest.fixture(scope="module", params=DATABASES)
def con(request, world, tmp_path_factory):
    with database(request.param, tmp_path_factory.mktemp("a") / "t.db") as c:
        worlds.build(c, world)
        yield c


F = basis.Filters("oxylabs", "2026-11-08", 4)


def fired(con, f=F):
    df = qa.actions(con, f)
    def subject(r):
        return {"page": r["url"], "domain": r["domain"], "prompt": f"#{r['number']} {r['engine']}"}[r["subject"]]
    return df, {(r["rule"], subject(r)) for _, r in df.iterrows()}


def test_each_rule_fires_on_its_case_only(con, world):
    df, got = fired(con)
    assert got == {
        ("get_onto_page", "https://guide.example/rival"),
        ("lift_on_page", "https://blog.example/weak"),
        ("counter_risk", "https://blog.example/weak"),
        ("displace_competitor", f"https://{world.rival_site}/visit"),
        ("fix_broken_page", f"https://{world.our_site}/gone"),
        ("strengthen_page", f"https://{world.our_site}/about"),
        ("reseller_cited", world.reseller),
        ("own_the_source", "#2 chatgpt"),
        ("seo_gap", "#3 google_ai_overview"),
    }
    assert df.attrs["analysis"] == world.analysis and df.attrs["rules_off"] == []


def test_scores_and_details(con, world):
    df, _ = fired(con)
    n = len(basis.answers(con, F))   # 8 answers, all non-branded and done
    by = {rule: g.iloc[0] for rule, g in df.groupby("rule")}
    get = by["get_onto_page"]
    assert (get["gap"], get["influence"], get["answers"], get["type"]) == (1.1, round(2 / n, 3), 2, "earned")
    assert get["score"] == pytest.approx(1.0 * 2 / n * 1.1 * 1.0, abs=1e-4)
    assert world.rival in get["detail"] and get["prompts"] == [1]
    field, _, weak = world.headline
    assert f"names us only weakly ({field} = {weak})." in by["lift_on_page"]["detail"]
    assert by["counter_risk"]["detail"].endswith(f"raises {world.risks_said}")
    own = by["own_the_source"]
    assert own["type"] == "refresh" and own["answers"] == 2 and "Gemini" in own["detail"]
    strong = by["strengthen_page"]
    assert strong["gap"] == 0.6 and "question headings" not in strong["detail"]
    assert f"values not conveyed: {world.missing};" in strong["detail"]
    assert list(df["score"]) == sorted(df["score"], reverse=True)


def test_an_action_about_a_question_says_it_in_words_and_the_engine_by_its_name(con):
    df, _ = fired(con)
    for rule, engine in (("own_the_source", "ChatGPT"), ("seo_gap", "Google AI Overview")):
        [a] = df[df["rule"] == rule].to_dict("records")
        assert engine in a["title"] and f"“{a['facts']}”" in a["title"] and "#" not in a["title"]


def test_an_actions_link_lists_exactly_its_answers(con):
    """Where the list's filters can say which: otherwise the action has none."""
    df, _ = fired(con)
    listed = findings.get_actions(con, limit=50, end="2026-11-08")["rows"].rows
    by_title = {r["title"]: r for r in df.to_dict("records")}
    for row in listed:
        action = by_title[row["title"]]
        if "link" not in row:
            assert row["rule"] == "displace_competitor", row
            continue
        asked = parse_qs(urlsplit(row["link"].path).query)
        numbers = {k: [int(x) for x in v] for k, v in asked.items() if k in ("prompts", "page")}
        found = content.find_answers(con, branded=asked["branded"][0], end=asked["end"][0], limit=50,
                                     engines=asked.get("engines"), site=asked.get("site"), **numbers)
        assert {r["answer"] for r in found["rows"].rows} == set(action["answer_ids"]), row
    assert sum("link" in r for r in listed) >= 6


def test_ids_are_stable_across_windows(con):
    a, _ = fired(con)
    b, _ = fired(con, basis.Filters("oxylabs", "2026-11-08", 2))
    assert set(a["id"]) == set(b["id"]) and a["id"].is_unique


@pytest.fixture
def settings(con):
    """settings(key, value): stores one as it is, unchecked (None: no row), for the test."""
    before = con.execute("SELECT key, value FROM settings").fetchall()

    def store(key, value):
        con.execute("DELETE FROM settings WHERE key = ?", (key,))
        if value is not None:
            con.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
    yield store
    con.execute("DELETE FROM settings")
    con.executemany("INSERT INTO settings (key, value) VALUES (?, ?)", [tuple(r) for r in before])
    con.commit()


def test_settings_change_the_rules(con, settings):
    settings("actions", {"min_answers": 3})
    _, got = fired(con)
    assert {r for r, _ in got} == {"fix_broken_page", "strengthen_page", "reseller_cited"}   # need no minimum


def test_a_stored_setting_of_an_older_core_does_no_harm(con, settings):
    assert config_tables.setting(con, "actions") is None   # the seed stores none
    before, _ = fired(con)
    settings("actions", {**config_tables.ACTION_DEFAULTS, "lift_value": "other", "analysis": "gone",
                         "levers": {**config_tables.ACTION_DEFAULTS["levers"], "gone": 1}})
    assert config_tables.actions_settings(con) == config_tables.ACTION_DEFAULTS
    after, _ = fired(con)
    assert before.equals(after)


# ---- What the analysis found on a page ---------------------------------------------------------------------------------

@pytest.fixture
def found(con, world):
    """found(rows): what the analysis says of blog.example/weak, as (record, position, field, n, value)."""
    con.commit()
    rid = con.execute("SELECT o.output_id FROM current_outputs o JOIN pages p ON p.current_text_id = o.text_id "
                      "WHERE o.analysis = ? AND p.url = 'https://blog.example/weak'", (world.analysis,)).fetchone()[0]

    def store(rows):
        con.execute("DELETE FROM analysis_fields WHERE output_id = ?", (rid,))
        builders.fields(con, rid, rows)
    yield store
    con.rollback()


def lifted(con):
    """The details of the pages worth lifting."""
    df, _ = fired(con)
    return df.loc[df["rule"] == "lift_on_page", "detail"].tolist()


def test_every_weak_value_is_worth_lifting(con, world, settings, found):
    report = config_tables.setting(con, f"report.{world.analysis}")
    field, good, weak = world.headline
    report["headline"]["weak"] = both = [weak, "another"]
    settings(f"report.{world.analysis}", report)
    for value in both:
        found(flatten.flatten({field: value}))
        (detail,) = lifted(con)
        assert f"({field} = {value})" in detail
    found(flatten.flatten({field: good}))
    assert not lifted(con)


@pytest.mark.parametrize("values, weak, said", [([True, False], False, "false"), ([0, 1, 2], 1, "1")])
def test_a_weak_value_may_be_no_text(con, world, settings, found, values, weak, said):
    field = world.headline[0]
    schema = json.dumps({"type": "object", "properties": {field: {"enum": values}}})
    report = {"headline": {"field": field, "value": values[-1] if weak else values[0], "weak": [weak]}}
    assert config_tables.report_problems(report, flatten.fields(json.loads(schema))) == []
    con.execute("UPDATE analyses SET schema = ? WHERE name = ?", (schema, world.analysis))
    settings(f"report.{world.analysis}", report)
    found(flatten.flatten({field: weak}))
    (detail,) = lifted(con)
    assert f"({field} = {said})" in detail


def test_a_risk_without_its_value_is_left_out(con, world, found):
    record, _, enum, value = world.risks[0]
    found(flatten.flatten({record: [{enum: value, "quote": "a"}, {enum: None, "quote": "b"}]}))
    df, _ = fired(con)
    (risk,) = df[df["rule"] == "counter_risk"].to_dict("records")
    assert risk["title"] == f"Counter {value} on blog.example" and "nan" not in risk["detail"]
    assert risk["detail"].endswith(f"raises {value}: “a”" if world is worlds.HALL else f"raises {value}")


def second_risk(world):
    """A risk of the world's analysis beside `price`."""
    return "crowded" if world is worlds.HALL else "weight"


def countered(con, world, settings, found, ignore):
    """The actions against the risks of a page raising two, with `risks.ignore` as given (None: no key)."""
    report = config_tables.setting(con, f"report.{world.analysis}")
    if ignore is not None:
        report["risks"]["ignore"] = ignore
        settings(f"report.{world.analysis}", report)
    record, _, enum, _ = world.risks[0]
    found(flatten.flatten({record: [{enum: "price", "quote": "dear"}, {enum: second_risk(world), "quote": "so"}]}))
    df, _ = fired(con)
    assert "counter_risk" not in off(df)
    return df[df["rule"] == "counter_risk"].to_dict("records")


def test_an_ignored_risk_is_left_out_of_the_action(con, world, settings, found):
    (risk,) = countered(con, world, settings, found, [second_risk(world)])
    assert risk["title"] == "Counter price on blog.example"
    assert risk["detail"].endswith("raises price: “dear”" if world is worlds.HALL else "raises price")


def test_a_page_with_only_ignored_risks_gives_no_action(con, world, settings, found):
    assert countered(con, world, settings, found, ["price", second_risk(world)]) == []


@pytest.mark.parametrize("ignore", [None, []])
def test_no_ignored_risk_leaves_every_one(con, world, settings, found, ignore):
    (risk,) = countered(con, world, settings, found, ignore)
    assert risk["title"] == f"Counter {', '.join(sorted(['price', second_risk(world)]))} on blog.example"


def test_ignoring_a_risk_changes_no_figure(con, world, settings):
    record, _, _, value = world.risks[0]

    def counted():
        return ask.figures(con, F, [f"{world.analysis}.{record}"])["rows"]
    before = counted()
    report = config_tables.setting(con, f"report.{world.analysis}")
    report["risks"]["ignore"] = [value]
    settings(f"report.{world.analysis}", report)
    assert counted().equals(before) and before.loc[before["value"] == value, "k"].sum() > 0


# ---- What turns a rule off -------------------------------------------------------------------------------------------

def off(df):
    return {r["rule"]: r["reason"] for r in df.attrs["rules_off"]}


@pytest.mark.parametrize("rule", list(qa.RULES))
def test_a_lever_of_0_turns_any_rule_off(con, settings, rule):
    settings("actions", {"levers": {rule: 0}})
    df, got = fired(con)
    assert {r for r, _ in got} == set(qa.RULES) - {rule}
    assert off(df) == {rule: "off: its lever is 0 (Configuration › Actions)"}


def report_without(con, world, section, key=None):
    report = config_tables.setting(con, f"report.{world.analysis}")
    if key:
        report[section] = {k: v for k, v in report[section].items() if k != key}
    else:
        del report[section]
    return report


@pytest.mark.parametrize("section, key", [("headline", "weak"), ("headline", None)])
def test_lift_us_on_a_page_needs_a_weak_value(con, world, settings, section, key):
    settings(f"report.{world.analysis}", report_without(con, world, section, key))
    df, got = fired(con)
    assert {r for r, _ in got} == set(qa.RULES) - {"lift_on_page"}
    assert off(df) == {"lift_on_page": f"off: the report of `{world.analysis}` names no weak value (`headline.weak`)"}


@pytest.mark.parametrize("section, key", [("stances", "weak"), ("stances", None)])
def test_without_weak_stances_a_page_of_ours_is_still_old(con, world, settings, section, key):
    settings(f"report.{world.analysis}", report_without(con, world, section, key))
    df, got = fired(con)
    assert {r for r, _ in got} == set(qa.RULES)
    strong = df[df["rule"] == "strengthen_page"].iloc[0]
    assert strong["gap"] == 0.5 and strong["detail"].endswith(
        f"; dated {worlds.ABOUT_DATED}, over {config_tables.actions_settings(con)['stale_months']} months old.")
    assert off(df) == {"strengthen_page": f"off for brand values: the report of `{world.analysis}` names no weak "
                                          "value (`stances.weak`)"}


def test_a_page_without_question_headings_is_not_weak_for_that(con, world, settings):
    settings(f"report.{world.analysis}", report_without(con, world, "stances"))
    con.commit()
    con.execute("UPDATE page_texts SET modified = NULL WHERE modified = ?", (worlds.ABOUT_DATED,))
    try:
        _, got = fired(con)
        assert {r for r, _ in got} == set(qa.RULES) - {"strengthen_page"}
    finally:
        con.rollback()


def test_an_empty_list_is_off_on_purpose(con, world, settings):
    report = config_tables.setting(con, f"report.{world.analysis}")
    report["headline"]["weak"] = report["stances"]["weak"] = []
    settings(f"report.{world.analysis}", report)
    df, got = fired(con)
    assert "lift_on_page" not in {r for r, _ in got} and "not conveyed" not in " ".join(df["detail"])
    assert off(df) == {"lift_on_page": "off for this analysis (`headline.weak: []`)",
                       "strengthen_page": "off for brand values (`stances.weak: []`)"}


def test_counter_a_risk_needs_a_list_of_risks(con, world, settings):
    settings(f"report.{world.analysis}", report_without(con, world, "risks"))
    df, got = fired(con)
    assert {r for r, _ in got} == set(qa.RULES) - {"counter_risk"}
    assert off(df) == {"counter_risk": f"off: the report of `{world.analysis}` names no list of risks (`risks`)"}


def test_a_report_the_schema_no_longer_fits_breaks_nothing(con, world, settings):
    report = config_tables.setting(con, f"report.{world.analysis}")
    report["risks"]["enum"] = report["stances"]["field"] = report["headline"]["field"] = "gone"
    settings(f"report.{world.analysis}", report)
    df, got = fired(con)
    assert {r for r, _ in got} == set(qa.RULES) - {"lift_on_page", "counter_risk"}
    why = f"the schema of `{world.analysis}` no longer has the field its report names"
    assert off(df) == {"lift_on_page": f"off: {why} (`headline`)", "counter_risk": f"off: {why} (`risks`)",
                       "strengthen_page": f"off for brand values: {why} (`stances`)"}


def test_a_perspective_outside_the_analysis_turns_its_rules_off(con, world):
    df, got = fired(con, basis.with_perspective(con, F, world.sister))
    assert df.attrs["analysis"] is None
    assert not {r for r, _ in got} & {"lift_on_page", "counter_risk"}
    assert ("get_onto_page", "https://blog.example/key") in got   # names our other brand, not this one
    why = f"the main analysis, `{world.analysis}`, isn't about {world.sister} (Configuration › Analyses)"
    assert off(df) == {"lift_on_page": f"off: {why}", "counter_risk": f"off: {why}",
                       "strengthen_page": f"off for brand values: {why}"}


@pytest.mark.parametrize("change, why", [
    ("DELETE FROM analyses", "there is no main analysis"),
    ("UPDATE analyses SET config = REPLACE(config, '\"page\"', '\"answer\"')", "doesn't read pages"),
    ("DELETE FROM settings WHERE key LIKE 'report.%'", "has no report settings")])
def test_without_an_analysis_of_pages_its_rules_are_off(con, change, why):
    con.commit()
    con.execute(change)
    try:
        df, got = fired(con)
        assert not {r for r, _ in got} & {"lift_on_page", "counter_risk"} and "strengthen_page" in {r for r, _ in got}
        assert set(off(df)) == {"lift_on_page", "counter_risk", "strengthen_page"}
        assert all(why in reason for reason in off(df).values()), off(df)
    finally:
        con.rollback()


def test_every_rule_is_defined():
    assert set(qa.RULES) == set(definitions.RULES) == set(qa.STEPS)
    for d in definitions.RULES.values():
        assert d.name and d.short and d.full
    assert set(qa.RULES) == set(config_tables.ACTION_DEFAULTS["levers"])


# ---- Configuration and Data quality reads (operations/setup.py, quality.py) on the same fixture ----------------

from operations import quality as qq          # noqa: E402
from operations import setup as qc   # noqa: E402


def test_patterns_are_tested_before_saving(con, world):
    rival = world.rival.lower()
    r = qc.test_patterns(con, [rival], current=world.rival)
    assert r["before"] == r["matched"] and r["rows"].empty          # same patterns: nothing changes
    r = qc.test_patterns(con, [f"{rival} is"], current=world.rival)
    assert r["matched"]["answer"] < r["before"]["answer"] and set(r["rows"]["change"]) == {"removed"}
    r = qc.test_patterns(con, ["there are many|they abound"])
    assert r["before"] is None and r["matched"]["answer"] == 2 and set(r["rows"]["change"]) == {"matched"}
    with pytest.raises(Exception):
        qc.test_patterns(con, ["(unclosed"])


def test_brand_candidates_come_from_the_declared_field(con, world, settings):
    """The first world's report names one, the second's doesn't; whatever a result holds under that name."""
    con.commit()
    for column in ("text_id", "answer_id"):
        rid = con.execute(f"SELECT MIN(output_id) FROM current_outputs WHERE {column} IS NOT NULL").fetchone()[0]
        for n, name in enumerate(("Bramble Hollow", world.rival, "Bramble Hollow "), 1):
            builders.fields(con, rid, [("missed_brands", 0, "", n, name)])
    try:
        assert re.search(qc.suggest_pattern("Glass Dome"), "the glass  dome")
        declared = config_tables.setting(con, f"report.{world.analysis}")
        assert ("missed_brands_field" in declared) == (world is worlds.HALL)
        for report in (declared, {**declared, "missed_brands_field": "missed_brands"}):
            settings(f"report.{world.analysis}", report)
            cand = qc.candidates(con)
            if "missed_brands_field" in report:   # a tracked brand is no candidate
                assert cand["name"].tolist() == ["Bramble Hollow"]
                assert cand.iloc[0][["answers", "pages"]].tolist() == [2, 2]
                assert qc.candidates_off(con) is None
            else:
                assert cand.empty
                assert qc.candidates_off(con) == (f"The analysis `{world.analysis}` lists no missed brands "
                                                  "(`missed_brands_field` in its report settings).")
    finally:
        con.execute("DELETE FROM analysis_fields WHERE record = 'missed_brands'")


def test_unlabelled_domains_and_prompts(con, world):
    un = qc.unlabelled(con)
    assert "guide.example" in set(un["domain"]) and world.our_site not in set(un["domain"])
    p = qc.prompts(con)
    assert len(p) == {worlds.HALL: 20, worlds.BICYCLES: 4}[world] and {"weight", "active", "analyses"} <= set(p.columns)


def test_data_quality_reads(con, world):
    by = qq.answers_by_engine(con, F).set_index("engine")
    assert by.loc["google_ai_overview", "answered"] == 2 and by.loc["google_ai_overview", "no source"] == 2
    fm = qq.false_matches(con, F).set_index("brand")
    assert fm.loc[world.rival, "found"] == 3 and fm["flagged"].sum() == 0 and fm["confirmed"].sum() == 0
    assert qq.false_match_flags(con, F).empty
    s = qq.scraping(con)
    assert world.our_site in set(s["domain"]) and "gone 1" in s.set_index("domain").loc[world.our_site, "statuses"]
    far = qq.llm_marks(con)
    assert qq.evaluation(con).empty and dict(far.groupby("state")["records"].sum()) == {
        "done": 1 + 3, "due": 3}
