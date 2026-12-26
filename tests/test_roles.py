"""Only cited pages count as citations: one database whose answers cite a page, only list another, and use a third
without telling its role, read by every query, worklist and trigger that counts citations. An answer's own view shows
the three apart."""
from collections import namedtuple

import pytest

import analysis
import config
from conftest import DATABASES, database
from dashboard.queries import actions, analyses, configuration, evidence, ops, seo
from dashboard.queries import metrics as m
from dashboard.queries import sources as qs
from mcpserver import tools
from storage import db
from tasks import analyse, fetch_page

F = m.Filters("oxylabs", "2026-11-08", 4)
ENGINE = "google_ai_overview"   # so that the same answers count for the search page too
CITED, LISTED, UNKNOWN, PLAIN = ("cited.example", "listed.example", "unknown.example", "plain.example")

Seeded = namedtuple("Seeded", "con answers pages versions")


def seed(con):
    """Answers a: cites CITED, lists LISTED. b: lists LISTED. c: UNKNOWN, its role not told. d: cites PLAIN, lists
    LISTED. Every page but PLAIN is fetched and names Orchard Hall."""
    db.seed(con)
    analyse.sync_definitions(con)
    con.execute("UPDATE prompt_analyses SET since = '2026-01-01'")
    prompt = con.execute("SELECT prompt_id FROM prompt_analyses pa JOIN prompts p ON p.id = pa.prompt_id "
                         "WHERE p.branded = 0 AND pa.analysis = 'orchard_hall' ORDER BY p.number").fetchone()[0]
    run = con.execute("INSERT INTO runs (run_date, provider, started_at, status) "
                      "VALUES ('2026-11-02', 'oxylabs', '2026-11-02', 'done') RETURNING id").fetchone()[0]
    pages, versions = {}, {}
    for domain in (CITED, LISTED, UNKNOWN, PLAIN):
        url = f"https://{domain}/gardens"
        pages[domain] = con.execute(
            "INSERT INTO pages (url_key, url, domain, first_seen, status) VALUES (?, ?, ?, '2026-11-02', 'ok') "
            "RETURNING id", (url, url, domain)).fetchone()[0]
        if domain != PLAIN:
            versions[domain] = con.execute(
                "INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route) "
                "VALUES (?, '2026-11-03', ?, ?, 'Orchard Hall has a walled garden.', 'direct') RETURNING id",
                (pages[domain], domain, config.SCRAPER["min_words"])).fetchone()[0]
            con.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (versions[domain], pages[domain]))
    uses = {"a": [(CITED, "cited"), (LISTED, "listed")], "b": [(LISTED, "listed")], "c": [(UNKNOWN, None)],
            "d": [(PLAIN, "cited"), (LISTED, "listed")]}
    answers = {}
    for i, (name, sources) in enumerate(uses.items(), 1):
        answers[name] = rid = con.execute(
            "INSERT INTO responses (run_id, prompt_id, engine, location, sample_no, status, answer_md, extracted_hash, "
            "not_told) VALUES (?, ?, ?, 'US', ?, 'done', 'Orchard Hall is old.', 'h', ?) RETURNING id",
            (run, prompt, ENGINE, i, '["cited", "listed"]' if name == "c" else "[]")).fetchone()[0]
        for rank, (domain, role) in enumerate(sources, 1):
            cited = None if role is None else int(role == "cited")
            con.execute("INSERT INTO sources (response_id, page_id, role, marked, linked, rank) VALUES (?,?,?,?,?,?)",
                        (rid, pages[domain], role, cited, cited, rank))
        con.execute("INSERT INTO organic_results (response_id, rank, url_key, url, domain) "
                    "VALUES (?, 1, 'https://organic.example/', 'https://organic.example/', 'organic.example')", (rid,))
    job = con.execute("INSERT INTO jobs (task, item_key, version, status) VALUES ('other', 'k', 'v', 'done') "
                      "RETURNING id").fetchone()[0]
    for vid in versions.values():
        con.execute("INSERT INTO analysis_results (analysis, version, item_type, version_id, job_id, model, status, "
                    "output) VALUES ('orchard_hall', 'v', 'page', ?, ?, 'm', 'ok', '{}')", (vid, job))
    con.commit()
    analysis.apply_config(con)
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
    assert kn(m.brand_supporting_citation_rate(db_.con, F)) == (1, 2)   # a, of a and d


def test_the_actions_read_cited_pages(db_):
    assert set(actions.Context(db_.con, F).uses["domain"]) == {CITED, PLAIN}
    ids = list(db_.answers.values())

    def backed(**subject):
        df = actions.evidence(db_.con, ids, **subject)
        return set(df.loc[df["url"].notna(), "response_id"])
    assert backed(domain=CITED) == backed(page_id=db_.pages[CITED]) == {db_.answers["a"]}
    for other in (LISTED, UNKNOWN):
        assert backed(domain=other) == backed(page_id=db_.pages[other]) == set()


def test_the_examples_count_the_role_asked_for(db_):
    def weekly(*scope, **kw):
        return kn(evidence.citation_weekly(db_.con, F, *scope, **kw))
    assert weekly("supporting") == (1, 2)   # d cites a page that doesn't name us, and lists one that does
    assert weekly("supporting", role="listed") == (3, 3)
    assert weekly("domain", LISTED) == (0, 2) and weekly("page", db_.pages[UNKNOWN]) == (0, 2)
    assert set(evidence.citations(db_.con, F, "supporting")["domain"]) == {CITED}
    assert set(evidence.citations(db_.con, F, "supporting", role="listed")["domain"]) == {LISTED}


