"""The eval runner: cases load and build production's requests, expectations score as documented, and the
runner retries like production, all without the network."""
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from builders import FakeAzure

import config
from llm import definitions, evaluate
from storage import db
from tasks import evaluate as runner

ROOT = Path(__file__).parent.parent
ANALYSIS = config.ANALYSES_DIR / "orchard_hall"


def obj(**props):
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def enum(*values):
    return {"type": "string", "enum": list(values)}


TEXT = {"type": "string"}


def main_schema(risks, values):
    """The test analysis's schema with other risks and values (an older or newer version of it)."""
    s = json.loads((ANALYSIS / "schema.json").read_text())
    s["properties"]["risks"]["items"]["properties"]["risk"] = enum(*risks)
    s["properties"]["values"] = obj(**{v: obj(stance=enum("positive", "negative", "none"), quote=TEXT) for v in values})
    return s


V2_VALUES = ["signature", "wellbeing", "nature", "setting", "flexibility"]
V1 = main_schema(["crowds", "price", "touristy", "authenticity", "closures", "booking", "other"],
                 ["heritage", "one_of_a_kind", "wellbeing", "origin", "well_kept", "setting", "flexibility"])
V2 = main_schema(["crowded", "price", "authenticity", "closures", "booking", "other"], V2_VALUES)


def reply(schema_values, **over):
    """A reply with nothing raised: every value `none`, no risks."""
    data = {"prominence": "key", "sentiment": "positive", "risks": [], "false_matches": [], "missed_brands": [],
            "values": {v: {"stance": "none", "quote": ""} for v in schema_values}}
    data.update(over)
    return data


def test_every_case_loads_and_builds_a_request():
    cases = evaluate.load_cases(ANALYSIS / "eval")
    assert len(cases) >= 3 and len({c["id"] for c in cases}) == len(cases)
    d = definitions.load(ANALYSIS)
    assert evaluate.check(cases, {"current": d["schema"]}) == []
    for c in cases:
        req = evaluate.build_request(d, c)
        assert c["text"][:40] in req["user"] and "{{" not in req["system"] + req["user"]
        assert req["schema"]["properties"]["false_matches"]["items"].get("enum", []) == c["brands_found"]
        for v in (V1, V2):   # every expectation scores, whatever the variant
            assert evaluate.score(c, {"data": None}, v, req["quote_fields"])


def case(**expect):
    return {"id": "c", "problem": "P1", "expect": expect}


QF = ["risks.quote", "values.*.quote"]


def test_score_a_list_of_objects_stances_and_not_applicable():
    data = reply(V2_VALUES, risks=[{"risk": "price", "quote": "Rosewood Gardens is cheaper"}],
                 values={**{v: {"stance": "none", "quote": ""} for v in V2_VALUES},
                         "nature": {"stance": "negative", "quote": "man-made"}})
    c = case(risks={"present": ["price", "crowded"], "absent": ["booking"]},
             values={"nature": "negative", "signature": "not_none"}, sentiment=["positive", "mixed"])
    rows = {r["field"]: r["ok"] for r in evaluate.score(c, {"data": data}, V2, QF)}
    assert rows == {"risks.price": True, "risks.crowded": False, "risks.booking": True,
                    "values.nature": True, "values.signature": False, "sentiment": True}
    v1 = {r["field"]: r["ok"] for r in evaluate.score(c, {"data": data}, V1, QF)}
    assert v1["risks.crowded"] is None and v1["values.nature"] is None   # n/a for v1


