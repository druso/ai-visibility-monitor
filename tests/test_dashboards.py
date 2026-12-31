"""Dashboards: what a module may ask and how it is refused, its answer beside its tool's, the starters, the notes, the
charts. The pages: test_web_reading.py."""
import inspect
import json
import re
from urllib.parse import parse_qs, urlsplit

import metrics_db
import pytest
import test_mcp_content
from conftest import DATABASES
from tool_calls import TOOLS, call

from dashboards import boards, modules, text
from figures.fields import CannotAnswer
from storage import config_tables as ct, dashboards, db
from web import app, charts, draw

END = {"end": "2026-11-08"}
FIELD = "visits.verdict"
EVERY = {   # one of each kind; a new kind fails until it is here
    "figure": {"measures": [f"{FIELD}=good"]}, "trend": {"measures": ["visibility"], "top": 2},
    "breakdown": {"measures": ["visibility", "first_mention"], "by": ["brand"]}, "distribution": {"measures": [FIELD], "by": ["engine"]},
    "answers": {"columns": ["visits.flaws"]}, "sources": {"view": "pages"}, "actions": {}, "text": {"text": "See [these](/answers)."}}


def module(shows, **given):
    return {"shows": shows, "title": "A title", **given}


@pytest.fixture(scope="module", params=DATABASES)
def con(request, tmp_path_factory):
    from conftest import accounts_database
    folder = tmp_path_factory.mktemp("boards")
    with accounts_database(request.param, folder) as c:
        c.close()
        c = metrics_db.build(folder / "t.db" if request.param == "sqlite" else None)
        test_mcp_content.fill(c)
        ct.put_annotation(c, "ben", "2026-11-03", "The gate was repainted.")
        ct.put_annotation(c, "ben", "2026-11-04", "A new Gemini.", "gemini")
        c.commit()
        yield c
        c.close()


def store(con, *listed, key="mine"):
    con.execute("DELETE FROM dashboards WHERE key = ?", (key,))
    con.execute("INSERT INTO dashboards (key, title, weeks, pinned, position, modules) VALUES (?, 'Mine', 4, 0, 9, ?)",
                (key, json.dumps(listed)))
    con.commit()


# ---- Every kind --------------------------------------------------------------------------------------------------------

def test_every_kind_has_its_template_and_an_example():
    templates = {p.stem for p in (app.HERE / "templates" / "modules").iterdir()}
    assert set(modules.KINDS) == templates == set(EVERY) and set(draw.DRAWN) <= templates


@pytest.mark.parametrize("shows", EVERY)
def test_a_module_answers_what_its_question_does(con, shows):
    found = modules.answer(con, module(shows, **EVERY[shows]), END)
    assert found.problem is None
    kind = modules.KINDS[shows]
    if not kind.asks:
        assert found.found is None
        return
    assert kind.asks in TOOLS.values()   # what a module asks, an assistant can ask
    given = {k: v for k, v in EVERY[shows].items() if k != "top"} | kind.settled
    if shows == "trend":
        given |= {"by": ["week", "brand"], "brand": ["Our brands", *modules.metrics.top_competitors(con, modules.inputs.filters(con, **END), 2)]}
    same = call(con, kind.asks.__name__, **given, **END)
    assert json.loads(json.dumps(found.found["rows"].rows, default=str)) == same["rows"] and (same["rows"] or shows == "actions")


def test_a_module_takes_the_inputs_of_its_question_and_never_the_window():
    for kind in modules.KINDS.values():
        names = set(kind.inputs())
        assert not names & {*modules.PAGE, "con", *modules.COMMON}
        if kind.asks:
            known = set(inspect.signature(kind.asks).parameters)
            assert {*kind.settled, *kind.without} <= known and names <= known | set(kind.own)


REFUSED = [
    ({"shows": "pie"}, "shows is one of figure"), ({"shows": "figure", "measures": ["visibility"]}, "title"),
    (module("figure", measures=["nope"]), "unknown measure 'nope'"), (module("figure", measures=[FIELD]), "a figure is one number"),
    (module("figure", measures=["visibility"], by=["engine"]), "a figure takes shows"),
    (module("figure", measures=["visibility"], weeks=8), "weeks"), (module("figure", measures=["visibility"], width="wide"), "width"),
    (module("figure", measures=["visibility"], engines=["bing"]), "unknown engine 'bing'"),
    (module("figure", measures=["visibility"], branded="both"), "never pooled"),
    (module("trend", measures=["visibility"], by=["week"]), "by week already"),
    (module("trend", measures=[f"{FIELD}=good"], top=2), "metric of brands"), (module("trend", measures=["visibility"], top=9), "top"),
    (module("trend", measures=["site_citation_rate"], by=["site"]), "lines, and a trend holds"),
    (module("breakdown", measures=["visibility"]), "by"),
    (module("breakdown", measures=["visibility", "first_mention"], by=["engine", "group"]), "take one split"),
    (module("distribution", measures=["visibility"]), "analysis field"),
    (module("distribution", measures=[f"{FIELD}=good"]), "all its values"),
    (module("answers", limit=500), "limit"), (module("sources", view="maps"), "view"), (module("actions", rule="nope"), "unknown rule"),
    (module("text", text="<b>x</b>"), "holds HTML"), (module("text", text="![x](/x.png)"), "holds an image"),
    (module("text", text="[x](https://x.example)"), "links to https://x.example"),
    (module("text", text="[x](//x.example)"), "links to //x.example"), (module("text", text="<https://x.example>"), "holds HTML"),
]


