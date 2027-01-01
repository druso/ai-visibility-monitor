"""Dashboards: what a module may ask and how it is refused, its answer beside its tool's, the starters, the notes, the
charts. The pages: test_web_reading.py."""
import inspect
import json
import re
from urllib.parse import parse_qs, urlsplit

import builders
import config
import metrics_db
import pytest
import test_mcp_content
from conftest import DATABASES
from tool_calls import TOOLS, call

from dashboards import boards, modules, text
from figures import actions
from figures.fields import CannotAnswer
from storage import config_tables as ct, dashboards, db
from web import app, charts, draw
from web.text import in_words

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
                                 {**{k: v for k, v in FULL.items() if k not in ("small", "lo", "hi")}, "change": "too few answers to test a change"}])
@pytest.mark.parametrize("shows, given", [("figure", {}), ("breakdown", {"by": ["engine"]}), ("breakdown", {"by": ["engine", "group"]}),
                                          ("distribution", {})])
def test_a_figure_is_drawn_whatever_a_reply_leaves_out(row, shows, given):
    """A reply has no empty values, so any of them can be missing: of a large sample, most are."""
    found = {"us": "us", "rows": modules.findings.rows([{**row, "engine": "gemini", "group": "A"}])}
    m = {"answer": modules.Answer(module(shows, measures=["visibility"], **given), found, asked={"measures": ["visibility"]})}
    m |= draw.drawn(None, m["answer"])
    page = app._templates.get_template(f"modules/{shows}.html").render(m=m, module=m["answer"].module, found=found)
    assert ("50%" if "rate" in row else "3.20" if "mean" in row and shows != "distribution" else "none" if not row["n"] else "") in page
    assert ("up</strong>" in page) == (row.get("change") == "up")


def test_a_field_with_all_its_values_is_a_table_by_value_and_a_stance_is_grouped_by_item():
    def drawn(shows, rows, **given):
        found = {"us": "us", "rows": modules.findings.rows([{**r, "k": 1, "n": 4, "rate": .25} for r in rows])}
        return draw.drawn(None, modules.Answer(module(shows, measures=["a.values"], **given), found, asked={"about": "pages", "measures": ["a.values"]}))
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
    asked = parse_qs(urlsplit(draw.drawn(con, a)["links"]["k"]).query)
    assert (asked["weeks"], asked["engines"], asked["fields"]) == (["2"], ["gemini"], [f"{FIELD}=good"])
    found = call(con, "find_answers", weeks=2, engines=["gemini"], branded="non-branded", fields=[f"{FIELD}=good"], **END)
    assert found["total"] == a.found["rows"].rows[0]["k"]


# ---- Bars, words and what is missing ------------------------------------------------------------------------------------

def drawn_rows(con, **given):
    """[(a row of a module on the whole window, its links)], of its figure, its bars or its cells."""
    [a] = boards.answers(con, {"weeks": 4, "modules": [module(**given)]}, END)
    found = draw.drawn(con, a)
    if "row" in found:
        return [(found["row"], found["links"])]
    if "table" in found:
        return [(c["row"], c["links"]) for cells in found["table"]["rows"].values() for c in cells.values()]
    return [(b["row"], b["links"]) for b in found.get("bars") or [b for bars in found["groups"].values() for b in bars]]


def links(con, **given):
    """[(a row, the link of what it counts)]."""
    return [(row, found.get("k")) for row, found in drawn_rows(con, **given)]


def listed(con, link):
    """How many answers the list at this address holds, as find_answers reads it."""
    asked = parse_qs(urlsplit(link).query)
    one = {k: v[0] for k, v in asked.items() if k in ("branded", "end", "provider", "perspective")}
    many = {k: v for k, v in asked.items() if k in ("engines", "groups", "brand", "site", "fields")}
    numbers = {k: [int(x) for x in v] for k, v in asked.items() if k in ("prompts", "page")}
    return call(con, "find_answers", **{"branded": "both", **one}, **many, **numbers)["total"]


def test_a_measure_of_no_answer_says_so_where_there_are_answers(con):
    [a] = boards.answers(con, {"weeks": 4, "modules": [module("figure", measures=["cited_when_ranking"])]}, END)
    assert not any(r["n"] for r in a.found["rows"].rows)
    assert draw.drawn(con, a)["nothing"] == "No answer with these filters meets this measure's condition."


def source_rows(con, view, **given):
    [a] = boards.answers(con, {"weeks": 4, "modules": [module("sources", view=view, **given)]}, END)
    return draw.drawn(con, a)["rows"]


@pytest.mark.parametrize("view", ["sites", "pages", "gaps"])
def test_a_list_of_sources_shows_the_columns_of_its_view(con, view):
    rows = source_rows(con, view)
    assert rows and all(tuple(r) == draw.SOURCE_COLUMNS[view] for r in rows)
    assert all(type(r[k]) is int for r in rows for k in ("answers", "brands_named") if r.get(k) is not None)