def test_score_attribution_quotes_and_false_matches():
    data = reply(V2_VALUES, risks=[{"risk": "booking", "quote": "We do advise that you book Rosewood Gardens "
                                                                         "tickets in advance"}],
                 false_matches=["Orchard Hall"])
    c = case(not_quoted=["book Rosewood Gardens tickets"], false_matches=["Orchard Hall"], quotes="first_attempt")
    rows = {r["field"]: r for r in evaluate.score(c, {"data": data, "first_ok": False, "first_error": "x"},
                                                  V2, QF)}
    assert rows["attribution"]["ok"] is False and "book Rosewood Gardens tickets" in rows["attribution"]["got"]
    assert rows["false_matches"]["ok"] is True and rows["quotes"]["ok"] is False
    # no valid reply: every applicable expectation fails
    assert all(r["ok"] is False for r in evaluate.score(c, {"data": None}, V2, QF))


def test_score_missed_brands():
    """Listed names are matched folded and either way round ("Quillibrand Church" counts as Quillibrand)."""
    data = reply(V2_VALUES, missed_brands=["Quillibrand Church", "Mazeworld (Tollan)"])
    c = case(missed_brands={"present": ["Mazeworld"], "absent": ["Quillibrand", "The Gatehouse"]})
    rows = {r["field"]: r["ok"] for r in evaluate.score(c, {"data": data}, V2, QF)}
    assert rows == {"missed_brands.Mazeworld": True, "missed_brands.Quillibrand": False,
                    "missed_brands.The Gatehouse": True}
    assert all(r["ok"] is False for r in evaluate.score(c, {"data": None}, V2, QF))


# ---- Any analysis: fields named and shaped unlike the test analysis's --------------------------------------------------

GARDEN = obj(
    verdict=enum("go", "maybe", "skip"),
    entries={"type": "array", "items": obj(plant=enum("rose", "yew"), season=enum("spring", "autumn"), words=TEXT)},
    themes=obj(maze=obj(view=enum("praised", "panned", "unmentioned"), words=TEXT),
               tearoom=obj(view=enum("praised", "unmentioned"), words=TEXT)),
    visit=obj(length=enum("short", "long"), note=TEXT),
    topics={"type": "array", "items": enum("tour", "tour_guide")},
    confused_with={"type": "array", "items": {"type": "string", "enum": "{{brands_found_list}}"}},
    neighbours={"type": "array", "items": TEXT},
    years={"type": "array", "items": {"type": "integer"}},
    summary=TEXT, stars={"type": "integer"}, open_now={"type": "boolean"})
SEEN = {"verdict": "maybe", "entries": [{"plant": "rose", "season": "autumn", "words": "late roses"}],
        "themes": {"maze": {"view": "praised", "words": "a clever maze"}, "tearoom": {"view": "unmentioned", "words": ""}},
        "visit": {"length": "short", "note": ""}, "topics": ["tour_guide"], "confused_with": ["Orchard Hall"],
        "neighbours": ["Rosewood Gardens (Ellerton)"], "years": [], "summary": "", "stars": 4, "open_now": True}


def scored(expect, data=SEEN, schema=GARDEN):
    return {r["field"]: r["ok"] for r in evaluate.score(case(**expect), {"data": data}, schema, ["entries.words"])}


@pytest.mark.parametrize("expect, rows", [
    ({"verdict": "maybe"}, {"verdict": True}),
    ({"verdict": ["go", "skip"]}, {"verdict": False}),
    ({"verdict": "closed"}, {"verdict": None}),
    ({"verdict": ["closed", "maybe"]}, {"verdict": True}),             # one accepted value it has is enough
    ({"visit.length": "short"}, {"visit.length": True}),               # an enum inside an object
    ({"entries": {"present": ["rose", "yew"], "absent": ["spring", "tulip"]}},     # values of either enum
     {"entries.rose": True, "entries.yew": False, "entries.spring": True, "entries.tulip": None}),
    ({"themes": {"maze": "praised", "tearoom": "not_praised", "lake": "praised"}},
     {"themes.maze": True, "themes.tearoom": True, "themes.lake": None}),
    ({"themes": {"maze": "not_praised", "tearoom": "panned"}},         # each key has its own values
     {"themes.maze": False, "themes.tearoom": None}),
    ({"confused_with": ["Orchard Hall"]}, {"confused_with": True}),
    ({"confused_with": []}, {"confused_with": False}),
    ({"neighbours": {"present": ["rosewood gardens"], "absent": ["Quillibrand"]}},
     {"neighbours.rosewood gardens": True, "neighbours.Quillibrand": True}),
    ({"topics": {"present": ["tour_guide"], "absent": ["tour", "shop"]}},   # fixed values: exact, never contained
     {"topics.tour_guide": True, "topics.tour": True, "topics.shop": None}),
    ({"topics": ["shop"]}, {"topics": None}),
    ({"not_quoted": ["Late roses"]}, {"attribution": False}),
])
def test_each_field_kind_scores_whatever_its_name(expect, rows):
    assert scored(expect) == rows
    # no valid reply: what applies fails, what doesn't stays n/a
    assert scored(expect, None) == {k: None if v is None else False for k, v in rows.items()}


