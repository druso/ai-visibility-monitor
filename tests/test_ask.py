"""Any figure by any field (figures/ask.py, fields.py, splits.py): every kind of field as a measure, a split and a
filter, the versions a share is out of, changes in words, and the metrics that came with them. Every count is made by hand."""
from dataclasses import replace

import builders
import metrics_db
import pytest
from conftest import needs_postgres, postgres

from figures import ask, basis, fields, metrics, stats
from llm import flatten
from storage import db

F = basis.Filters("oxylabs", "2026-11-08", 4)
STANCE = {"type": "object", "properties": {"stance": {"type": "string", "enum": ["warm", "cold"]},
                                           "quote": {"type": "string"}}}
OLD = {"type": "object", "properties": {"verdict": {"type": "string", "enum": ["good", "bad"]}}}
NEW = {"type": "object", "properties": {
    "verdict": {"type": "string", "enum": ["good", "bad", "mixed"]},
    "worth": {"type": "boolean"},
    "score": {"type": ["number", "null"]},
    "flaws": {"type": "array", "items": {"type": "object", "properties": {
        "flaw": {"type": "string", "enum": ["price", "queues"]}, "weight": {"type": "integer"},
        "quote": {"type": "string"}}}},
    "seasons": {"type": "array", "items": {"type": "string", "enum": ["spring", "autumn"]}},
    "topics": {"type": "array", "items": {"type": "string"}},
    "visit": {"type": "object", "properties": {"hours": {"type": "number"}, "dogs": {"type": "boolean"}, "roses": STANCE,
                                               "pond": STANCE}}}}
A1 = {"verdict": "mixed", "worth": True, "score": 8, "flaws": [{"flaw": "price", "weight": 3, "quote": "dear"}],
      "seasons": ["spring"], "topics": ["roses"],
      "visit": {"hours": 2, "dogs": True, "roses": {"stance": "warm", "quote": "a joy"}, "pond": {"stance": "cold", "quote": ""}}}
A2 = {"verdict": "good", "worth": False, "score": None, "flaws": [], "seasons": ["spring", "autumn"],
      "topics": ["roses", "tea"],
      "visit": {"hours": 4, "dogs": False, "roses": {"stance": "warm", "quote": ""}, "pond": {"stance": "warm", "quote": ""}}}
A3 = {"verdict": "good"}


def output(con, answer_id, reply, version, analysis="visits", **more):
    builders.output(con, analysis, flatten.flatten(reply), answer_id=answer_id, reply=reply, version=version, **more)


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    """metrics_db's answers, read by `visits` (about any brand): A3 by its first version, A1 and A2 by the second, A6 by
    none. The page A2 cites is read too."""
    c = fill(metrics_db.build(tmp_path_factory.mktemp("ask") / "t.db"))
    yield c
    c.close()


def fill(c):
    builders.analysis(c, "visits", schema=OLD, version="old")
    builders.analysis(c, "visits", schema=NEW, version="new")
    ids = {k: c.execute("SELECT id FROM answers WHERE answer_md LIKE ?", (t + "%",)).fetchone()[0]
           for k, t in (("A1", "Visit the"), ("A2", "Rosewood Gardens is"), ("A3", "The Hidden"))}
    output(c, ids["A1"], A1, "new")
    output(c, ids["A2"], A2, "new")
    output(c, ids["A3"], A3, "old")
    guide = c.execute("SELECT current_text_id FROM pages WHERE url LIKE '%guide.example%'").fetchone()[0]
    builders.output(c, "visits", flatten.flatten(A1), text_id=guide, reply=A1, version="new")
    c.commit()
    return c


def rows(con, measure, by=(), f=F, **kw):
    return ask.figures(con, f, [measure], by, **kw)["rows"]


def kn(df, *keys):
    """{the keys' values: (k, n)}."""
    return {tuple(r[k] for k in keys) if len(keys) > 1 else r[keys[0]]: (int(r["k"]), int(r["n"])) for _, r in df.iterrows()}


def where(con, *texts, f=F):
    return replace(f, fields=fields.conditions(con, texts))


# ---- Names and kinds -------------------------------------------------------------------------------------------------