def test_a_cited_page_is_named_by_its_address_and_links_to_what_we_read(con):
    for row in source_rows(con, "pages"):
        assert not row["address"].text.startswith("https://") and row["address"].href.startswith("/pages/")


def test_a_cited_site_links_to_exactly_the_answers_that_cite_it(con):
    rows = source_rows(con, "sites")
    assert rows and all(listed(con, r["site"].href) == r["answers"] for r in rows)


def test_engines_are_said_only_where_a_site_has_not_all(con):
    stored = [set(r["engines"].split(", ")) for r in call(con, "get_sources", view="sites", limit=100, **END)["rows"]]
    every = set().union(*stored)
    for row, engines in zip(source_rows(con, "sites"), stored):
        if all(x == every for x in stored):
            assert row["engines"] is None
        else:
            assert (row["engines"] == "all") == (engines == every)
            assert engines == every or len(row["engines"].split(", ")) == len(engines)


# Each kind of link: what a module may show, and whether what it counts and what was asked have a list.
LINKED = [
    ({"shows": "figure", "measures": ["visibility"]}, "kn"),
    ({"shows": "figure", "measures": [f"{FIELD}=good"]}, "k"),
    ({"shows": "figure", "measures": ["domain_citation_rate"]}, "k"),
    ({"shows": "figure", "measures": ["ai_answer_rate"]}, "k"),
    ({"shows": "figure", "measures": ["share_of_voice"]}, ""),
    ({"shows": "breakdown", "measures": ["visibility"], "by": ["brand"]}, "kn"),
    ({"shows": "breakdown", "measures": ["visibility"], "by": ["brand"], "brand": ["Orchard Hall"]}, "kn"),
    ({"shows": "breakdown", "measures": ["visibility"], "by": ["engine", "group"]}, "kn"),
    ({"shows": "breakdown", "measures": ["visibility"], "by": ["prompt"], "engines": ["chatgpt"]}, "kn"),
    ({"shows": "breakdown", "measures": ["visibility"], "by": ["site"]}, "kn"),
    ({"shows": "breakdown", "measures": ["visibility"], "by": [FIELD]}, "kn"),
    ({"shows": "breakdown", "measures": ["domain_citation_rate"], "by": ["engine"]}, "k"),
    ({"shows": "breakdown", "measures": ["site_citation_rate"], "by": ["site"]}, "k"),
    ({"shows": "breakdown", "measures": ["first_mention"], "by": ["brand"]}, ""),
    ({"shows": "distribution", "measures": [FIELD]}, "k"),
    ({"shows": "distribution", "measures": ["visits.flaws"], "by": ["engine"]}, "k"),
    ({"shows": "breakdown", "measures": [f"{FIELD}=good"], "by": ["group"]}, "k")]


@pytest.mark.parametrize("given, has", LINKED, ids=[f"{g['shows']}-{g['measures'][0]}-{g.get('by')}" for g, _ in LINKED])
def test_each_link_of_a_figure_opens_a_list_of_as_many_answers(con, given, has):
    """A link of what a row counts (k) and of all that were asked (n), where the list's filters say exactly that."""
    found = drawn_rows(con, **given)
    for row, behind in found:
        for name, link in behind.items():
            assert listed(con, link) == row[name], (row, name, link)
    assert {name for _, behind in found for name in behind} >= set(has)
    assert has or not any(behind for _, behind in found)


def test_all_that_were_asked_have_no_list_where_the_analysis_read_only_some(con):
    """The list would hold the answers it never read too."""
    con.execute("SAVEPOINT here")
    try:
        collection = con.execute("SELECT MIN(id) FROM collections WHERE ended_at IS NOT NULL").fetchone()[0]
        builders.answer(con, collection, 1, "gemini", "Orchard Hall is lovely.")
        [(row, behind)] = drawn_rows(con, shows="figure", measures=[f"{FIELD}=good"])
        assert "n" not in behind and listed(con, behind["k"]) == row["k"]
    finally:
        con.execute("ROLLBACK TO here")


@pytest.mark.parametrize("given", [
    {"shows": "distribution", "measures": [FIELD]}, {"shows": "distribution", "measures": ["visits.flaws"]},
    {"shows": "distribution", "measures": [FIELD], "by": ["engine"]}, {"shows": "distribution", "measures": [FIELD], "by": ["prompt"]},
    {"shows": "breakdown", "measures": [f"{FIELD}=good"], "by": ["engine"]},
    {"shows": "breakdown", "measures": [f"{FIELD}=good"], "by": ["group"]},
    {"shows": "breakdown", "measures": [f"{FIELD}=good"], "by": ["brand"]},
    {"shows": "breakdown", "measures": [f"{FIELD}=good"], "by": ["site"]},
    {"shows": "distribution", "measures": [FIELD], "fields": ["visits.flaws=price"]},
    {"shows": "distribution", "measures": [FIELD], "by": ["visits.flaws"]},
    {"shows": "distribution", "measures": [FIELD], "fields": [f"{FIELD}=good"], "engines": ["chatgpt", "gemini"]}])
