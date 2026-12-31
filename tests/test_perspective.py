"""Whose figures "us" are, reader by reader: our brands as one and under one brand, where answers cite a sister brand's
site; the base of the citation shares; a page under its main address. The rules: figures/metrics.py. Run with:
DATABASE_URL= .venv/bin/pytest"""
from dataclasses import replace

import builders
import pandas as pd
import pytest
import worlds
from conftest import DATABASES, database
from test_mcp import call, error

from figures import basis, metrics, seo
from figures import actions as qact
from figures import answers as qans
from figures import sources as qs
from operations import quality
from operations import status as ops
from storage import db, false_matches

HALL, RIVER, GATE = "Orchard Hall", "River Cabins", "The Gatehouse"   # ours; The Gatehouse has no official site
SISTER = "our_other_brands"
F = basis.Filters("oxylabs", "2026-11-08", 4)

# Prompts 1, 2 and 4 name no brand; 3 names River Cabins only. Answers of one run, with what they cite:
#   R1 1 chatgpt  Orchard Hall, River Cabins   hall, stay, gone, guide, walks-old
#   R2 1 gemini   River Cabins                 stay, blog.guide, walks-old, resale
#   R3 1 chatgpt  Rosewood Gardens             nothing
#   R4 2 gemini   Rosewood Gardens             nothing; listed.example only listed
#   R5 2 aio      no brand                     hall, guide's second address, resale; River Cabins ranks 2nd on Google
#   R6 3 chatgpt  River Cabins                 stay
#   R7 2 gemini   Orchard Hall, confirmed false match    nothing
#   R8, R9 4 chatgpt  Orchard Hall             stay
#   R10 2 aio     no brand                     hall, resale; River Cabins ranks 2nd on Google
# As one, 9 answers of non-branded prompts, 6 of them citing (15 sites); under Orchard Hall, R6 too: 10, 7 (16 sites).
PAGES = {   # name: (url, text, status)
    "hall": ("orchardhall.com/a", "# Garden\n\nOrchard Hall, open all year.", "ok"),
    "stay": ("rivercabins.example/stay", "# Cabins\n\nRiver Cabins, by the water.", "ok"),
    "gone": ("rivercabins.example/gone", None, "gone"),
    "guide": ("guide.example/x", "# Guide\n\nRiver Cabins, then Rosewood Gardens.", "ok"),
    "blog": ("blog.guide.example/y", None, None),
    "walks": ("walks.example/new", "# Walks\n\nRosewood Gardens and a wood.", "ok"),   # cited through an alias only
    "resale": ("cabin-resale.example/r", "# Offers\n\nRosewood Gardens nearby.", "ok"),   # a reseller of River Cabins
    "listed": ("listed.example/z", "# List\n\nRosewood Gardens.", "ok"),
}
ALIASES = {"guide2": ("guide.example/x2", "guide"), "walks-old": ("walks-old.example/old", "walks")}


def build(path):
    c = db.connect(path)
    db.seed(c)
    c.executemany("INSERT INTO domain_labels (domain, type, brand_id) VALUES (?, ?, (SELECT id FROM brands "
                  "WHERE name = ?))",
                  [("rivercabins.example", "official", RIVER), ("cabin-resale.example", "reseller", RIVER)])
    c.execute("UPDATE prompts SET text = 'Are the River Cabins quiet?' WHERE number = 3")
    run, page = builders.collection(c), {}
    for name, (url, text, status) in PAGES.items():
        links = ("https://www.orchardhall.com/", "https://shop.rivercabins.example/b", "https://rosewoodgardens.com/")
        page[name] = builders.page(c, url, text, links if name == "guide" else (), status=status)
    c.execute("UPDATE page_texts SET modified = '2020-01-01' WHERE page_id IN (?, ?)", (page["hall"], page["stay"]))   # old
    for name, (url, main) in ALIASES.items():
        page[name] = builders.page(c, url, status="alias", alias_of=page[main])

    def answer(name, number, engine, text, cited=(), listed=()):
        rid = builders.answer(c, run, number, engine, text, id=name)
        for role, names in (("cited", cited), ("listed", listed)):
            for p in names:
                builders.source(c, rid, page[p], role)

    answer(1, 1, "chatgpt", "The Orchard Hall, then River Cabins.", ("hall", "stay", "gone", "guide", "walks-old"))
    answer(2, 1, "gemini", "River Cabins is calm.", ("stay", "blog", "walks-old", "resale"))
    answer(3, 1, "chatgpt", "Rosewood Gardens.")
    answer(4, 2, "gemini", "Rosewood Gardens is large.", listed=("listed",))
    answer(5, 2, "google_ai_overview", "Gardens are many.", ("hall", "guide2", "resale"))
    answer(6, 3, "chatgpt", "River Cabins is quiet.", ("stay",))
    answer(7, 2, "gemini", "The Orchard Hall Nightclub.")
    answer(8, 4, "chatgpt", "The Orchard Hall is grand.", ("stay",))
    answer(9, 4, "chatgpt", "See the Orchard Hall.", ("stay",))
    answer(10, 2, "google_ai_overview", "Gardens abound.", ("hall", "resale"))
    for rid in (5, 10):
        builders.organic(c, rid, 2, "rivercabins.example/stay")
    false_matches.confirm(c, "test", "answer", 7, "Orchard Hall")
    for name in ("walks", "listed"):   # the main analysis flags Rosewood Gardens on both
        builders.output(c, "orchard_hall", [("false_matches", 0, "", 1, "Rosewood Gardens")],
                        text_id=builders.current(c, page[name]))
    c.commit()
    return c


