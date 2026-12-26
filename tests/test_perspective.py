"""Whose figures "us" are, reader by reader: our brands as one and under one brand, where answers cite a sister brand's
site; the base of the citation shares; a page under its main address. The rules: dashboard/queries/metrics.py. Run with:
DATABASE_URL= .venv/bin/pytest"""
import json
import re
from pathlib import Path

import pandas as pd
import pytest
import streamlit as st
from conftest import DATABASES, database
from test_mcp import call, error

import analysis
from dashboard.queries import actions as qact
from dashboard.queries import answers as qans
from dashboard.queries import evidence as ev
from dashboard.queries import metrics as m
from dashboard.queries import ops, quality, seo
from dashboard.queries import sources as qs
from storage import config_tables, db
from tasks import analyse

ROOT = Path(__file__).parent.parent
HALL, RIVER, GATE = "Orchard Hall", "River Cabins", "The Gatehouse"   # ours; The Gatehouse has no official site
SISTER = "our_other_brands"
F = m.Filters("oxylabs", "2026-11-08", 4)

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
    analyse.sync_definitions(c)
    c.executemany("INSERT INTO domain_labels (domain, type, brand) VALUES (?, ?, ?)",
                  [("rivercabins.example", "official", RIVER), ("cabin-resale.example", "reseller", RIVER)])
    c.execute("UPDATE prompts SET text = 'Are the River Cabins quiet?' WHERE number = 3")
    prompt = dict(c.execute("SELECT number, id FROM prompts").fetchall())
    run = c.execute("INSERT INTO runs (run_date, provider, started_at) VALUES ('2026-11-02', 'oxylabs', '2026-11-02') "
                    "RETURNING id").fetchone()[0]
    page = {}
    for name, (url, text, status) in PAGES.items():
        page[name] = c.execute("INSERT INTO pages (url_key, url, domain, first_seen, status) VALUES (?, ?, ?, "
                               "'2026-11-02', ?) RETURNING id",
                               (url, f"https://{url}", url.split("/")[0], status)).fetchone()[0]
        if text:
            links = json.dumps([{"url": u} for u in ("https://www.orchardhall.com/", "https://shop.rivercabins.example/b",
                                                     "https://rosewoodgardens.com/")] if name == "guide" else [])
            vid = c.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route, "
                            "links) VALUES (?, '2026-11-03', ?, 9, ?, 'direct', ?) RETURNING id",
                            (page[name], url, text, links)).fetchone()[0]
            c.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (vid, page[name]))
    for name, (url, main) in ALIASES.items():
        page[name] = c.execute("INSERT INTO pages (url_key, url, domain, first_seen, status, alias_of) VALUES (?, ?, ?, "
                               "'2026-11-02', 'alias', ?) RETURNING id",
                               (url, f"https://{url}", url.split("/")[0], page[main])).fetchone()[0]

    def answer(name, number, engine, text, cited=(), listed=()):
        rid = c.execute("INSERT INTO responses (id, run_id, prompt_id, engine, location, sample_no, status, answer_md, "
                        "extracted_hash) VALUES (?, ?, ?, ?, 'US', ?, 'done', ?, 'h') RETURNING id",
                        (name, run, prompt[number], engine, name, text)).fetchone()[0]
        for role, names in (("cited", cited), ("listed", listed)):
            for rank, p in enumerate(names, 1):
                sid = c.execute("INSERT INTO sources (response_id, role, page_id, rank) VALUES (?, ?, ?, ?) RETURNING id",
                                (rid, role, page[p], rank)).fetchone()[0]
                url = {**PAGES, **ALIASES}[p][0]
                c.execute("INSERT INTO source_urls (source_id, position, url) VALUES (?, 1, ?)", (sid, f"https://{url}"))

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
        c.execute("INSERT INTO organic_results (response_id, rank, url, url_key, domain) VALUES (?, 2, "
                  "'https://rivercabins.example/stay', 'rivercabins.example/stay', 'rivercabins.example')", (rid,))
    c.execute("INSERT INTO confirmed_false_matches (item_type, item_id, brand, editor, at) "
              "VALUES ('answer', 7, 'Orchard Hall', 'test', '2026-11-14')")
    job = c.execute("INSERT INTO jobs (task, item_key, version) VALUES ('analyse_page', 'k', 'v') RETURNING id"
                    ).fetchone()[0]
    for name in ("walks", "listed"):   # the main analysis flags Rosewood Gardens on both
        rid = c.execute("INSERT INTO analysis_results (analysis, version, item_type, version_id, job_id, model, status, "
                        "output) SELECT 'orchard_hall', 'v', 'page', current_version_id, ?, 'm', 'ok', '{}' FROM pages "
                        "WHERE id = ? RETURNING id", (job, page[name])).fetchone()[0]
        c.execute("INSERT INTO analysis_fields (result_id, record, position, field, n, value) "
                  "VALUES (?, 'false_matches', 0, '', 1, 'Rosewood Gardens')", (rid,))
    c.commit()
    analysis.apply_config(c)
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
    return m.with_perspective(con, F, brand)