def test_a_field_the_variant_lacks_or_shapes_otherwise_is_not_applicable():
    older = obj(verdict={"type": "array", "items": enum("go")}, summary=TEXT)
    expect = {"verdict": "go", "entries": {"present": ["rose"]}, "themes": {"maze": "praised"}, "neighbours": ["A"]}
    assert scored(expect, {"verdict": ["go"], "summary": ""}, older) == {
        "verdict": None, "entries.rose": None, "themes.maze": None, "neighbours": None}
    assert evaluate.check([case(**expect)], {"old": older, "new": GARDEN}) == []


@pytest.mark.parametrize("field, want, problem", [
    ("weather", "fine", "no scored variant has this field"),
    ("summary", "short", "no fixed values"),
    ("stars", 4, "no fixed values"),
    ("open_now", True, "no fixed values"),
    ("years", [1890], "no fixed values"),
    ("verdict", {"present": ["go"]}, "a value or a list"),
    ("verdict", [], "a value or a list"),
    ("verdict", True, "quote it"),                                     # `verdict: yes`
    ("entries", ["rose"], "present"),
    ("entries", {"absent": "rose"}, "present"),                        # not a list: would go letter by letter
    ("themes", "praised", "<key>"),
    ("themes", {"maze": ["praised"]}, "<key>"),
    ("neighbours", "Quillibrand", "list of names"),
    ("neighbours", {"present": [""]}, "names as text"),
    ("quotes", "always", "first_attempt"),
    ("not_quoted", "late roses", "list of phrases"),
])
def test_an_expectation_no_variant_can_express_is_refused(field, want, problem):
    with pytest.raises(ValueError) as e:
        evaluate.check([case(verdict="go"), {**case(**{field: want}), "id": "c2"}], {"a": GARDEN, "b": GARDEN})
    assert f"case c2: {field}: " in str(e.value) and problem in str(e.value) and "case c:" not in str(e.value)


def test_a_value_no_variant_has_is_reported_not_refused():
    never = evaluate.check([case(verdict="mabye", themes={"maze": "not_prased", "lake": "praised"},
                                 entries={"absent": ["rose", "tulip"]})], {"a": GARDEN})
    assert never == ["c: verdict", "c: themes.maze", "c: themes.lake", "c: entries.tulip"]


def test_rates_and_consistency_go_by_kind():
    expect = {"entries": {"present": ["rose", "yew"]}, "themes": {"maze": "praised"}, "visit.length": "short",
              "neighbours": {"present": ["Rosewood Gardens"]}, "topics": {"absent": ["tour"]}}
    c = case(**expect)
    other = {**SEEN, "verdict": "go", "neighbours": [], "summary": "Other words",
             "entries": [{"plant": "rose", "season": "autumn", "words": "other"}] * 2}
    results = [{"variant": "v", "case": "c", "run": i, "outcome": {"data": d},
                "rows": evaluate.score(c, {"data": d}, GARDEN, [])} for i, d in enumerate((SEEN, other), 1)]
    s = evaluate.summarise([c], results, {"v": GARDEN})["v"]
    assert s["fields"] == {"entries": 0.5, "entries.rose": 1.0, "entries.yew": 0.0, "themes": 1.0, "themes.maze": 1.0,
                           "visit.length": 1.0, "neighbours.Rosewood Gardens": 0.5, "topics": 1.0, "topics.tour": 1.0}
    # verdict, entries, two themes, visit.length, topics, confused_with; only the verdict changed. Free text, open
    # lists of names and quotes don't count.
    assert s["consistency"] == 6 / 7