@pytest.fixture(scope="module")
def path(tmp_path_factory):
    p = tmp_path_factory.mktemp("us") / "t.db"
    build(p).close()
    return p


@pytest.fixture(scope="module", params=DATABASES)
def con(request, path):
    c = db.connect(path)
    if request.param == "sqlite":
        yield c
        c.close()
        return
    with database("postgres", None) as pg:
        db.copy(c, pg)
        c.close()
        yield pg


@pytest.fixture(scope="module")
def stay(path):
    """The id of River Cabins' page in the SQLite file, which the MCP server and the pages read."""
    c = db.connect_readonly(path)
    yield pid(c, "stay")
    c.close()


def by(con, brand):
    """The filters under this brand; None: our brands as one."""
    return basis.with_perspective(con, F, brand)


def kn(df):
    return int(df.iloc[0]["k"]), int(df.iloc[0]["n"])


def pid(con, name):
    url = f"https://{({**PAGES, **ALIASES})[name][0]}"
    return con.execute("SELECT id FROM pages WHERE url = ?", (url,)).fetchone()[0]


# ---- The rules (figures/metrics.py) ------------------------------------------------------------------------

@pytest.mark.parametrize("owner, brand, want", [   # as one, under Orchard Hall, under River Cabins
    ("ours", HALL, ("ours", "ours", SISTER)), ("ours", RIVER, ("ours", SISTER, "ours")),
    ("ours", GATE, ("ours", SISTER, SISTER)), ("competitor", "Rosewood Gardens", ("competitor",) * 3),
    ("third_party", None, ("third_party",) * 3), ("third_party", RIVER, ("third_party",) * 3)])   # a reseller
def test_site_owner(con, owner, brand, want):
    for f, expected in zip((by(con, None), by(con, HALL), by(con, RIVER)), want):
        assert basis.site_owner(f, owner, brand) == expected
        assert basis.site_owner(f, pd.Series([owner], dtype=object), pd.Series([brand], dtype=object)).tolist() == [expected]


def test_our_sites(con):
    river, hall = {"rivercabins.example"}, {"orchardhall.com", "orchardhall.eu"}
    known = [*river, *hall, "cabin-resale.example", "rosewoodgardens.com", "guide.example"]
    assert basis.our_sites(con, by(con, None), known) == river | hall
    assert basis.our_sites(con, by(con, HALL), known) == hall and basis.our_sites(con, by(con, RIVER), known) == river
    assert basis.our_sites(con, by(con, GATE), known) == set() == basis.our_sites(con, F, [])


@pytest.mark.parametrize("brand, named", [(None, {6}), (HALL, set()), (RIVER, {6}), (GATE, set())])
def test_the_branded_column_is_the_branded_filter(con, brand, named):
    f = by(con, brand)
    every = basis.answers(con, replace(f, branded=None))
    assert set(every.loc[every["branded"] == 1, "answer_id"]) == named
    assert set(basis.answers(con, replace(f, branded=1))["answer_id"]) == named
    assert set(basis.answers(con, replace(f, branded=0))["answer_id"]) == set(range(1, 11)) - named
    assert set(basis.answers(con, replace(f, branded=1))["branded"]) <= {1} and set(basis.answers(con, f)["branded"]) == {0}