def test_a_bar_of_an_analysis_opens_a_list_of_as_many_answers(con, given):
    bars = drawn_rows(con, **given)
    assert any(behind.get("k") for _, behind in bars)
    for row, behind in bars:
        assert ("k" in behind) == bool(row["k"] and "(none)" not in row.values()), row
        for name, link in behind.items():
            assert listed(con, link) == row[name], (row, name, link)


def test_a_bar_about_the_prompts_that_name_us_opens_those(con):
    con.execute("SAVEPOINT here")
    try:
        collection = con.execute("SELECT MIN(id) FROM collections WHERE ended_at IS NOT NULL").fetchone()[0]
        answer = builders.answer(con, collection, 7, "gemini", "Orchard Hall is lovely.")
        builders.output(con, "visits", [("", 0, "verdict", 0, "good")], answer_id=answer)
        [link] = [link for _, link in links(con, shows="distribution", measures=[FIELD], branded="branded") if link]
        asked = parse_qs(urlsplit(link).query)
        assert asked["branded"] == ["branded"] and call(con, "find_answers", branded="branded", fields=asked["fields"],
                                                        **END)["total"] == 1
    finally:
        con.execute("ROLLBACK TO here")


@pytest.mark.parametrize("given", [
    {"shows": "breakdown", "measures": ["share_of_voice"], "by": ["brand"]},                      # no answers are counted
    {"shows": "distribution", "measures": [FIELD], "about": "pages"}])
def test_a_bar_that_no_list_stands_for_has_no_link(con, given):
    assert not [behind for _, behind in drawn_rows(con, **given) if behind]


def test_a_value_beside_a_filter_on_its_own_field_has_no_link(con):
    """The values of one field are any of them in a filter: a list of the answers with both can't be asked for."""
    a = boards.answers(con, {"weeks": 4, "modules": [module("distribution", measures=["visits.flaws"], fields=["visits.flaws=price"])]}, END)[0]
    row = {"value": "queues", "k": 1, "n": 2}
    assert "k" not in draw._behind(con, a, row, {}) and "k" in draw._behind(con, a, {**row, "value": "price"}, {})


@pytest.mark.parametrize("stored, shown", [
    ("crowded_touristy", "crowded touristy"), ("good", "good"), (True, True), (None, None), (["too_dear", "calm"], ["too dear", "calm"]),
    ('too_dear — "a too_dear place"', 'too dear — "a too_dear place"'), ("google_ai_mode is won", "Google AI Mode is won"),
    ("See https://guide.example/best_gardens_here", "See https://guide.example/best_gardens_here")])
def test_a_code_is_shown_as_words(stored, shown):
    assert in_words(stored) == shown


def test_an_action_says_what_would_show_that_it_worked(con):
    con.execute("SAVEPOINT here")
    try:
        con.execute("DELETE FROM settings WHERE key = 'actions'")
        con.execute("INSERT INTO settings (key, value) VALUES ('actions', '{\"min_answers\": 1}')")
        [a] = boards.answers(con, {"weeks": 4, "modules": [module("actions")]}, END)
        told = call(con, "get_actions", **END)["rows"]
        page = app._templates.get_template("modules/actions.html").render(m={"answer": a, **draw.drawn(con, a)}, module=a.module,
                                                                          found=a.found)
    finally:
        con.execute("ROLLBACK TO here")
    assert told and all(r["check"] == actions.STEPS[r["rule"]][1] for r in told)
    assert page.count("What would show that it worked: ") == len(a.found["rows"].rows) > 0


def test_a_trend_of_one_line_is_named_after_its_module(con):
    [a] = boards.answers(con, {"weeks": 4, "modules": [module("trend", measures=[f"{FIELD}=good"])]}, END)
    assert draw.drawn(con, a)["table"]["head"] == ["A title"]


def test_a_trend_split_by_engine_tells_its_lines_apart(con):
    """All lines are ours: each has its own colour, in the engines' order, and the brand they share isn't in its name."""
    a = modules.answer(con, module("trend", measures=["visibility"], by=["engine"]), END)
    series = draw.drawn(con, a)["chart"]["series"]
    assert sorted((s["css"], s["name"]) for s in series) == [("s1", "ChatGPT"), ("s2", "Gemini")]
    a = modules.answer(con, module("trend", measures=["visibility"], top=2), END)
    by_brand = draw.drawn(con, a)["chart"]["series"]
    assert next(s["css"] for s in by_brand if s["name"] == "Our brands") == "s1"
    assert len({s["css"] for s in by_brand}) == len(by_brand) == 3