def test_every_field_of_a_schema_has_a_kind():
    assert {n: f.kind for n, f in fields.read(NEW).items()} == {
        "verdict": "one", "worth": "yes_no", "score": "number", "flaws": "several", "flaws.weight": "number",
        "flaws.quote": "text", "seasons": "several", "topics": "text", "visit": "stances", "visit.hours": "number",
        "visit.dogs": "yes_no", "visit.roses": "one", "visit.roses.quote": "text", "visit.pond": "one",
        "visit.pond.quote": "text"}


def test_two_fixed_fields_in_a_list_are_each_named():
    two = {"properties": {"flaws": {"type": "array", "items": {"type": "object", "properties": {
        "flaw": {"enum": ["price"]}, "whose": {"enum": ["ours", "theirs"]}}}}}}
    assert list(fields.read(two)) == ["flaws.flaw", "flaws.whose"]


def test_a_stance_has_its_own_values():
    uneven = {"properties": {"visit": {"type": "object", "properties": {
        "roses": {"type": "object", "properties": {"stance": {"enum": ["warm"]}}},
        "pond": {"type": "object", "properties": {"mood": {"enum": ["calm", None]}}}}}}}
    read = fields.read(uneven)
    assert read["visit.roses"].values == ("warm",) and read["visit.pond"].values == ("calm", fields.NOT_GIVEN)


@pytest.mark.parametrize("name, field, op, value", [
    ("visits.verdict", "verdict", None, None), ("visits.verdict=good", "verdict", "=", "good"),
    ("visits.flaws.flaw=price", "flaws", "=", "price"), ("visits.score>=7.5", "score", ">=", "7.5"),
    ("visits.visit.roses.stance=warm", "visit.roses", "=", "warm"), ("visits.topics=a=b", "topics", "=", "a=b")])
def test_a_name_is_looked_up_in_the_schema(con, name, field, op, value):
    asked = fields.ask(con, name)
    assert (asked.field.name, asked.op, asked.value) == (field, op, value)


@pytest.mark.parametrize("name, said", [
    ("nope.verdict", "unknown analysis"), ("visits.nope", "its fields: ['verdict'"), ("visits.verdict=fine", "'good', 'bad'"),
    ("visits.verdict>1", "is for numbers"), ("visits.score=high", "is a number"), ("visits.visit=warm", "visits.visit.roses=warm")])
def test_a_wrong_name_is_told_what_is_accepted(con, name, said):
    with pytest.raises(fields.CannotAnswer) as e:
        fields.ask(con, name)
    assert said in str(e.value)


# ---- Measures ----------------------------------------------------------------------------------------------------------

def test_a_share_is_out_of_the_versions_that_could_have_the_value(con):
    assert kn(rows(con, "visits.verdict"), "value") == {"good": (2, 3), "bad": (0, 3), "mixed": (1, 2)}   # not A3
    assert kn(rows(con, "visits.worth"), "value") == {"true": (1, 2)}
    assert kn(metrics.field_rate(con, F, "visits", "", "verdict", "mixed").assign(v=0), "v") == {0: (1, 2)}


def test_each_kind_counts_its_way(con):
    assert kn(rows(con, "visits.flaws"), "value") == {"price": (1, 2), "queues": (0, 2)}   # an empty list is read too
    assert kn(rows(con, "visits.seasons"), "value") == {"spring": (2, 2), "autumn": (1, 2)}
    assert kn(rows(con, "visits.topics"), "value") == {"roses": (2, 2), "tea": (1, 2)}
    assert kn(rows(con, "visits.visit"), "item", "value") == {
        ("roses", "warm"): (2, 2), ("roses", "cold"): (0, 2), ("pond", "warm"): (1, 2), ("pond", "cold"): (1, 2)}
    assert kn(rows(con, "visits.score>=5"), "value") == {"5": (1, 2)}         # A2's isn't given: read, and not past it
    assert kn(rows(con, "visits.flaws.weight>2"), "value") == {"2": (1, 2)}   # any entry; an empty list has none