def test_the_base_of_a_citation_share(con):
    citing = {1, 2, 5, 8, 9, 10}
    assert set(basis.answers_citing(con, F)["answer_id"]) == citing
    assert set(basis.answers_citing(con, by(con, HALL))["answer_id"]) == citing | {6}


# ---- The readers, as one and under a brand ------------------------------------------------------------------------------

def test_citation_figures(con):
    assert kn(metrics.citation_share(con, by(con, None))) == (7, 15) and kn(metrics.domain_citation_rate(con, by(con, None))) == (6, 6)
    assert kn(metrics.citation_share(con, by(con, HALL))) == (3, 16) and kn(metrics.domain_citation_rate(con, by(con, HALL))) == (3, 7)
    assert kn(metrics.brand_supporting_citation_rate(con, by(con, None))) == (6, 6)
    assert kn(metrics.brand_supporting_citation_rate(con, by(con, HALL))) == (3, 7)


def test_the_mix_has_a_group_for_our_other_brands_only_under_one(con):
    def sites(brand):
        return qs.mix(con, by(con, brand)).groupby("group")["sites"].sum().to_dict()
    assert sites(None) == {"ours": 7, "reseller": 3, "other": 5}
    assert sites(HALL) == {"ours": 3, SISTER: 5, "reseller": 3, "other": 5}


def test_top_domains(con):
    def rows(brand):
        return qs.top_domains(con, by(con, brand)).set_index("domain")
    one, hall = rows(None), rows(HALL)
    assert (one.loc["rivercabins.example", "owner"], one.loc["rivercabins.example", "share"]) == ("ours", 4 / 6)
    assert (hall.loc["rivercabins.example", "owner"], hall.loc["rivercabins.example", "share"]) == (SISTER, 5 / 7)
    assert hall.loc["orchardhall.com", "owner"] == "ours"

@pytest.mark.parametrize("brand", [None, HALL, RIVER])
def test_a_site_has_one_share_wherever_it_is_shown(con, brand):
    f = by(con, brand)
    top = qs.top_domains(con, f)
    assert len(top) == 6
    for r in top.itertuples():
        assert metrics.site_citation_rate(con, f, sites=(r.domain,)).iloc[0]["rate"] == pytest.approx(r.share)


def citing(con, f, **filters):
    """The answers with these sites or pages among their sources."""
    return set(qans.listed(con, replace(f, **filters))["answer_id"])


def test_a_subdomain_is_a_site_of_its_own(con):
    assert citing(con, F, sites=("guide.example",)) == {1, 5}   # R2 cites blog.guide.example
    assert kn(metrics.site_citation_rate(con, F, sites=("guide.example",))) == (2, 6)
    assert citing(con, F, sites=("blog.guide.example",)) == {2}


def test_top_pages_and_the_gaps(con):
    def rows(brand):
        return qs.top_pages(con, by(con, brand)).set_index("url")
    stay = "https://rivercabins.example/stay"
    one, hall, river = rows(None).loc[stay], rows(HALL).loc[stay], rows(RIVER).loc[stay]
    assert (one["owner"], one["names_us"], one["us_first"], one["tracked_brands"]) == ("ours", True, True, 1)
    assert (hall["owner"], hall["names_us"], hall["us_first"], hall["tracked_brands"]) == (SISTER, False, False, 1)
    assert (river["owner"], river["names_us"]) == ("ours", True)
    third = {"https://guide.example/x", "https://walks.example/new", "https://cabin-resale.example/r"}
    assert set(qs.gaps(con, by(con, None))["url"]) == set(qs.gaps(con, by(con, HALL))["url"]) == third


def test_the_gaps_say_which_pages_name_us(con):
    def named(brand):
        gaps = qs.gaps(con, by(con, brand))
        return set(gaps.loc[gaps["names_us"], "url"])
    assert named(None) == named(RIVER) == {"https://guide.example/x"} and named(HALL) == set()


def test_the_answers_citing_our_sites_and_pages_naming_us(con):
    def ids(brand, scope):
        return set(basis.cited_in(con, by(con, brand), scope))
    assert ids(None, "ours") == {1, 2, 5, 8, 9, 10} and ids(HALL, "ours") == {1, 5, 10}
    assert ids(None, "supporting") == {1, 2, 5, 8, 9, 10} and ids(HALL, "supporting") == {1, 5, 10}
    f = by(con, HALL)
    assert kn(metrics.citation_rate(con, f, "ours")) == kn(metrics.domain_citation_rate(con, f)) == (3, 7)