@pytest.mark.parametrize("given, says", REFUSED)
def test_what_a_module_cant_be_is_said(con, monkeypatch, given, says):
    monkeypatch.setattr(modules, "MAX_LINES", 3)
    assert says in modules.answer(con, given, END).problem


def test_the_page_narrows_a_module_and_never_widens_it(con):
    one = module("breakdown", measures=["visibility"], by=["engine"], engines=["chatgpt", "gemini"])

    def engines(**view):
        return {r["engine"] for r in modules.answer(con, one, {**END, **view}).found["rows"].rows}
    assert engines() == {"chatgpt", "gemini"} and engines(engines=["gemini", "google_ai_mode"]) == {"gemini"}
    assert "Nothing to show with these filters" in modules.answer(con, one, {**END, "engines": ["google_ai_mode"]}).problem


def test_a_trend_shows_the_notes_of_its_engines(con):
    def notes(**given):
        found = modules.answer(con, module("trend", measures=["visibility"], **given), END).found
        return [m["text"] for m in found["marks"]]
    assert notes() == ["The gate was repainted.", "A new Gemini."] and notes(engines=["chatgpt"]) == ["The gate was repainted."]


# ---- A dashboard -------------------------------------------------------------------------------------------------------

def test_the_starters_are_there_and_need_no_analysis(con):
    assert [d["key"] for d in dashboards.listed(con) if d["pinned"]] == list(dashboards.starters()) == ["overview", "sources", "actions"]
    for key, board in dashboards.starters().items():
        assert boards.problems(key, board) == []
        assert not [m for m in board["modules"] for name in m.get("measures", []) if "." in name]
        assert [a.problem for a in boards.answers(con, board, END) if a.problem] == []


def test_a_schema_applied_again_brings_no_starter_back(tmp_path):
    path = tmp_path / "t.db"
    c = db.connect_sqlite(path)
    db.ensure_schema(c, "here")
    c.execute("DELETE FROM dashboards WHERE key = 'sources'")
    c.execute("UPDATE schema_version SET version = 14")
    db.ensure_schema(c, "here")
    assert [d["key"] for d in dashboards.listed(c)] == ["overview", "actions"]
    c.close()


def test_the_form_of_a_dashboard_is_checked_module_by_module():
    good = {"title": "T", "modules": [module("actions")]}
    assert boards.problems("why-not", good) == []
    said = boards.problems("Why not", {**good, "weeks": 99, "colour": "red", "modules": [module("actions"), module("figure")]})
    assert len(said) == 4 and "Why not" in said[0] and "module 2: measures" in said[3]
    assert "at most 12" in boards.problems("x", {**good, "modules": [module("actions")] * 13})[0]


def test_a_tool_gives_a_dashboard_as_it_is_stored(con):
    store(con, module("figure", measures=["visibility"]), module("figure", measures=["gone.field=x"]), module("text", text="Hello"))
    out = call(con, "get_dashboard", dashboard="mine", figures=True, **END)
    assert out["dashboard"] == "mine" and out["modules"][0] == module("figure", measures=["visibility"])
    assert out["module_1"]["rows"][0]["k"] and "unknown analysis" in out["module_2"]["problem"] and "module_3" not in out
    one = call(con, "get_dashboard", dashboard="mine", module=1, **END)
    assert one["rows"] == out["module_1"]["rows"] and one["window"].endswith("2026-11-08")
    with pytest.raises(modules.Invalid, match="has 3"):
        call(con, "get_dashboard", dashboard="mine", module=4)
    with pytest.raises(CannotAnswer, match="no dashboard 'x': "):
        call(con, "get_dashboard", dashboard="x")
    store(con, module("answers", columns=["visits.flaws"]))
    assert call(con, "get_dashboard", dashboard="mine", figures=True, **END)["web"]


# ---- Notes and charts --------------------------------------------------------------------------------------------------

def test_a_note_that_was_stored_with_more_than_it_may_hold_is_text():
    shown = text.html("<script>x</script> ![a](https://x.example/a.png) [b](javascript:x) [c](//x.example) **d** [e](/answers)")
    assert re.findall(r"<(\w+)", shown) == ["p", "strong", "a"] and 'href="/answers"' in shown


