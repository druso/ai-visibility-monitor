"""The MCP tools for findings (mcpserver/findings.py): their figures are figures.ask's, and a reply says what a reader must
know beside them."""
import metrics_db
import pytest
from conftest import DATABASES, database
from tool_calls import call

from figures import ask, basis, definitions, fields, metrics
from mcpserver.reply import Invalid
from storage import db

END = "2026-11-08"
F = basis.Filters("oxylabs", END, 4)


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    c = metrics_db.build(tmp_path_factory.mktemp("findings") / "t.db")
    yield c
    c.close()


def figures(con, *measures, **given):
    return call(con, "get_figures", measures=list(measures), end=END, **given)


@pytest.mark.parametrize("key", [k for k, fn in metrics.METRICS.items() if k != "headline_rate"])
def test_a_metric_is_figures_asks(con, key):
    fn = metrics.METRICS[key]
    by = [fn.unit[0].removesuffix("_id")] if fn.unit and fn.unit != metrics.BRAND and fn.unit[0] == "site" else []
    given = {"page": [1]} if key == "page_citation_rate" else {}
    f = basis.Filters("oxylabs", END, 4, pages=(1,)) if given else F
    want = ask.figures(con, f, [key], by)["rows"]
    out = figures(con, key, by=by, **given)
    assert [(r["k"], r["n"], r["change"]) for r in out["rows"]] == \
           [(int(k), int(n), c) for k, n, c in zip(want["k"], want["n"], want["change"])]
    assert out["window"] == "2026-10-12 to 2026-11-08" and out["compared_with"] == "2026-09-14 to 2026-10-11"
    assert out["us"] == basis.US and out["prompts"] == "non-branded"


def test_change_is_always_said(con):
    row, = figures(con, "visibility")["rows"]
    assert row["change"] == ask.NOTHING_EARLIER and row["small"] is True
    assert "The window before has no answers to compare with." in figures(con, "visibility")["notes"]
    out = figures(con, "visibility", compare=False)
    assert "change" not in out["rows"][0] and "compared_with" not in out and "changes_tested" not in out


def test_a_significant_change_is_named_whatever_the_rows_asked_for(con, monkeypatch):
    real = ask.figures

    def changed(*args):
        found = real(*args)
        rows = found["rows"].assign(prev_n=50, prev_k=40, prev_rate=0.8, change=ask.DOWN, small=False)
        return {**found, "rows": rows, "significant": rows, "tests": len(rows)}
    monkeypatch.setattr(ask, "figures", changed)
    out = figures(con, "visibility", by=["brand"], limit=1)
    assert out["given"] == 1 < out["total"] == out["changes_tested"] == len(out["significant_changes"])
    assert "Rosewood Gardens: down, 80.0% to 50.0%" in out["significant_changes"]


def test_a_prompt_and_a_page_are_named(con):
    number, text = con.execute("SELECT number, text FROM prompts WHERE number = 1").fetchone()
    assert [r["prompt"] for r in figures(con, "visibility", by=["prompt"])["rows"]] == [f"{number}: {text}"]
    row, = figures(con, "page_citation_rate", page=[3])["rows"]
    assert row["page_id"] == 3 and row["url"] == "https://guide.example/x"


def test_rows_go_on_and_can_be_sorted(con):
    out = figures(con, "visibility", by=["brand"], sort="rate")
    rates = [r["rate"] for r in out["rows"]]
    assert rates == sorted(rates, reverse=True) and len(rates) > 2
    one = figures(con, "visibility", by=["brand"], sort="rate", limit=1, from_row=1)
    assert one["rows"] == out["rows"][1:2] and one["next_from"] == 2
    with pytest.raises(Invalid, match="needs compare"):
        figures(con, "visibility", by=["week"], sort="change")


def test_notes_say_what_the_filters_cannot(con):
    out = figures(con, "ai_answer_rate")
    assert "ai_answer_rate counts every prompt, those naming us included." in out["notes"]
    out = figures(con, "visibility", branded="branded")
    assert out["prompts"] == "branded" and any("by construction" in n for n in out["notes"])
    assert any("weeks ending with it" in n for n in figures(con, "visibility", by=["week"])["notes"])