def test_seo_follows_the_brand(con):
    def read(brand):
        s = seo.searches(con, by(con, brand))
        return {(bool(ranks), bool(cited)) for ranks, cited in zip(s["in_top"], s["cited"])}
    assert read(None) == {(True, True)}
    assert read(HALL) == {(False, True)}
    assert read(RIVER) == {(True, False)}


def test_actions_follow_the_brand(con):
    def fired(brand):
        df = qact.actions(con, by(con, brand))
        return {(r["rule"], f"#{r['number']}" if r["subject"] == "prompt" else r["domain"]) for _, r in df.iterrows()}
    hall, stay, resale = "orchardhall.com", "rivercabins.example", "cabin-resale.example"
    one = fired(None)
    assert one == {("strengthen_page", hall), ("strengthen_page", stay), ("fix_broken_page", stay),
                   ("reseller_cited", resale), ("get_onto_page", "walks.example")}
    # Under Orchard Hall, River Cabins' page is neither ours to strengthen or fix nor a page to get onto; its reseller
    # is a third party like any other; and prompt 4, which names us, cites none of our sites.
    assert fired(HALL) == {("strengthen_page", hall), ("get_onto_page", "walks.example"),
                           ("get_onto_page", resale), ("get_onto_page", "guide.example"),
                           ("own_the_source", "#4"), ("seo_gap", "#2")}
    assert fired(RIVER) == {("strengthen_page", stay), ("fix_broken_page", stay), ("reseller_cited", resale),
                            ("get_onto_page", "walks.example"), ("seo_gap", "#2")}


def test_a_page_in_detail(con):
    def read(brand):
        d = qs.page(con, by(con, brand), pid(con, "stay"))
        return d["facts"], {s["answer_id"]: s["branded"] for s in d["context"]["sources"]}
    (one, one_b), (hall, hall_b) = read(None), read(HALL)
    assert (one["names_us"], one["us_first"], one["tracked_brands"], one_b[6], one_b[1]) == (True, True, 1, 1, 0)
    assert (hall["names_us"], hall["us_first"], hall["tracked_brands"], hall_b[6]) == (False, False, 1, 0)

    def links(brand):
        context = qs.page(con, by(con, brand), pid(con, "guide"))["context"]
        return [x["url"] for x in context["links_to_us"]]
    assert links(None) == ["https://www.orchardhall.com/", "https://shop.rivercabins.example/b"]
    assert links(HALL) == ["https://www.orchardhall.com/"] and links(RIVER) == ["https://shop.rivercabins.example/b"]


def test_a_confirmed_false_match_leaves_the_page_detail(con):
    guide = pid(con, "guide")
    vid = con.execute("SELECT current_text_id FROM pages WHERE id = ?", (guide,)).fetchone()[0]
    false_matches.confirm(con, "test", "page", vid, "River Cabins")
    try:
        d = qs.page(con, F, guide)
        assert (d["facts"]["names_us"], d["facts"]["us_first"], d["facts"]["tracked_brands"]) == (False, False, 1)
        assert [b["name"] for b in d["context"]["brands"]] == ["Rosewood Gardens"]
    finally:   # the fixture is shared
        false_matches.confirm(con, "test", "page", vid, "River Cabins", confirmed_=False)


def test_an_answer_and_the_prompts(con):
    def read(brand):
        a = qans.answer(con, by(con, brand), 1)
        return dict(zip(a["sources"]["domain"], a["sources"]["owner"])), {b["name"]: b["us"] for b in a["brands"]}
    (one, one_us), (hall, hall_us) = read(None), read(HALL)
    assert (one["orchardhall.com"], one["rivercabins.example"]) == ("ours", "ours") and all(one_us.values())
    assert (hall["orchardhall.com"], hall["rivercabins.example"]) == ("ours", SISTER)
    assert hall_us == {HALL: True, RIVER: False}
    for brand, branded in ((None, 1), (HALL, 0), (RIVER, 1)):
        f = by(con, brand)
        assert qans.answer(con, f, 6)["answer"]["branded"] == branded
        listed = qans.prompts(con, f).set_index("number")["branded"]
        every = qans.listed(con, replace(f, branded=None)).set_index("answer_id")["branded"]
        assert listed[3] == branded == every[6]
        assert ops.project(con, f)["non_branded"] == (listed == 0).sum()


def test_the_project_names_us_first(con):
    p = ops.project(con, by(con, RIVER))
    assert p["ours"] == [RIVER] and p["our_other_brands"][0] == HALL and RIVER not in p["our_other_brands"]
    assert ops.project(con) == ops.project(con, F) and ops.project(con)["our_other_brands"] == []


