"""Answer facts, source facts, the source_details view, and incremental = full (analysis/light.py), on a temporary
SQLite database. Run with:  .venv/bin/pytest"""
import builders
import pytest

from analysis import light, mentions
from collection import runs
from common.brands import load_brands
from storage import config_tables, db
from tasks.fetch_page import page_for

ANSWER = ("## The best gardens\n\nRosewood Gardens is closest to Ellerton. Orchard Hall is the most famous, from EUR 26. "
          "See [Orchard Hall](https://www.orchardhall.com/day-visit).\n- one\n- two\n")


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    builders.run(c, "2026-11-10")
    yield c
    c.close()


def response(con, rid, engine="chatgpt", status="done", md=ANSWER):
    builders.answer(con, 1, rid, engine, md, id=rid, status=status)


def source(con, rid, role, url, published=None, linked=0):
    page = page_for(con, url)["id"]
    if published:
        builders.version(con, page, "x", published=published)
    return builders.source(con, rid, page, role, marked=int(role == "cited"), linked=linked)


@pytest.fixture
def data(con):
    response(con, 1)
    for i, u in enumerate(["https://www.orchardhall.com/day-visit", "https://support.orchardhall.com/faq",
                           "https://rosewoodgardens.com/", "https://travelblog.example/gardens", "https://tripadvisor.com/x",
                           "https://orchardhallvaldoriatours.com/"], 1):
        source(con, 1, "cited", u, linked=int(i == 1))   # the first one's page is also linked in the text
    source(con, 1, "listed", "https://visitvaldoria.com/gardens")
    source(con, 1, None, "https://ellertonguide.example/")   # a role the reply doesn't tell counts nowhere
    response(con, 2, status="no_answer", md=None)
    response(con, 3, engine="google_ai_overview", md="Orchard Hall and Rosewood Gardens.")
    ids = {"old": source(con, 3, "cited", "https://a.eu/guide?utm_source=x", published="2026-10-01"),
           "later": source(con, 3, "cited", "https://b.eu/new", published="2026-11-11"),
           "none": source(con, 3, "cited", "https://c.eu/x")}
    for rank, u in ((4, "https://www.a.eu/guide/"), (1, "https://d.eu/"), (2, "https://a.eu/guide")):
        builders.organic(con, 3, rank, u)
    mentions.mentions(con)
    con.commit()
    return ids


def facts(con, table, key, value):
    r = con.execute(f"SELECT * FROM {table} WHERE {key} = ?", (value,)).fetchone()
    return dict(zip(r.keys(), r)) if r else None


def test_answer_facts(con, data):
    for rid in (1, 2, 3):
        light.answer(con, rid)
    f = facts(con, "answer_facts", "response_id", 1)
    assert (f["words"], f["headings"], f["list_items"], f["md_links"], f["prices"]) == (23, 1, 2, 1, 1)
    rose = con.execute("SELECT id FROM brands WHERE name = 'Rosewood Gardens'").fetchone()[0]
    assert (f["n_brands"], f["first_brand_id"], f["names_ours"], f["ours_first"]) == (2, rose, 1, 0)
    assert (f["n_cited"], f["n_linked"], f["n_listed"], f["n_cited_domains"]) == (6, 1, 1, 6)
    # Sites, once per answer: orchardhall.com and its subdomain are ours; rosewoodgardens.com a competitor; tripadvisor,
    # the lookalike reseller and the unclassified blog third party, of which one unclassified.
    assert (f["cited_ours"], f["cited_competitor"], f["cited_third_party"], f["cited_unclassified"]) == (2, 1, 3, 1)
    assert (f["cites_ours"], f["links_ours"]) == (1, 1)
    assert facts(con, "answer_facts", "response_id", 2) is None   # no AI Overview: no row
    assert facts(con, "answer_facts", "response_id", 3)["ours_first"] == 1


def test_source_facts_age_and_organic_rank(con, data):
    light.answer(con, 3)
    old, later, none = (facts(con, "source_facts", "source_id", data[k]) for k in ("old", "later", "none"))
    assert (old["age_days"], old["organic_rank"]) == (40, 2)    # url_key matches www./trailing slash variants
    assert (later["age_days"], later["organic_rank"]) == (None, None)   # published after the answer
    assert (none["age_days"], none["organic_rank"]) == (None, None)


def test_organic_rank_only_for_ai_overviews(con, data):
    light.answer(con, 1)
    assert {r[0] for r in con.execute("SELECT organic_rank FROM source_facts")} == {None}


def test_sites_count_once_per_answer(con, data):
    source(con, 1, "cited", "https://www.orchardhall.com/garden")       # a second page of a site already cited
    light.answer(con, 1)
    f = facts(con, "answer_facts", "response_id", 1)
    assert (f["n_cited"], f["n_cited_domains"], f["cited_ours"]) == (7, 6, 2)


def test_the_view_agrees_with_answer_facts(con, data):
    light.rebuild(con)
    by_owner = dict(con.execute("SELECT owner, COUNT(DISTINCT domain) FROM source_details WHERE response_id = 1 "
                                "AND role = 'cited' GROUP BY owner").fetchall())
    f = facts(con, "answer_facts", "response_id", 1)
    assert by_owner == {"ours": f["cited_ours"], "competitor": f["cited_competitor"],
                        "third_party": f["cited_third_party"]}
    row = con.execute("SELECT domain_type, domain_brand, page_type FROM source_details WHERE source_id = ?",
                      (data["old"],)).fetchone()
    assert tuple(row) == ("unclassified", None, "other")


def snapshot(con):
    return {t: sorted(tuple(r) for r in con.execute(f"SELECT * FROM {t}"))
            for t in ("domains", "page_facts", "answer_facts", "source_facts")}


def test_incremental_equals_full(con, data):
    for rid in (1, 2, 3):
        light.answer(con, rid)
    for pid in [r[0] for r in con.execute("SELECT id FROM pages WHERE current_version_id IS NOT NULL")]:
        light.page(con, pid)
    con.commit()
    incremental = snapshot(con)
    light.rebuild(con)
    assert snapshot(con) == incremental
    assert con.execute("SELECT version FROM scheduler_state WHERE task = 'light'").fetchone()[0] == light.version(con)


def test_store_result_runs_the_light_analyses(con):
    response(con, 4, engine="gemini", status="pending", md=None)
    reply = {"results": [{"json": {"markdown_text": "Orchard Hall is the best known.",
                                   "response_text": "Orchard Hall is the best known.",
                                   "citations": [{"url": "https://www.orchardhall.com/", "title": "OH",
                                                  "text": "Orchard Hall is the best known."}]}}]}
    runs.store_result(con, 4, "gemini", "oxylabs", reply, load_brands(con))
    f = facts(con, "answer_facts", "response_id", 4)
    assert (f["n_cited"], f["cited_ours"], f["ours_first"]) == (1, 1, 1)
    home = page_for(con, "https://www.orchardhall.com/")["id"]
    assert facts(con, "page_facts", "page_id", home)["page_type"] == "home"


def test_version_changes_with_the_labels_and_brands(con):
    v = light.version(con)
    config_tables.save_label(con, "test", "a.eu", "forum")
    v2 = light.version(con)
    config_tables.save_brand(con, "test", "New Garden", "competitor", [r"new garden"])
    assert len({v, v2, light.version(con)}) == 3