def test_a_number_alone_is_an_average(con):
    r = rows(con, "visits.visit.hours").iloc[0]
    assert (r["mean"], r["n"]) == (3, 2) and r["lo"] == pytest.approx(3 - stats.Z95) and "k" not in r
    assert rows(con, "visits.score").iloc[0]["n"] == 1                         # what isn't given is in no average
    with pytest.raises(fields.CannotAnswer, match="number per entry"):
        rows(con, "visits.flaws.weight")


# ---- Splits and filters ------------------------------------------------------------------------------------------------

def test_any_field_splits_any_figure(con):
    assert kn(rows(con, "visits.verdict=good", ["engine"]), "engine") == {"chatgpt": (1, 2), "gemini": (1, 1)}
    assert kn(rows(con, "visits.verdict=good", ["visits.flaws"]), "visits.flaws") == {"price": (0, 1), "(none)": (1, 1)}
    assert kn(rows(con, "visits.verdict=good", ["visits.worth", "engine"]), "visits.worth", "engine") == {
        ("true", "chatgpt"): (0, 1), ("false", "gemini"): (1, 1)}
    named = rows(con, "visibility", ["visits.verdict"], replace(F, brands=("Rosewood Gardens",)))
    assert kn(named, "visits.verdict") == {"good": (1, 2), "mixed": (1, 1)}
    assert kn(rows(con, "visits.verdict=good", ["brand"]), "brand") == {
        "Our brands": (1, 2), "Orchard Hall": (1, 2), "Rosewood Gardens": (1, 2), "Hidden Garden": (1, 1)}
    assert kn(rows(con, "visits.verdict=good", ["site"]), "site") == {
        "orchardhall.com": (0, 1), "rosewoodgardens.com": (0, 1), "guide.example": (1, 1)}


def test_groups_that_overlap_are_named(con):
    assert ask.figures(con, F, ["visits.worth"], ["brand", "visits.seasons"])["overlapping"] == ["brand", "visits.seasons"]
    assert ask.figures(con, F, ["visibility"], ["brand", "engine"])["overlapping"] == []


def test_filters_all_hold_and_one_fields_values_are_any(con):
    count = lambda f: len(basis.answers(con, f))   # noqa: E731
    assert count(F) == 4
    assert count(where(con, "visits.verdict=good")) == 2
    assert count(where(con, "visits.verdict=good", "visits.verdict=mixed")) == 3
    assert count(where(con, "visits.verdict=good", "visits.worth=false")) == 1
    assert count(where(con, "visits.score>=8")) == 1 and count(where(con, "visits.score>8")) == 0
    assert count(replace(F, sites=("guide.example", "orchardhall.com"))) == 2
    assert count(replace(where(con, "visits.verdict=good"), sites=("orchardhall.com",))) == 0
    assert count(replace(F, brands=(basis.US,))) == 2 and count(replace(F, brands=("Hidden Garden",))) == 1
    page = con.execute("SELECT id FROM pages WHERE url LIKE '%guide%'").fetchone()[0]
    assert count(replace(F, pages=(page,))) == 1
    first = con.execute("SELECT id FROM prompts WHERE number = 1").fetchone()[0]
    assert count(replace(F, prompts=(first,))) == 4 and count(replace(F, prompts=(first + 1,))) == 0
    assert kn(rows(con, "visits.flaws=price", f=where(con, "visits.verdict=mixed")), "value") == {"price": (1, 1)}


def test_a_filter_without_a_value_is_refused(con):
    with pytest.raises(fields.CannotAnswer, match="needs a value"):
        fields.conditions(con, ["visits.verdict"])


def test_the_brand_filter_says_whose_figure_or_which_answers(con):
    rose = replace(F, brands=("Rosewood Gardens",))
    assert kn(rows(con, "visibility", f=rose), "brand") == {"Rosewood Gardens": (2, 4)}
    assert kn(rows(con, "visits.verdict=good", f=rose), "value") == {"good": (1, 2)}
    assert kn(rows(con, "visibility"), "brand") == {basis.US: (2, 4)}