def kn(df):
    return int(df.iloc[0]["k"]), int(df.iloc[0]["n"])


def pid(con, name):
    return con.execute("SELECT id FROM pages WHERE url_key = ?", ({**PAGES, **ALIASES}[name][0],)).fetchone()[0]


# ---- The rules (dashboard/queries/metrics.py) ------------------------------------------------------------------------

@pytest.mark.parametrize("owner, brand, want", [   # as one, under Orchard Hall, under River Cabins
    ("ours", HALL, ("ours", "ours", SISTER)), ("ours", RIVER, ("ours", SISTER, "ours")),
    ("ours", GATE, ("ours", SISTER, SISTER)), ("competitor", "Rosewood Gardens", ("competitor",) * 3),
    ("third_party", None, ("third_party",) * 3), ("third_party", RIVER, ("third_party",) * 3)])   # a reseller
def test_site_owner(con, owner, brand, want):
    for f, expected in zip((by(con, None), by(con, HALL), by(con, RIVER)), want):
        assert m.site_owner(f, owner, brand) == expected
        assert m.site_owner(f, pd.Series([owner], dtype=object), pd.Series([brand], dtype=object)).tolist() == [expected]


def test_our_sites(con):
    river, hall = {"rivercabins.example"}, {"orchardhall.com", "orchardhall.eu"}
    known = [*river, *hall, "cabin-resale.example", "rosewoodgardens.com", "guide.example"]
    assert m.our_sites(con, by(con, None), known) == river | hall
    assert m.our_sites(con, by(con, HALL), known) == hall and m.our_sites(con, by(con, RIVER), known) == river
    assert m.our_sites(con, by(con, GATE), known) == set() == m.our_sites(con, F, [])


@pytest.mark.parametrize("brand, named", [(None, {6}), (HALL, set()), (RIVER, {6}), (GATE, set())])
def test_the_branded_column_is_the_branded_filter(con, brand, named):
    f = by(con, brand)
    every = m.answers(con, f, branded=None)
    assert set(every.loc[every["branded"] == 1, "response_id"]) == named
    assert set(m.answers(con, f, branded=1)["response_id"]) == named
    assert set(m.answers(con, f, branded=0)["response_id"]) == set(range(1, 11)) - named
    assert set(m.answers(con, f, branded=1)["branded"]) <= {1} and set(m.answers(con, f)["branded"]) == {0}


def test_the_base_of_a_citation_share(con):
    citing = {1, 2, 5, 8, 9, 10}
    assert set(m.answers_citing(con, F)["response_id"]) == citing
    assert set(m.answers_citing(con, F, ("listed",))["response_id"]) == {4}
    assert set(m.answers_citing(con, F, ("cited", "listed"))["response_id"]) == citing | {4}
    assert set(m.answers_citing(con, by(con, HALL))["response_id"]) == citing | {6}


# ---- The readers, as one and under a brand ------------------------------------------------------------------------------

def test_citation_figures(con):
    assert kn(m.citation_share(con, by(con, None))) == (7, 15) and kn(m.domain_citation_rate(con, by(con, None))) == (6, 6)
    assert kn(m.citation_share(con, by(con, HALL))) == (3, 16) and kn(m.domain_citation_rate(con, by(con, HALL))) == (3, 7)
    assert kn(m.brand_supporting_citation_rate(con, by(con, None))) == (6, 6)
    assert kn(m.brand_supporting_citation_rate(con, by(con, HALL))) == (3, 7)


def test_the_mix_has_a_group_for_our_other_brands_only_under_one(con):
    def sites(brand):
        return qs.mix(con, by(con, brand)).groupby("group")["sites"].sum().to_dict()
    assert sites(None) == {"ours": 7, "reseller": 3, "other": 5}
    assert sites(HALL) == {"ours": 3, SISTER: 5, "reseller": 3, "other": 5}


