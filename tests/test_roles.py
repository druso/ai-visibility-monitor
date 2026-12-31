"""Only cited pages count as citations: one database whose answers cite a page, only list another, and use a third
without telling its role, read by every query, worklist and trigger that counts citations. An answer's own view shows
the three apart."""
from collections import namedtuple

import builders
import pytest

import config
from conftest import DATABASES, database
from tool_calls import call
from figures import actions, analyses, basis, metrics
from figures import sources as qs
from operations import setup as configuration
from operations import status as ops
from storage import config_tables, db
from tasks import fetch_page

F = basis.Filters("oxylabs", "2026-11-08", 4)
ENGINE = "google_ai_overview"   # so that the same answers count for the search page too
CITED, LISTED, UNKNOWN, PLAIN = ("cited.example", "listed.example", "unknown.example", "plain.example")

Seeded = namedtuple("Seeded", "con answers pages versions")


def seed(con):
    """Answers a: cites CITED, lists LISTED. b: lists LISTED. c: UNKNOWN, its role not told. d: cites PLAIN, lists
    LISTED. Every page but PLAIN is fetched and names Orchard Hall."""
    db.seed(con)
    naming = config_tables.prompts_naming(con)
    prompt = next(number for i, number in con.execute(
        "SELECT p.id, p.number FROM prompt_analyses pa JOIN prompts p ON p.id = pa.prompt_id "
        "WHERE pa.analysis = 'orchard_hall' ORDER BY p.number") if i not in naming)
    run = builders.collection(con)
    pages, versions = {}, {}
    for domain in (CITED, LISTED, UNKNOWN, PLAIN):
        pages[domain] = builders.page(con, f"{domain}/gardens", status="ok")
        if domain != PLAIN:
            versions[domain] = builders.version(con, pages[domain], "Orchard Hall has a walled garden.",
                                                word_count=config.SCRAPER["min_words"])
    uses = {"a": [(CITED, "cited"), (LISTED, "listed")], "b": [(LISTED, "listed")], "c": [(UNKNOWN, None)],
            "d": [(PLAIN, "cited"), (LISTED, "listed")]}
    answers = {}
    for name, sources in uses.items():
        answers[name] = rid = builders.answer(con, run, prompt, ENGINE, "Orchard Hall is old.",
                                              not_told='["cited", "listed"]' if name == "c" else "[]")
        for domain, role in sources:
            cited = None if role is None else int(role == "cited")
            builders.source(con, rid, pages[domain], role, marked=cited, linked=cited)
        builders.organic(con, rid, 1, "organic.example")
    for vid in versions.values():
        builders.output(con, "orchard_hall", text_id=vid)
    con.commit()
    return Seeded(con, answers, pages, versions)


@pytest.fixture(params=DATABASES)
def db_(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    with database(request.param, tmp_path / "geo.db") as con:
        yield seed(con)


def kn(df):
    (row,) = df[["k", "n"]].astype(int).itertuples(index=False)
    return tuple(row)


def test_the_brand_supporting_rate_counts_cited_pages(db_):
    assert kn(metrics.brand_supporting_citation_rate(db_.con, F)) == (1, 2)   # a, of a and d


def test_the_actions_read_cited_pages(db_):
    assert set(actions.Context(db_.con, F).uses["domain"]) == {CITED, PLAIN}


def test_a_filter_on_a_site_or_a_page_is_on_what_answers_cite(db_):
    def found(**given):
        return {r["answer"] for r in call(db_.con, "find_answers", **given)["rows"]}
    assert kn(metrics.citation_rate(db_.con, F, "supporting")) == (1, 2)   # d cites a page that doesn't name us, and lists one that does
    assert found(site=[CITED]) == found(page=[db_.pages[CITED]]) == {db_.answers["a"]}
    for other in (LISTED, UNKNOWN):
        assert found(site=[other]) == found(page=[db_.pages[other]]) == set()


def test_the_page_analyses_are_of_cited_pages(db_):
    sql, params = analyses.items_sql(F, "orchard_hall", "page")
    assert [r["item_id"] for r in db_.con.execute(sql, params).fetchall()] == [db_.versions[CITED]]


def test_the_sources_are_the_cited_ones(db_):
    con = db_.con
    assert dict(qs.top_domains(con, F)[["domain", "answers"]].values) == {CITED: 1, PLAIN: 1}
    pages = qs.top_pages(con, F)
    assert set(pages["domain"]) == {CITED, PLAIN} and pages["text_id"].notna().sum() == 1
    assert qs.mix(con, F)["sites"].sum() == 2


def test_the_mcp_server_counts_cited_sources(db_):
    def rows(view):
        return call(db_.con, "get_sources", view=view)["rows"]
    assert {r["site"] for r in rows("sites")} == {CITED, PLAIN} and sum(r["sites"] for r in rows("mix")) == 2
    assert {r["url"].split("/")[2] for r in rows("pages")} == {CITED, PLAIN}


def test_the_worklists_hold_cited_sites(db_):
    con = db_.con
    assert dict(configuration.unlabelled(con)[["domain", "answers"]].values) == {CITED: 1, PLAIN: 1}


def test_labels_and_thin_pages_count_the_answers_citing_them(db_, monkeypatch):
    con = db_.con
    for domain in (CITED, LISTED, UNKNOWN):
        con.execute("INSERT INTO domain_labels (domain, type, source) VALUES (?, 'blog', 'test')", (domain,))
    counts = dict(configuration.labels(con)[["domain", "answers"]].values)
    assert (counts[CITED], counts[LISTED], counts[UNKNOWN]) == (1, 0, 0)
    monkeypatch.setitem(config.SCRAPER, "min_words", config.SCRAPER["min_words"] + 1)
    thin = dict(ops.thin_pages(con)[["url", "answers"]].values)
    assert thin == {f"https://{d}/gardens": n for d, n in ((CITED, 1), (LISTED, 0), (UNKNOWN, 0))}


def test_only_cited_pages_are_fetched(db_):
    con = db_.con
    assert {r["domain"] for r in fetch_page.scrape_list(con, due_only=False)} == {CITED, PLAIN}


def test_an_answer_says_the_role_of_each_source(db_):
    """One whose role the reply doesn't tell says so; it isn't left out."""
    def roles(name):
        rows = call(db_.con, "get_answer", answer=db_.answers[name], include=["sources"])["sources"]["rows"]
        return {r["url"].split("/")[2]: r.get("role") for r in rows}
    assert roles("a") == {CITED: "cited", LISTED: "listed"}
    assert roles("c")[UNKNOWN] is None