@pytest.mark.parametrize("measures, by, f, said", [
    ([], (), F, "at least one"), (["nope"], (), F, "unknown measure"), (["headline_rate"], (), F, "field itself"),
    (["visibility"], ["colour"], F, "unknown split"), (["visibility"], ["engine", "brand", "week"], F, "at most two"),
    (["visibility"], ["visits.score"], F, "past a threshold"), (["visibility"], ["visits.topics"], F, "not fixed"),
    (["visibility"], ["visits.visit"], F, "one of its items"), (["visibility"], ["visits.verdict=good"], F, "filter on it"),
    (["visits.verdict"], ["visits.verdict"], F, "split by itself"), (["visibility"], (), replace(F, branded=None), "never pooled"),
    (["ai_answer_rate"], ["brand"], F, "without an answer"), (["organic_top_rate"], (), replace(F, brands=("Orchard Hall",)), "without an answer"),
    (["site_citation_rate"], (), F, "needs sites"), (["page_citation_rate"], (), F, "needs pages"),
    (["orchard_hall.prominence"], (), replace(F, perspective="River Cabins"), "from the perspective")])
def test_what_cannot_be_answered_says_what_to_ask(con, measures, by, f, said):
    with pytest.raises(fields.CannotAnswer) as e:
        ask.figures(con, f, measures, by)
    assert said in str(e.value)


def test_what_is_so_by_construction_is_marked(con):
    ours = rows(con, "visibility", ["orchard_hall.prominence"])
    assert ours["rate"].tolist() == [1, 1] and ours["by_construction"].all()       # it reads only answers naming us
    assert set(ours["change"]) == {ask.NOTHING_EARLIER}
    assert not rows(con, "visibility", ["visits.verdict"])["by_construction"].any()   # this one reads any
    kept = rows(con, "visits.verdict", f=where(con, "visits.verdict=good"))
    assert kept["by_construction"].all()
    assert kn(rows(con, "visits.flaws", f=where(con, "visits.flaws=price")).query("by_construction"), "value") == {"price": (1, 1)}
    cited = rows(con, "domain_citation_rate", ["site"]).set_index("site")["by_construction"]
    assert cited["orchardhall.com"] and not cited["guide.example"]


QUESTIONS = [(["visits.verdict", "visits.visit", "visits.topics", "visibility", "share_of_voice"], ["engine"]),
             (["visits.score", "visits.score>=5", "visits.flaws.weight>2"], []), (["visits.worth"], ["brand", "visits.flaws"]),
             (["visits.verdict", "visits.visit.hours"], ["week"]), (["visits.seasons", "domain_citation_rate"], ["site"]),
             (["site_citation_rate"], ["site", "prompt"]), (["ai_answer_rate", "organic_top_rate"], ["group"])]
KEPT = [["visits.score>=8"], ["visits.verdict=good", "visits.verdict=mixed"], ["visits.worth=true", "visits.seasons=spring"]]


def battery(con):
    page = con.execute("SELECT id FROM pages WHERE url LIKE '%guide%'").fetchone()[0]
    prompt = con.execute("SELECT id FROM prompts WHERE number = 1").fetchone()[0]
    narrow = replace(F, brands=(basis.US,), sites=("guide.example",), pages=(page,), prompts=(prompt,))
    asked = [(F, m, by, "answers") for m, by in QUESTIONS]
    asked += [(where(con, *texts, f=f), ["visits.verdict", "visits.topics"], ["engine"], about)
              for texts in KEPT for f in (F, narrow) for about in ("answers", "pages")]
    out = []
    for f, m, by, about in asked:
        got = ask.figures(con, f, m, by, about)
        out.append({**got, "rows": sorted(map(str, got["rows"].round(9).astype(object).where(got["rows"].notna(), None)
                                             .values.tolist())), "significant": len(got["significant"])})
    return out


@needs_postgres
def test_postgres_gives_the_same_figures(con):
    here = battery(con)
    with postgres():
        there = fill(metrics_db.build(None))
        try:
            assert battery(there) == here
        finally:
            there.close()


# ---- Pages -------------------------------------------------------------------------------------------------------------