def test_top_domains(con):
    def rows(brand, **kw):
        return qs.top_domains(con, by(con, brand), **kw).set_index("domain")
    one, hall = rows(None), rows(HALL)
    assert (one.loc["rivercabins.example", "owner"], one.loc["rivercabins.example", "share"]) == ("ours", 4 / 6)
    assert (hall.loc["rivercabins.example", "owner"], hall.loc["rivercabins.example", "share"]) == (SISTER, 5 / 7)
    assert hall.loc["orchardhall.com", "owner"] == "ours"
    assert rows(None, roles=("listed",))["share"].to_dict() == {"listed.example": 1}
    both = rows(None, roles=("cited", "listed"))["share"]
    assert (both["listed.example"], both["orchardhall.com"]) == (1 / 7, 3 / 7)


@pytest.mark.parametrize("brand", [None, HALL, RIVER])
def test_a_site_has_one_share_wherever_it_is_shown(con, brand):
    f = by(con, brand)
    top = qs.top_domains(con, f)
    assert len(top) == 6
    for r in top.itertuples():
        assert ev.citation_weekly(con, f, "domain", r.domain, by=()).iloc[0]["rate"] == pytest.approx(r.share)


def test_a_subdomain_is_a_site_of_its_own(con):
    assert set(ev.citations(con, F, "domain", "guide.example")["response_id"]) == {1, 5}   # R2 cites blog.guide.example
    assert kn(ev.citation_weekly(con, F, "domain", "guide.example", by=())) == (2, 6)
    assert set(ev.citations(con, F, "domain", "blog.guide.example")["response_id"]) == {2}


def test_top_pages_and_the_gap_matrix(con):
    def rows(brand):
        return qs.top_pages(con, by(con, brand)).set_index("url")
    stay = "https://rivercabins.example/stay"
    one, hall, river = rows(None).loc[stay], rows(HALL).loc[stay], rows(RIVER).loc[stay]
    assert (one["owner"], one["names_us"], one["us_first"], one["tracked_brands"]) == ("ours", True, True, 1)
    assert (hall["owner"], hall["names_us"], hall["us_first"], hall["tracked_brands"]) == (SISTER, False, False, 1)
    assert (river["owner"], river["names_us"]) == ("ours", True)
    third = {"https://guide.example/x", "https://walks.example/new", "https://cabin-resale.example/r"}
    assert set(qs.gap_matrix(con, by(con, None))["url"]) == set(qs.gap_matrix(con, by(con, HALL))["url"]) == third


def test_the_gap_matrix_highlights_the_brand_that_is_us(con):
    from dashboard.views.sources import gap_table

    def highlighted(brand):
        f = by(con, brand)
        table = gap_table(f, qs.gap_matrix(con, f))
        styles = table._compute().ctx
        return {table.columns[col] for (_, col), style in styles.items() if style}
    assert highlighted(None) == highlighted(RIVER) == {RIVER} and highlighted(HALL) == set()


def test_examples_of_our_sites_and_of_pages_naming_us(con):
    def ids(brand, scope):
        return sorted(ev.citations(con, by(con, brand), scope)["response_id"])
    assert ids(None, "ours") == [1, 1, 1, 2, 5, 8, 9, 10] and ids(HALL, "ours") == [1, 5, 10]
    assert ids(None, "supporting") == [1, 1, 1, 2, 5, 5, 8, 9, 10] and ids(HALL, "supporting") == [1, 5, 10]
    f = by(con, HALL)
    assert kn(ev.citation_weekly(con, f, "ours", by=())) == kn(m.domain_citation_rate(con, f)) == (3, 7)
    owners = ev.citations(con, f, "domain", "rivercabins.example")["owner"]
    assert set(owners) == {SISTER}