def test_an_engine_no_longer_collected_is_drawn_last_and_has_no_link(con, monkeypatch):
    monkeypatch.setattr(config, "ENGINES", [e for e in config.ENGINES if e != "chatgpt"])
    a = modules.answer(con, module("trend", measures=["visibility"], by=["engine"]), END)
    assert sorted((s["css"], s["name"]) for s in draw.drawn(con, a)["chart"]["series"]) == [("s1", "Gemini"), ("s2", "ChatGPT")]
    found = {row["engine"]: at for row, at in drawn_rows(con, shows="breakdown", measures=["visibility"], by=["engine"])}
    assert not found["chatgpt"] and found["gemini"]


def test_our_total_comes_before_a_brand_of_ours_with_the_same_value(con):
    """Sorted by value too; the line that sets it apart is drawn only where it stands first."""
    rows = call(con, "get_figures", measures=["visibility"], by=["brand"], sort="rate", **END)["rows"]
    names, rates = [r["brand"] for r in rows], [r["rate"] for r in rows]
    assert rates == sorted(rates, reverse=True) and names.index("Our brands") < names.index("Orchard Hall")
    assert rates[names.index("Our brands")] == rates[names.index("Orchard Hall")]
    a = modules.answer(con, module("breakdown", measures=["visibility"], by=["brand"], sort="rate"), END)
    assert [b["row"]["brand"] for b in draw.drawn(con, a)["bars"] if b["total"]] == names[:1] * (names[0] == "Our brands")


def test_splits_by_brand_go_by_value_our_total_first_and_before_rows_are_cut(con):
    """The order is the question's, so the tool's rows and the page's bars are the same, also when a limit cuts them."""
    rows = call(con, "get_figures", measures=["visibility"], by=["brand"], **END)["rows"]
    rest = [r["rate"] for r in rows[1:]]
    assert rows[0]["brand"] == "Our brands" and rest == sorted(rest, reverse=True) and len(rest) > 1
    cut = call(con, "get_figures", measures=["visibility"], by=["brand"], limit=2, **END)["rows"]
    assert [r["brand"] for r in cut] == [r["brand"] for r in rows[:2]]
    a = modules.answer(con, module("breakdown", measures=["visibility"], by=["brand"]), END)
    bars = draw.drawn(con, a)["bars"]
    assert [b["row"]["brand"] for b in bars] == [r["brand"] for r in rows]
    assert bars[0]["total"] and {b["row"]["brand"] for b in bars if b["marked"]} == {"Our brands", "Orchard Hall"}
    each = call(con, "get_figures", measures=["visibility"], by=["engine", "brand"], **END)["rows"]
    assert [r["engine"] for r in each] == sorted(r["engine"] for r in each)   # engines keep their order
    for engine in {r["engine"] for r in each}:
        within = [r for r in each if r["engine"] == engine]
        assert within[0]["brand"] == "Our brands" and [r["rate"] for r in within[1:]] == sorted(
            (r["rate"] for r in within[1:]), reverse=True)


def test_a_table_marks_the_brands_of_ours(con):
    a = modules.answer(con, module("breakdown", measures=["visibility"], by=["brand", "engine"]), END)
    table = draw.drawn(con, a)["table"]
    assert list(table["rows"])[0] == "Our brands" and table["ours"] == {"Our brands", "Orchard Hall"}
    assert table["total"] == {"Our brands"}
    a = modules.answer(con, module("breakdown", measures=["visibility"], by=["engine", "brand"]), END)
    table = draw.drawn(con, a)["table"]
    assert list(table["heads"])[0] == "Our brands" and "Orchard Hall" in table["ours"] and not table["total"]


def test_a_module_whose_analysis_read_none_of_the_answers_says_so(con):
    con.execute("SAVEPOINT here")
    builders.analysis(con, "unread", {"applies_to": ["answer"]}, {"type": "object", "properties": {
        "mood": {"type": "string", "enum": ["too_loud", "calm"]}}})
    try:
        for shown in (module("figure", measures=["unread.mood=calm"]), module("trend", measures=["unread.mood=calm"]),
                      module("distribution", measures=["unread.mood"]), module("breakdown", measures=["unread.mood=calm"], by=["engine"])):
            [a] = boards.answers(con, {"weeks": 4, "modules": [shown]}, END)
            assert "The analysis unread hasn't read any of the" in (draw.drawn(con, a)["nothing"] or ""), shown["shows"]
        [a] = boards.answers(con, {"weeks": 4, "modules": [module("figure", measures=[f"{FIELD}=good"], fields=[f"{FIELD}=bad"])]}, END)
        assert draw.drawn(con, a)["nothing"] is None
    finally:
        con.execute("ROLLBACK TO here")