def test_cited_pages_are_counted_apart(con):
    out = ask.figures(con, F, ["visits.verdict"], ["site"], about="pages")
    assert kn(out["rows"], "site", "value")[("guide.example", "mixed")] == (1, 1)
    assert "change" not in out["rows"] and out["left_out"] == [{"analysis": "visits", "items": 1, "analysed": 1}]
    assert ask.figures(con, where(con, "visits.verdict=good"), ["visits.worth"], about="pages")["rows"].empty   # the page's
    for measures, by in ((["visibility"], ()), (["visits.worth"], ["prompt"])):
        with pytest.raises(fields.CannotAnswer):
            ask.figures(con, F, measures, by, about="pages")


# ---- Two windows ---------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def two(tmp_path_factory):
    """40 answers in each of two windows. `visits` read the earlier ones with its first version, and called 10 good; the
    later ones with its second: 30 good, 5 mixed. Hours: 1 and 2 by turns, all in the later window."""
    c = db.connect(tmp_path_factory.mktemp("two") / "t.db")
    db.seed(c)
    builders.analysis(c, "visits", schema=OLD, version="old")
    builders.analysis(c, "visits", schema=NEW, version="new")
    for day, version, good in (("2026-10-05", "old", 10), ("2026-11-02", "new", 30)):
        run = builders.collection(c, day)
        for i in range(40):
            verdict = "good" if i < good else "mixed" if version == "new" and i < 35 else "bad"
            reply = {"verdict": verdict} | ({"visit": {"hours": 1 + i % 2}} if version == "new" else {})
            output(c, builders.answer(c, run, 1, "chatgpt" if i % 4 else "gemini", "The Orchard Hall."), reply, version)
    c.commit()
    yield c
    c.close()


def test_every_change_is_written_out(two):
    out = ask.figures(two, F, ["visits.verdict", "share_of_voice"])
    said = out["rows"].set_index(out["rows"]["value"].fillna("voice"))["change"].to_dict()
    assert said == {"good": "up", "bad": "down", "mixed": "no earlier figure", "voice": "not tested"}
    assert out["tests"] == 2 and out["significant"]["value"].tolist() == ["good", "bad"]
    assert rows(two, "visibility")["change"].tolist() == ["not significant"]       # 100% in both
    split = rows(two, "visits.verdict=good", ["engine"]).set_index("engine")
    assert split.loc["gemini", ["n", "small", "change"]].tolist() == [10, True, "not tested"]
    assert split.loc["chatgpt", "change"] == "up"