def test_data_quality_reads_what_the_figures_read(con):
    flags = quality.false_match_flags(con, F)
    assert flags["item"].tolist() == ["https://walks.example/new"]   # through its alias; not the page only listed
    named = quality.answers_by_engine(con, F).set_index("engine")["no tracked brand"]
    assert named.to_dict() == {"chatgpt": 0, "gemini": 1, "google_ai_overview": 2}   # R7's only match is a false one


def test_a_page_cited_only_through_an_alias(con):
    f = by(con, None)
    walks = pid(con, "walks")
    top = qs.top_pages(con, f).set_index("page_id")
    assert (top.loc[walks, "url"], top.loc[walks, "domain"], top.loc[walks, "answers"]) == \
        ("https://walks.example/new", "walks.example", 2)
    assert top.loc[pid(con, "guide"), "answers"] == 2 and not {pid(con, "guide2"), pid(con, "walks-old")} & set(top.index)
    assert (len(top), top["text_id"].notna().sum()) == (7, 5)
    df = qact.actions(con, f)
    action = df[df["rule"] == "get_onto_page"].iloc[0]
    assert action["page_id"] == walks
    assert citing(con, f, pages=(walks,)) == set(action["answer_ids"]) == {1, 2}    # what the action's link opens
    assert citing(con, f, pages=(pid(con, "walks-old"),)) == {1, 2}
    assert kn(metrics.page_citation_rate(con, f, pages=(walks,))) == (2, 6)
    assert "walks-old.example" in set(qs.top_domains(con, f)["domain"])   # a domain stays as cited


def test_a_brand_without_an_official_site(con):
    f = by(con, GATE)
    owners = set(qs.top_domains(con, f)["owner"])
    assert "ours" not in owners and SISTER in owners and "ours" not in set(qs.mix(con, f)["group"])
    assert kn(metrics.domain_citation_rate(con, f)) == (0, 7) and basis.cited_in(con, f, "ours").empty
    s = seo.searches(con, f)
    assert not s["in_top"].astype(bool).any() and not s["cited"].astype(bool).any()
    assert not {"strengthen_page", "fix_broken_page", "reseller_cited"} & set(qact.actions(con, f)["rule"])
    assert qs.page(con, f, pid(con, "guide"))["context"]["links_to_us"] == []


def test_no_answer_cites_anything(con):
    f = basis.Filters("oxylabs", "2026-11-08", 4, groups=("Z",))
    assert metrics.domain_citation_rate(con, f).empty and qs.top_domains(con, f).empty
    assert metrics.citation_rate(con, f, "ours").empty and seo.searches(con, f).empty


# ---- The MCP server ---------------------------------------------------------------------------------------

def test_the_mcp_details_follow_the_perspective(path, stay, monkeypatch, tmp_path):
    from mcpserver import server
    monkeypatch.setattr(server, "CALL_LOG", tmp_path / "calls.jsonl")
    monkeypatch.setattr("config.DATABASE_URL", None)   # `path` is SQLite; the shared Postgres fixture may be open
    page, answer = {"page": stay}, {"answer": 1, "include": ["sources"]}

    def read(**kw):
        p, a = call(path, "get_page", **page, **kw), call(path, "get_answer", **answer, **kw)
        assert p["us"] == a["us"]
        owners = {s["url"].split("/")[2]: s["owner"] for s in a["sources"]["rows"]}
        return p["us"], bool(p.get("names_us")), owners["rivercabins.example"]
    one, hall = (basis.US, True, "ours"), (HALL, False, SISTER)
    assert read() == one and read(perspective=HALL) == hall
    before = call(path, "get_overview")
    assert before["tracked"]["ours"][0] == HALL and before["us"] == basis.US
    worlds.opens_on(monkeypatch, HALL)
    assert read() == hall and read(perspective=basis.US) == one
    after = call(path, "get_overview")
    assert (after["tracked"]["ours"], after["us"]) == ([HALL], HALL)
    assert after["tracked"]["non_branded"] > before["tracked"]["non_branded"]   # those naming only a sister brand
    for tool, args in (("get_page", page), ("get_answer", answer), ("get_sources", {})):
        assert "one of our brands" in error(path, tool, perspective="Rosewood Gardens", **args)
        worlds.opens_on(monkeypatch, "Nobody")
        assert "default perspective" in error(path, tool, **args)
        worlds.opens_on(monkeypatch, HALL)