def azure(*replies):
    """Azure giving these replies in turn, the last one again and again."""
    replies = list(replies)
    return FakeAzure(lambda body: replies.pop(0) if len(replies) > 1 else replies[0], tokens=(1000, 100))


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    yield c
    c.close()


def test_run_retries_a_bad_quote_and_writes_the_report(con, tmp_path):
    con.execute("DELETE FROM eval_cases WHERE case_id <> 'p2-booking-guide-pointer'")
    con.execute("UPDATE eval_cases SET expected = ?", (json.dumps({"problem": "P2", "source": {"page": 10}, "expect": {
        "risks": {"absent": ["booking"]}, "quotes": "first_attempt"}}),))
    values = definitions.load(ANALYSIS)["schema"]["properties"]["values"]["properties"]
    bad = reply(values, risks=[{"risk": "booking", "quote": "Tickets sell out weeks ahead every single day"}])
    good = reply(values, prominence="passing", sentiment="neutral")
    cl = azure(bad, good)
    md, out = runner.run(cl, con, "orchard_hall", None, runs=1, out_dir=tmp_path / "out", workers=1,
                         log=lambda *_: None)
    assert len(cl.bodies) == 2 and "previous reply to this request was rejected" in \
        cl.bodies[1]["messages"][-1]["content"]
    res = [json.loads(l) for l in (out / "results.jsonl").read_text().splitlines()]
    o = res[0]["outcome"]
    assert o["attempts"] == 2 and o["first_ok"] is False and o["input_tokens"] == 2000
    assert {r["field"]: r["ok"] for r in res[0]["rows"]} == {"risks.booking": True, "quotes": False}
    assert "| P2 | 0% |" in md and (out / "report.md").exists()
    value = runner.publish(con, "orchard_hall", out, "Tester")   # the run was on the database's current version
    assert value["version"] == res[0]["version"] and value["cases"] == 1


def test_variant_folders_are_scored_on_the_databases_cases(con, tmp_path):
    draft = shutil.copytree(ANALYSIS, tmp_path / "draft" / "orchard_hall", ignore=shutil.ignore_patterns("eval"))
    (draft / "prompt.md").write_text((draft / "prompt.md").read_text() + "\nBe brief.")
    values = definitions.load(ANALYSIS)["schema"]["properties"]["values"]["properties"]
    _, out = runner.run(azure(reply(values)), con, "orchard_hall", [draft], runs=1, only=["p3-"],
                        out_dir=tmp_path / "out", log=lambda *_: None)
    res = [json.loads(l) for l in (out / "results.jsonl").read_text().splitlines()]
    assert [(r["case"], r["version"]) for r in res] == [("p3-crowded-control", definitions.load(draft)["version"])]


def test_a_bad_expectation_stops_the_run_before_any_request(con, tmp_path):
    con.execute("UPDATE eval_cases SET expected = REPLACE(expected, '\"sentiment\"', '\"mood\"') "
                "WHERE case_id = 'p3-crowded-control'")
    cl = azure({})
    with pytest.raises(ValueError, match="p3-crowded-control: mood: no scored variant has this field"):
        runner.run(cl, con, "orchard_hall", None, out_dir=tmp_path / "out", log=lambda *_: None)
    with pytest.raises(ValueError, match="no test cases of gone"):
        runner.run(cl, con, "gone", None, out_dir=tmp_path / "out", log=lambda *_: None)
    assert not cl.bodies and not (tmp_path / "out").exists()