def test_a_text_not_met_before_was_at_nought(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    builders.analysis(c, "visits", schema=NEW, version="new")
    for day, topic in (("2026-10-05", "tea"), ("2026-11-02", "roses")):
        run = builders.collection(c, day)
        for _ in range(30):
            output(c, builders.answer(c, run, 1, "chatgpt", "The Orchard Hall."), {"topics": [topic]}, "new")
    r = rows(c, "visits.topics").iloc[0]
    assert r[["value", "k", "n", "prev_k", "prev_n", "change"]].tolist() == ["roses", 30, 30, 0, 30, "up"]
    c.close()


def test_a_comparison_across_versions_says_so(two):
    out = ask.figures(two, F, ["visits.verdict=good"])
    assert out["versions"] == [{"analysis": "visits", "now": {"new": 40}, "before": {"old": 40}, "differ": True}]
    assert any("40 by new; before 40 by old" in n for n in out["notes"])
    assert not ask.figures(two, F, ["visibility"])["versions"]


def test_a_fields_trend_starts_with_the_version_that_has_it(two):
    out = ask.figures(two, F, ["visits.verdict"], ["week"])
    good, mixed = (out["rows"].query("value == @v") for v in ("good", "mixed"))
    assert good["week"].min() == "2026-10-05" and mixed["week"].tolist() == ["2026-11-02"]
    assert kn(good, "week")["2026-10-26"] == (10, 40) and kn(good, "week")["2026-11-02"] == (30, 40)   # 4 weeks each
    assert "change" not in good and out["starts"] == {"visits.verdict": "2026-10-05"}
    hours = ask.figures(two, F, ["visits.visit.hours"], ["week", "engine"])["rows"].set_index("engine")
    assert hours.loc["gemini", ["week", "mean", "n"]].tolist() == ["2026-11-02", 1, 10]


def test_two_averages_are_compared():
    of = lambda values: (len(values), sum(values), sum(v * v for v in values))   # noqa: E731
    low, high = [1, 2] * 20, [2, 3] * 20
    assert stats.mean_change(of(high), of(low)) == "up" and stats.mean_change(of(low), of(high)) == "down"
    assert stats.mean_change(of(low), of(low)) is None and stats.mean_change(of(high[:20]), of(low)) is None


def test_too_few_answers_are_said_first(con, two):
    said = ask.figures(con, F, ["visits.verdict"], ["engine", "group"])["notes"][0]
    assert said.startswith("None of the") and "take one split" in said
    assert not any("rest" in n for n in ask.figures(two, F, ["visibility"])["notes"])


# ---- The metrics that came with it ---------------------------------------------------------------------------------------

def test_sites_and_pages_have_a_citation_rate(con):
    assert kn(metrics.site_citation_rate(con, F), "site") == {
        "orchardhall.com": (1, 2), "rosewoodgardens.com": (1, 2), "guide.example": (1, 2)}
    assert kn(rows(con, "site_citation_rate", ["engine"], replace(F, sites=("guide.example",))), "site", "engine") == {
        ("guide.example", "chatgpt"): (0, 1), ("guide.example", "gemini"): (1, 1)}
    page = con.execute("SELECT id FROM pages WHERE url LIKE '%guide%'").fetchone()[0]
    assert kn(rows(con, "page_citation_rate", f=replace(F, pages=(page,))), "page_id") == {page: (1, 2)}


def test_visibility_can_count_a_search_without_an_answer_as_a_miss(con):
    assert kn(rows(con, "visibility_all_searches"), "brand") == {basis.US: (2, 5)}   # A4: no AI Overview


@pytest.fixture
def searches(tmp_path):
    """Four AI Overviews (our site ranks 2nd and cited; 2nd; 12th and cited; absent), one search without (we rank 1st), and
    one of a prompt naming us."""
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    run, ours, other = builders.collection(c), builders.page(c, "orchardhall.com"), builders.page(c, "guide.example/x")
    for rank, cited in ((2, True), (2, False), (12, True), (None, False)):
        a = builders.answer(c, run, 1, "google_ai_overview", "Gardens.")
        builders.source(c, a, ours if cited else other)
        if rank:
            builders.organic(c, a, rank, "orchardhall.com")
    builders.organic(c, builders.answer(c, run, 1, "google_ai_overview", has_answer=0), 1, "orchardhall.com")
    builders.organic(c, builders.answer(c, run, 7, "google_ai_overview", "Yes."), 1, "orchardhall.com")
    c.commit()
    yield c
    c.close()


def test_ranking_and_citation_are_read_side_by_side(searches):
    got = {k: kn(rows(searches, k).assign(v=0), "v")[0] for k in ("organic_top_rate", "cited_when_ranking", "cited_when_not_ranking")}
    assert got == {"organic_top_rate": (3, 5), "cited_when_ranking": (1, 2), "cited_when_not_ranking": (1, 2)}
    assert rows(searches, "organic_top_rate", f=replace(F, engines=("chatgpt",))).empty


# ---- What can be asked ---------------------------------------------------------------------------------------------------

def test_the_data_model_lists_what_figures_takes(con):
    model = ask.data_model(con)
    described = {x["name"]: x for a in model["analyses"] for x in a["fields"]}
    assert described["visits.flaws"]["split"] and described["visits.score"]["filter"] == list(fields.OPERATORS)
    assert described["orchard_hall.prominence"]["explanation"]["text"]
    for name, x in described.items():
        if x["counted_as"] != "average; with a threshold, share past it":
            ask.figures(con, F, [name])
        if x["split"]:
            ask.figures(con, F, ["share_of_voice"], [name])
    for m in model["metrics"]:
        f = replace(F, sites=("guide.example",)) if m["per"] == "site" else replace(F, pages=(1,)) if m["per"] == "page_id" else F
        for by in m["splits"]:
            ask.figures(con, f, [m["key"]], [by])