def test_seo_follows_the_brand(con):
    def read(brand):
        f = by(con, brand)
        n = seo.naming_us(con, f).set_index("side")["naming_us"]
        return set(seo.quadrants(con, f)["quadrant"]), n["organic top 10"], n["AI Overview cited"]
    assert read(None) == ({"ranks and cited"}, 2, 3)
    assert read(HALL) == ({"cited, not ranking"}, 0, 2)
    assert read(RIVER) == ({"ranks, not cited"}, 2, 1)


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
        return d["facts"], {s["response_id"]: s["branded"] for s in d["context"]["sources"]}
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
    vid = con.execute("SELECT current_version_id FROM pages WHERE id = ?", (guide,)).fetchone()[0]
    con.execute("INSERT INTO confirmed_false_matches (item_type, item_id, brand, editor, at) "
                "VALUES ('page', ?, 'River Cabins', 'test', '2026-11-30')", (vid,))
    try:
        d = qs.page(con, F, guide)
        assert (d["facts"]["names_us"], d["facts"]["us_first"], d["facts"]["tracked_brands"]) == (False, False, 1)
        assert [b["name"] for b in d["context"]["brands"]] == ["Rosewood Gardens"]
    finally:   # the fixture is shared
        con.rollback()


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
        assert listed[3] == branded and set(qans.prompt_grid(con, f).query("number == 3")["branded"]) == {branded}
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
    assert qs.fetched(con, f) == {"pages": 7, "fetched": 5}
    df = qact.actions(con, f)
    action = df[df["rule"] == "get_onto_page"].iloc[0]
    assert action["page_id"] == walks
    shown = ev.citations(con, f, "page", int(action["page_id"]))        # what the action's button opens
    assert set(shown["response_id"]) == set(action["response_ids"]) == {1, 2} and set(shown["page_id"]) == {walks}
    assert set(shown["url"]) == {"https://walks-old.example/old"}         # the address cited
    assert kn(ev.citation_weekly(con, f, "page", walks, by=())) == (2, 6)
    assert set(ev.citations(con, f, "page", pid(con, "walks-old"))["response_id"]) == {1, 2}
    behind = qact.evidence(con, action["response_ids"], action["page_id"])
    assert set(behind["url"]) == {"https://walks-old.example/old"}
    assert "walks-old.example" in set(qs.top_domains(con, f)["domain"])   # a domain stays as cited


def test_a_brand_without_an_official_site(con):
    f = by(con, GATE)
    owners = set(qs.top_domains(con, f)["owner"])
    assert "ours" not in owners and SISTER in owners and "ours" not in set(qs.mix(con, f)["group"])
    assert kn(m.domain_citation_rate(con, f)) == (0, 7) and ev.citations(con, f, "ours").empty
    assert set(seo.quadrants(con, f)["quadrant"]) == {"neither"}
    assert not {"strengthen_page", "fix_broken_page", "reseller_cited"} & set(qact.actions(con, f)["rule"])
    assert qs.page(con, f, pid(con, "guide"))["context"]["links_to_us"] == []


def test_no_answer_cites_anything(con):
    f = m.Filters("oxylabs", "2026-11-08", 4, groups=("Z",))
    assert m.domain_citation_rate(con, f).empty and qs.top_domains(con, f).empty
    assert ev.citation_weekly(con, f, "ours", by=()).empty and seo.searches(con, f).empty


# ---- The MCP server and the pages ---------------------------------------------------------------------------------------

def test_the_mcp_details_follow_the_perspective(path, stay, monkeypatch, tmp_path):
    from mcpserver import server, tools
    monkeypatch.setattr(server, "CALL_LOG", tmp_path / "calls.jsonl")
    monkeypatch.setattr(tools.config, "DATABASE_URL", None)   # `path` is SQLite; the shared Postgres fixture may be open
    page = {"page_id": stay}

    def read(**kw):
        p, a, l = call(path, "get_page", **page, **kw), call(path, "get_answer", response_id=1, **kw), \
            call(path, "list_prompts", **kw)
        assert p["us"] == a["us"] == l["us"]
        owners = {s["domain"]: s["owner"] for s in a["sources"]}
        return p["us"], p["facts"]["names_us"], owners["rivercabins.example"], \
            next(r["branded"] for r in l["rows"] if r["number"] == 3)
    one, hall = (m.US, True, "ours", 1), (HALL, False, SISTER, 0)
    assert read() == one and read(perspective=HALL) == hall
    assert call(path, "get_overview")["project"]["ours"][0] == HALL
    non_branded = sum(r["branded"] == 0 for r in call(path, "list_prompts", perspective=HALL)["rows"])
    assert call(path, "get_overview")["project"]["non_branded"] < non_branded
    monkeypatch.setattr(tools.config, "PERSPECTIVE", HALL)
    assert read() == hall and read(perspective=m.US) == one
    after = call(path, "get_overview")["project"]
    assert (after["ours"], after["non_branded"]) == ([HALL], non_branded)
    for tool, args in (("get_page", page), ("get_answer", {"response_id": 1}), ("list_prompts", {})):
        assert "one of our brands" in error(path, tool, perspective="Rosewood Gardens", **args)
        monkeypatch.setattr(tools.config, "PERSPECTIVE", "Nobody")
        assert "settings.yaml" in error(path, tool, **args)
        monkeypatch.setattr(tools.config, "PERSPECTIVE", HALL)