def test_the_templates_eval_starter_works_with_the_template():
    folder = ROOT / "templates" / "analysis"
    d = definitions.from_parts(**{**definitions.read_folder(folder), "name": "my_analysis"})
    cases = evaluate.load_cases(folder / "eval")
    assert [bool(c.get("control")) for c in cases] == [False, True]
    assert evaluate.check(cases, {"template": d["schema"]}) == []
    for c in cases:
        assert "{{" not in evaluate.build_request(d, c)["user"]


def test_a_rate_limit_waits_without_using_an_attempt(monkeypatch):
    from connectors import azure_openai
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    values = definitions.load(ANALYSIS)["schema"]["properties"]["values"]["properties"]
    calls = {"n": 0}

    def flaky(**body):
        calls["n"] += 1
        if calls["n"] <= 2:   # what llm.call raises for Azure's HTTP 429
            raise azure_openai.RequestFailed("HTTP 429: exceeded token rate limit")
        return azure(reply(values))._create(**body)

    cl = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=flaky)))
    c = evaluate.load_cases(ANALYSIS / "eval", ["p2-booking-guide-pointer"])[0]
    out = runner.run_case(cl, evaluate.build_request(definitions.load(ANALYSIS), c), ["gpt-4.1-mini-global-standard"])
    assert out["attempts"] == 1 and out["first_ok"] and out["rate_waits"] == 2


def test_publish_writes_the_current_versions_pass_rates_and_the_dashboard_reads_them(tmp_path, monkeypatch):
    import config
    from figures import analyses as qa
    from operations import quality as qq
    from storage import config_tables
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    con = db.connect()
    d = definitions.load(ANALYSIS)
    db.seed(con)
    case_id = evaluate.load_cases(ANALYSIS / "eval")[0]["id"]
    run = tmp_path / "20261113T170706Z"
    run.mkdir()
    rows = [{"field": "prominence", "ok": True}, {"field": "risks.booking", "ok": False}]
    lines = [{"variant": "orchard_hall", "version": d["version"], "case": case_id, "problem": "P1", "run": 1,
              "outcome": {"data": {}, "model": "gpt-4.1-mini-global-standard"}, "rows": rows},
             {"variant": "old", "version": "0fd6046338", "case": case_id, "problem": "P1", "run": 1,
              "outcome": {"data": {}, "model": "gpt-6-luna-global-standard"}, "rows": [{"field": "prominence", "ok": False}]}]
    (run / "results.jsonl").write_text("\n".join(json.dumps(x) for x in lines))
    value = runner.publish(con, "orchard_hall", run, "tester")
    # the current version only; the list of risks also gets a rate of its own, what the dashboard's label looks up
    assert value["fields"] == {"prominence": 1.0, "risks": 0.0, "risks.booking": 0.0}
    assert qa.evaluated(con, "orchard_hall", "prominence") == 1.0
    assert set(qq.evaluation(con)["current"]) == {True}
    con.execute("UPDATE analyses SET version = 'newer'")   # a new prompt: the evaluation no longer applies
    assert qa.evaluated(con, "orchard_hall", "prominence") is None
    assert con.execute("SELECT editor FROM config_changes WHERE key = 'eval.orchard_hall'").fetchone()[0] == "tester"
    con.execute("UPDATE analyses SET version = 'other'")
    with pytest.raises(ValueError, match="no variant"):
        runner.publish(con, "orchard_hall", run, "tester")
    # an analysis without cases of its own, scored as a variant on orchard_hall's cases
    config_tables.add_version(con, "orchard_hall_luna", "0fd6046338", {}, "", d["schema"])
    value = runner.publish(con, "orchard_hall", run, "tester", "orchard_hall_luna")
    assert value["version"] == "0fd6046338" and value["fields"] == {"prominence": 0.0}
    assert con.execute("SELECT 1 FROM config_changes WHERE key = 'eval.orchard_hall_luna'").fetchone()
    con.close()