def test_a_chart_breaks_where_there_is_no_figure_and_keeps_its_labels_apart():
    weeks = ["2026-10-19", "2026-10-26", "2026-11-02"]
    series = [{"name": n, "us": n == "us", "points": list(zip(weeks, v))} for n, v in
              (("a", (.5, None, .5)), ("us", (.5, .5, .51)), ("b", (None, None, None)))]
    c = charts.lines(series, [{"date": "2026-10-28", "text": "x"}, {"date": "2020-01-01", "text": "before"}])
    assert [(s["name"], s["css"]) for s in c["series"]] == [("a", "s2"), ("us", "s1")]   # the one without figures has no line
    assert [len(s["segments"]) for s in c["series"]] == [0, 2] and len(c["series"][0]["dots"]) == 2
    assert [d["x"] for d in c["series"][1]["dots"]] == [0, 50, 100]
    assert abs(c["series"][0]["label_y"] - c["series"][1]["label_y"]) >= charts.LABEL_GAP and len(c["marks"]) == 1
    assert charts.lines([{"name": "a", "us": False, "points": [("2026-11-02", 0)]}])["series"][0]["css"] == "s1"


@pytest.mark.parametrize("highest, top", [(0, .02), (.07, .08), (.5, .5), (.93, 1), (1, 1), (7, 8), (4000, 4000)])
def test_an_axis_ends_on_a_round_number_above_the_highest(highest, top):
    end, ticks = charts.scale(highest)
    assert end == top and 2 <= len(ticks) <= 6 and ticks[0] == 0


FULL = {"k": 40, "n": 80, "rate": .5, "lo": .39, "hi": .61, "prev_n": 80, "prev_rate": .3, "change": "up", "small": True}


@pytest.mark.parametrize("row", [FULL, {"k": 40, "n": 80, "rate": .5}, {"n": 80, "mean": 3.2}, {"k": 0, "n": 0},
                                 {**{k: v for k, v in FULL.items() if k not in ("small", "lo", "hi")}, "change": "not tested"}])
@pytest.mark.parametrize("shows, given", [("figure", {}), ("breakdown", {"by": ["engine"]}), ("breakdown", {"by": ["engine", "group"]}),
                                          ("distribution", {})])
def test_a_figure_is_drawn_whatever_a_reply_leaves_out(row, shows, given):
    """A reply has no empty values, so any of them can be missing: of a large sample, most are."""
    found = {"us": "us", "rows": modules.findings.rows([{**row, "engine": "gemini", "group": "A"}])}
    m = {"answer": modules.Answer(module(shows, measures=["visibility"], **given), found, asked={"measures": ["visibility"]})}
    m |= draw.drawn(m["answer"])
    page = app._templates.get_template(f"modules/{shows}.html").render(m=m, module=m["answer"].module, found=found)
    assert ("50%" if "rate" in row else "3.20" if "mean" in row and shows != "distribution" else "none" if not row["n"] else "") in page
    assert ("up</strong>" in page) == (row.get("change") == "up")


def test_a_field_with_all_its_values_is_a_table_by_value_and_a_stance_is_grouped_by_item():
    def drawn(shows, rows, **given):
        found = {"us": "us", "rows": modules.findings.rows([{**r, "k": 1, "n": 4, "rate": .25} for r in rows])}
        return draw.drawn(modules.Answer(module(shows, measures=["a.values"], **given), found, asked={}))
    stances = [{"item": i, "value": v} for i in ("nature", "calm") for v in ("positive", "none")]
    groups = drawn("distribution", stances)["groups"]
    assert {g: [b["label"] for b in bars] for g, bars in groups.items()} == {g: ["positive", "none"] for g in ("nature", "calm")}
    table = drawn("breakdown", [{**r, "engine": "gemini"} for r in stances], by=["engine"])["table"]
    assert list(table["heads"]) == ["positive", "none"] and list(table["rows"]) == ["nature · Gemini", "calm · Gemini"]
    assert "bars" in drawn("breakdown", [{"value": "none", "engine": e} for e in ("gemini", "chatgpt")], by=["engine"])


def test_the_list_says_which_modules_there_are(con):
    assert set(call(con, "get_dashboard")["modules"]) == set(modules.KINDS)


def test_a_figure_links_to_the_answers_it_counts(con):
    """Its dashboard's own window and the engines that the page and the module both keep, in the link as in the figure."""
    shown = module("figure", measures=[f"{FIELD}=good"], engines=["chatgpt", "gemini"])
    [a] = boards.answers(con, {"weeks": 2, "modules": [shown]}, {**END, "engines": ["gemini", "google_ai_mode"]})
    asked = parse_qs(urlsplit(draw.drawn(a)["link"]).query)
    assert (asked["weeks"], asked["engines"], asked["fields"]) == (["2"], ["gemini"], [f"{FIELD}=good"])
    found = call(con, "find_answers", weeks=2, engines=["gemini"], branded="non-branded", fields=[f"{FIELD}=good"], **END)
    assert found["total"] == a.found["rows"].rows[0]["k"]