def test_only_a_free_text_field_brings_web_text(con):
    assert "web" not in figures(con, "orchard_hall.prominence")
    assert figures(con, "orchard_hall.missed_brands")["web"]


@pytest.mark.parametrize("given, says", [
    ({"measures": ["nope"]}, "visibility"), ({"measures": ["headline_rate"]}, "ask for the field itself"),
    ({"measures": ["visibility"], "by": ["colour"]}, "unknown split"),
    ({"measures": ["visibility"], "branded": "both"}, "never pooled"),
    ({"measures": ["orchard_hall.prominence"], "perspective": "River Cabins"}, "Orchard Hall")])
def test_what_cannot_be_asked_says_what_can(con, given, says):
    with pytest.raises((Invalid, fields.CannotAnswer), match=says):
        call(con, "get_figures", **given)


# ---- The data model --------------------------------------------------------------------------------------------------

def test_the_data_model_lists_what_can_be_asked(con):
    out = call(con, "get_data_model")
    assert set(out["metrics"]) == set(metrics.METRICS) - {"headline_rate"}
    names = [x["field"] for x in out["analyses"][0]["fields"]]
    assert "orchard_hall.prominence" in names and all(x["test_score"] for x in out["analyses"][0]["fields"])
    items = [i for x in out["analyses"][0]["fields"] for i in x.get("items", [])]
    assert not set(items) & set(names)   # an item of a stance is under its field only
    for name in names:
        assert call(con, "get_data_model", item=name)["field"] == name


def test_anything_in_it_can_be_read_in_full(con):
    for kind, known in (("metric", definitions.METRICS), ("rule", definitions.RULES), ("term", definitions.TERMS)):
        for key, d in known.items():
            out = call(con, "get_data_model", item=key)
            assert out["full"] == d.full
    assert call(con, "get_data_model", item="orchard_hall")["analysis"] == "orchard_hall"
    with pytest.raises(Invalid, match="visibility"):
        call(con, "get_data_model", item="nope")


# ---- The overview ----------------------------------------------------------------------------------------------------

@pytest.fixture(params=DATABASES)
def fresh(request, tmp_path):
    with database(request.param, tmp_path / "fresh.db") as c:
        yield c


def test_the_overview_opens_with_the_main_figures(con):
    out = call(con, "get_overview")
    assert [r["measure"] for r in out["figures"]["rows"]] == [
        "visibility", "share_of_voice", "domain_citation_rate", "ai_answer_rate"]
    assert out["main_analysis"] == "orchard_hall" and out["tracked"]["ours"][0] == "Orchard Hall"
    assert out["collected"]["collections"] == 2


def test_a_new_project_has_an_overview_without_figures(fresh):
    db.seed(fresh)
    out = call(fresh, "get_overview")
    assert "figures" not in out and "no figures" in out["be_careful"][0]
    assert call(fresh, "get_data_model")["metrics"]


def test_a_comparison_of_brands_names_the_prompts_that_ask_for_one(tmp_path):
    con = metrics_db.build(tmp_path / "t.db")
    given = {"measures": ["visibility"], "end": END}
    assert "Not in these figures" not in " ".join(call(con, "get_figures", by=["brand"], **given)["notes"])
    answer, number = con.execute("SELECT a.answer_id, p.number FROM current_answers a JOIN prompts p ON p.id = a.prompt_id "
                                 "JOIN question_brands q ON q.answer_id = a.answer_id ORDER BY a.due_at DESC").fetchone()
    con.execute("INSERT INTO question_brands (answer_id, brand_id, kind) SELECT ?, id, kind FROM brands "
                "WHERE name = 'Rosewood Gardens'", (answer,))
    said = f"compare us with a competitor. For who is preferred, read their answers too (find_answers, prompts): {number}: "
    assert said in " ".join(call(con, "get_figures", by=["brand"], **given)["notes"])
    assert said in " ".join(call(con, "get_figures", brand=["Rosewood Gardens"], **given)["notes"])
    for more in ({"brand": ["Hidden Garden"]}, {"by": ["engine"]}, {"by": ["brand"], "branded": "branded"}):
        assert "Not in these figures" not in " ".join(call(con, "get_figures", **more, **given)["notes"])
    con.close()
