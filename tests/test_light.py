"""The light analysis of answers, citations and page texts, the source_details view, and a redo that equals what was made
on arrival (analysis/light.py), on a temporary SQLite database. Run with:  .venv/bin/pytest"""
import builders
import pytest

from analysis import light
from collection import reading
from storage import config_tables, db
from tasks.fetch_page import page_for

ANSWER = ("## The best gardens\n\nRosewood Gardens is closest to Ellerton. Orchard Hall is the most famous, from EUR 26. "
          "See [Orchard Hall](https://www.orchardhall.com/day-visit).\n- one\n- two\n")


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    builders.collection(c, "2026-11-10")
    yield c
    c.close()


def add(con, rid, engine="chatgpt", has_answer=1, md=ANSWER):
    assert builders.answer(con, 1, rid, engine, md, has_answer=has_answer) == rid


def source(con, rid, role, url, published=None, linked=0):
    page = page_for(con, url)["id"]
    if published:
        builders.version(con, page, "x", published=published)
    return builders.source(con, rid, page, role, marked=int(role == "cited"), linked=linked)


@pytest.fixture
def data(con):
    add(con, 1)
    for i, u in enumerate(["https://www.orchardhall.com/day-visit", "https://support.orchardhall.com/faq",
                           "https://rosewoodgardens.com/", "https://travelblog.example/gardens", "https://tripadvisor.com/x",
                           "https://orchardhallvaldoriatours.com/"], 1):
        source(con, 1, "cited", u, linked=int(i == 1))   # the first one's page is also linked in the text
    source(con, 1, "listed", "https://visitvaldoria.com/gardens")
    source(con, 1, None, "https://ellertonguide.example/")   # a role the reply doesn't tell counts nowhere
    add(con, 2, has_answer=0, md=None)
    add(con, 3, engine="google_ai_overview", md="Orchard Hall and Rosewood Gardens.")
    ids = {"old": source(con, 3, "cited", "https://a.eu/guide?utm_source=x", published="2026-10-01"),
           "later": source(con, 3, "cited", "https://b.eu/new", published="2026-11-11"),
           "none": source(con, 3, "cited", "https://c.eu/x")}
    for rank, u in ((4, "https://www.a.eu/guide/"), (1, "https://d.eu/"), (2, "https://a.eu/guide")):
        builders.organic(con, 3, rank, u)
    con.commit()
    return ids


def facts(con, table, key, value):
    r = con.execute(f"SELECT * FROM {table} WHERE {key} = ?", (value,)).fetchone()
    return dict(zip(r.keys(), r)) if r else None


def test_an_answers_counts_with_a_text_or_without(con, data):
    now = light.version(con)
    assert facts(con, "answer_light", "answer_id", 1) == {"answer_id": 1, "light_version": now, "words": 23,
                                                          "n_cited": 6}
    assert facts(con, "answer_light", "answer_id", 2) == {"answer_id": 2, "light_version": now, "words": 0,
                                                          "n_cited": 0}   # no AI Overview


def test_answers_made_together_get_the_same_analysis(con):
    def made(date):
        run = builders.collection(con, date)
        first, second = (builders.answer(con, run, prompt, text=ANSWER) for prompt in (1, 2))
        for address in ("orchardhall.com/a", "guide.example/a"):
            builders.source(con, first, page_for(con, f"https://{address}")["id"])
        builders.organic(con, second, 1, "guide.example/a")
        return first, second

    def analysed(ids):
        columns = {"answer_light": "words, n_cited", "answer_sites": "domain, site_type, site_role, brand_id",
                   "mentions": "brand_id", "marks": "analysis, needed, wanted_version, waits"}
        return [[tuple(r) for r in con.execute(f"SELECT {c} FROM {t} WHERE answer_id = ? ORDER BY {c}", (i,))]
                for i in ids for t, c in columns.items()]

    apart = made("2026-11-11")
    with builders.light_together(con):
        together = made("2026-11-12")
        assert not any(analysed(together))
    assert analysed(together) == analysed(apart)
    assert analysed(apart)[0] == [(23, 2)]


def test_an_answer_without_sources_cites_none(con):
    add(con, 1)
    assert facts(con, "answer_light", "answer_id", 1)["n_cited"] == 0


def test_a_sources_age(con, data):
    # Known when its page is dated, unless after the answer.
    assert [facts(con, "source_light", "source_id", data[k])["age_days"] for k in ("old", "later", "none")] == [
        40, None, None]


def test_the_view_tells_whose_a_source_is(con, data):
    # orchardhall.com and its subdomain are ours; rosewoodgardens.com a competitor's; tripadvisor, the lookalike
    # reseller and the unclassified blog a third party's.
    assert dict(con.execute("SELECT owner, COUNT(DISTINCT domain) FROM source_details WHERE answer_id = 1 "
                            "AND role = 'cited' GROUP BY owner").fetchall()) == {
        "ours": 2, "competitor": 1, "third_party": 3}
    row = con.execute("SELECT domain_type, domain_brand, page_type, age_days FROM source_details WHERE source_id = ?",
                      (data["old"],)).fetchone()
    assert tuple(row) == ("unclassified", None, "other", 40)


def snapshot(con):
    return {t: sorted(tuple(r) for r in con.execute(f"SELECT * FROM {t}"))
            for t in ("answer_light", "mentions", "question_brands", "answer_sites", "source_light", "text_light",
                      "page_mentions", "quote_checks", "light_versions")}


def test_a_redo_with_the_same_settings_changes_nothing(con, data):
    before = snapshot(con)
    assert all(before[t] for t in ("mentions", "answer_sites", "source_light", "text_light"))
    builders.light_again(con)
    assert snapshot(con) == before


def test_reading_a_reply_runs_the_light_analyses(con):
    reply = {"results": [{"json": {"markdown_text": "Orchard Hall is the best known.",
                                   "response_text": "Orchard Hall is the best known.",
                                   "citations": [{"url": "https://www.orchardhall.com/", "title": "OH",
                                                  "text": "Orchard Hall is the best known."}]}}]}
    builders.received(con, 1, reply, engine="gemini")
    assert reading.read_received(con) == {"read": 1}
    f = facts(con, "answer_light", "answer_id", 1)
    assert (f["words"], f["n_cited"]) == (6, 1)
    assert con.execute("SELECT page_type FROM source_light").fetchone()[0] == "home"


def test_version_changes_with_the_labels_and_brands(con):
    v = light.version(con)
    config_tables.save_label(con, "test", "a.eu", "forum")
    v2 = light.version(con)
    config_tables.save_brand(con, "test", "New Garden", "competitor", [r"new garden"])
    assert len({v, v2, light.version(con)}) == 3