def render(path, tmp_path, monkeypatch, brand, code):
    from streamlit.testing.v1 import AppTest

    import config
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.setattr(config, "DATABASE_URL", None)
    script = tmp_path / "page.py"
    script.write_text("from storage import db\nfrom dashboard.queries import metrics as m\n"
                      "f = m.Filters('oxylabs', '2026-11-08', 4)\n"
                      f"con = db.connect_readonly(); f = m.with_perspective(con, f, {brand!r}); con.close()\n" + code)
    st.cache_data.clear()   # the pages' cache is per process
    try:
        at = AppTest.from_file(str(script), default_timeout=60).run()
        assert not at.exception, at.exception
    finally:
        st.cache_data.clear()
    return "\n".join(str(x.value) for x in [*at.caption, *at.markdown])


@pytest.mark.parametrize("brand", [None, HALL])
@pytest.mark.parametrize("view", ["home", "overview", "prompts", "sources", "seo", "actions", "examples", "quality"])
def test_the_pages_render(path, tmp_path, monkeypatch, view, brand):
    said = render(path, tmp_path, monkeypatch, brand, f"from dashboard.views import {view}\n{view}.render(f)\n")
    if view == "seo":
        assert (f"{HALL}'s site" if brand else "one of our sites") in said


@pytest.mark.parametrize("brand", [None, HALL])
def test_the_details_render(path, stay, tmp_path, monkeypatch, brand):
    said = render(path, tmp_path, monkeypatch, brand, f"""
from dashboard.queries import answers
from dashboard.views import common, prompts, sources
sources.page_detail(f, {stay})
prompts.show_answer(f, common.q(answers.answer, f, 1), 'x')
""")
    assert "1 tracked brands" in said and (" · names one of our brands" in said) == (brand is None)
    assert ("**River Cabins**" in said) == (brand is None) and "**Orchard Hall**" in said
    assert ("our other brands" in said) == (brand is not None)


def test_the_group_of_our_other_brands_has_its_own_colour():
    from dashboard.views import common as c
    assert c.GROUP_COLORS[SISTER] not in (*c.PALETTE, c.OTHER) and c.GROUP_COLORS["competitor"] == c.PALETTE[1]


def test_only_we_take_our_colour(con):
    from dashboard.views import common as c

    def colours(brand):
        slots = c._brand_slots(con, by(con, brand))
        return [slots[b] for b in (HALL, RIVER, "Rosewood Gardens")]
    ours, sister, first = c.PALETTE[0], c.GROUP_COLORS[SISTER], c.PALETTE[1]
    assert colours(None) == [ours, ours, first]
    assert colours(HALL) == [ours, sister, first] and colours(RIVER) == [sister, ours, first]


@pytest.mark.parametrize("brand, bold", [(None, {HALL, RIVER}), (HALL, {HALL}), (RIVER, {RIVER})])
def test_an_answer_has_only_us_in_bold(con, monkeypatch, brand, bold):
    from dashboard.views import prompts
    monkeypatch.setattr(prompts, "_brand_patterns", lambda: [
        (b["name"], b["kind"], b["patterns"]) for b in config_tables.brands(con)])
    html = prompts.highlight(by(con, brand), "Orchard Hall, River Cabins, Rosewood Gardens.")
    marks = dict((name, style) for style, name in re.findall(r'<mark style="([^"]*)" title="([^"]*)"', html))
    assert set(marks) == {HALL, RIVER, "Rosewood Gardens"} and {b for b, s in marks.items() if s} == bold


def test_no_reader_of_the_stored_flags_that_ignore_the_perspective():
    stored = re.compile(r"\b(cites_ours|names_ours|ours_first|n_brands)\b|\*\s+FROM\s+(page|answer)_facts")
    found = [f"{p.relative_to(ROOT)}:{n}" for folder in ("dashboard", "mcpserver")
             for p in sorted((ROOT / "src" / folder).rglob("*.py"))
             for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if stored.search(line)]
    assert not found