def test_the_page_analyses_are_of_cited_pages(db_):
    sql, params = analyses.items_sql(F, "orchard_hall", "page", None, 0)
    assert [r["item_id"] for r in db_.con.execute(sql, params).fetchall()] == [db_.versions[CITED]]
    assert analyses.page_coverage(db_.con, F, "orchard_hall") == {"analysed": 1, "eligible": 1}


def test_the_search_page_compares_with_cited_pages(db_):
    row = seo.naming_us(db_.con, F).set_index("side").loc["AI Overview cited"]
    assert (row["results"], row["fetched"], row["naming_us"]) == (2, 1, 1)


def test_the_sources_page_counts_the_roles_asked_for(db_):
    con = db_.con
    assert qs.fetched(con, F) == {"pages": 2, "fetched": 1}
    assert dict(qs.top_domains(con, F)[["domain", "answers"]].values) == {CITED: 1, PLAIN: 1}
    assert dict(qs.top_domains(con, F, roles=("listed",))[["domain", "answers"]].values) == {LISTED: 3}
    assert set(qs.top_pages(con, F)["domain"]) == {CITED, PLAIN}
    assert set(qs.top_pages(con, F, roles=("cited", "listed"))["domain"]) == {CITED, PLAIN, LISTED}
    assert qs.mix(con, F)["sites"].sum() == 2 and qs.mix(con, F, roles=("listed",))["sites"].sum() == 3


def test_the_mcp_server_counts_the_types_asked_for(db_):
    def rows(view, **kw):
        return tools.get_sources(db_.con, view, **kw)["rows"]
    assert {r["domain"] for r in rows("top_domains")} == {CITED, PLAIN}
    assert {r["domain"] for r in rows("top_domains", types=["listed"])} == {LISTED}
    assert {r["domain"] for r in rows("top_pages", types=["listed"])} == {LISTED}
    assert sum(r["sites"] for r in rows("mix", types=["cited", "listed"])) == 5


def test_the_worklists_hold_cited_sites(db_):
    con = db_.con
    assert dict(configuration.unlabelled(con)[["domain", "answers"]].values) == {CITED: 1, PLAIN: 1}
    assert {r["domain"]: r["answers"] for r in analysis.domains.unclassified(con)} == {CITED: 1, PLAIN: 1}


def test_labels_and_thin_pages_count_the_answers_citing_them(db_, monkeypatch):
    con = db_.con
    for domain in (CITED, LISTED, UNKNOWN):
        con.execute("INSERT INTO domain_labels (domain, type, source) VALUES (?, 'blog', 'test')", (domain,))
    counts = dict(configuration.labels(con)[["domain", "answers"]].values)
    assert (counts[CITED], counts[LISTED], counts[UNKNOWN]) == (1, 0, 0)
    monkeypatch.setitem(config.SCRAPER, "min_words", config.SCRAPER["min_words"] + 1)
    thin = dict(ops.thin_pages(con)[["url", "answers"]].values)
    assert thin == {f"https://{d}/gardens": n for d, n in ((CITED, 1), (LISTED, 0), (UNKNOWN, 0))}


def test_only_cited_pages_are_fetched_and_analysed(db_):
    con = db_.con
    assert {r["domain"] for r in fetch_page.scrape_list(con, due_only=False)} == {CITED, PLAIN}
    d = analyse.definition(con, "orchard_hall")
    key = [(f"orchard_hall:{db_.pages[CITED]}:{db_.versions[CITED]}", d["version"])]
    assert analyse.items(con, "page", d, False) == key
    assert analyse.backfill_items(con, "page", d) == {"new": [], "failed": [], "older": [key[0][0]]}   # its result: old


def test_an_answer_shows_each_role_under_its_own_label(tmp_path, monkeypatch):
    """A linked page says so; a page whose role the reply doesn't tell is shown apart, not left out."""
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    con = db.connect(tmp_path / "geo.db")
    s = seed(con)
    con.close()
    script = tmp_path / "view.py"
    script.write_text("import streamlit as st\nfrom dashboard.queries import answers\n"
                      "from dashboard.queries import metrics as m\nfrom dashboard.views import common, prompts\n"
                      "f = m.Filters('oxylabs', '2026-11-08')\n"
                      "prompts.show_answer(f, common.q(answers.answer, f, st.session_state['id']), 'Answer')\n")

    def shown(name):
        st.cache_data.clear()
        at = AppTest.from_file(str(script), default_timeout=60)
        at.session_state["id"] = s.answers[name]
        at.run()
        assert not at.exception
        return {e.label: [x.value for x in e.markdown] for e in at.expander}
    a = shown("a")
    assert [k for k in a if "isted" in k or "ited" in k][:2] == ["Cited (1)", "Listed, not cited (1)"]
    assert "linked in the text" in a["Cited (1)"][0] and "linked in the text" not in a["Listed, not cited (1)"][0]
    c = shown("c")
    (told,) = c["Cited or only listed: the reply doesn't tell (1)"]
    assert UNKNOWN in told and not {"Cited (1)", "Listed, not cited (1)"} & set(c)
    st.cache_data.clear()
