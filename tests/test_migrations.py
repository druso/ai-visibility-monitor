"""storage/migrations.py on a database made by an earlier release: tests/fixtures/schema_v1/ is the schema of version 1,
on either database. The releases before it have the same tables and no schema_version."""
import gzip
import json
import sqlite3
from pathlib import Path

import pytest

from card_replies import CHATGPT
from collection import derived
from conftest import DATABASES, postgres
from dashboard.queries import metrics, sources
from storage import db, health

V1 = Path(__file__).parent / "fixtures" / "schema_v1"
OLD_FACTS = ("response_id, words, headings, question_headings, list_items, tables, md_links, prices, n_brands, names_ours, "
             "n_cited, n_inline, n_listed, n_cited_domains, cited_ours, cited_competitor, cited_third_party, "
             "cited_unclassified, cites_ours, links_ours")
# Answer 1 uses page 1 in all three ways, page 2 as a link and in the list, pages 3 and 4 once; (id, type, page, rank).
SOURCES = [(1, "cited", 3, 1), (2, "cited", 1, 2), (3, "inline", 2, 1), (4, "inline", 1, 2), (5, "listed", 4, 1),
           (6, "listed", 2, 2), (7, "listed", 1, 3)]
URLS = [(2, "https://p1.example/", 1), (4, "https://p1.example/", 1), (4, "https://p1.example/?a=1", 2),
        (7, "https://p1.example/?b=1", 1), (3, "https://p2.example/", 1), (6, "https://p2.example/", 1)]
QUOTES = [(1, 2, "answer", "Orchard Hall is warm.", 1), (2, 4, "answer", "Orchard Hall is warm.", 1),
          (3, 4, "page", "rose walk", 1), (4, 7, "answer", "Open all year.", 1), (5, 7, "page", "rose walk", 1)]


def fill(run):
    run("INSERT INTO prompts (id, number, group_code, text, branded) VALUES (1, 1, 'A', 'Which garden?', 0)")
    run("INSERT INTO runs (id, run_date, provider, started_at, status) VALUES (1, '2026-11-10', 'oxylabs', '2026-11-10', 'done')")
    run("INSERT INTO responses (id, run_id, prompt_id, engine, location, status, answer_md) "
        "VALUES (1, 1, 1, 'chatgpt', 'US', 'done', 'Orchard Hall is warm.')")
    for i in range(1, 5):
        run(f"INSERT INTO pages (id, url_key, url, domain, first_seen) VALUES ({i}, 'https://p{i}.example/', "
            f"'https://p{i}.example/', 'p{i}.example', '2026-11-10')")
    run("INSERT INTO page_versions (id, page_id, fetched_at, content_hash, word_count, text_md, route) "
        "VALUES (1, 1, '2026-11-11', 'h', 2, 'A rose walk.', 'direct')")
    for i, kind, page, rank in SOURCES:
        run(f"INSERT INTO sources (id, response_id, source_type, page_id, rank, title, source_name) "
            f"VALUES ({i}, 1, '{kind}', {page}, {rank}, '{'' if i == 2 else f'Title {i}'}', "
            f"{'NULL' if i == 2 else repr(f'Name {i}')})")
        run(f"INSERT INTO source_facts (source_id) VALUES ({i})")
    for source, url, position in URLS:
        run(f"INSERT INTO source_urls (source_id, url, position) VALUES ({source}, '{url}', {position})")
    for i, source, kind, text, position in QUOTES:
        run(f"INSERT INTO quotes (id, source_id, kind, text, position) VALUES ({i}, {source}, '{kind}', '{text}', {position})")
    run("INSERT INTO quote_checks (quote_id, version_id, found) VALUES (3, 1, 1)")
    run("INSERT INTO quote_checks (quote_id, version_id, found) VALUES (5, 1, 1)")
    run(f"INSERT INTO answer_facts ({OLD_FACTS}) VALUES (1, 4, 0,0,0,0,0,0, 1,1, 2,2,3, 2, 0,0,2,0, 0,0)")


@pytest.fixture(params=DATABASES)
def upgrade(request, tmp_path):
    """upgrade(release): a database of that release, opened by this code: the connection."""
    versions = {"v0.7.0": "INSERT INTO schema_version (version) VALUES (1)", "v0.6.0": "DROP TABLE schema_version"}
    if request.param == "sqlite":
        def make(release):
            raw = sqlite3.connect(tmp_path / "old.db")
            raw.executescript((V1 / "schema.sql").read_text())
            fill(raw.execute)
            raw.execute(versions[release])
            raw.commit()
            raw.close()
            return db.connect(tmp_path / "old.db")
        yield make
        return
    import psycopg
    opened = []
    with postgres() as url:
        def make(release):
            with psycopg.connect(url) as raw:
                raw.execute((V1 / "schema_pg.sql").read_text())
                fill(raw.execute)
                for table in ("pages", "sources", "quotes"):   # filled with their ids: new rows come after them
                    raw.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), 100)")
                raw.execute(versions[release])
            opened.append(db.connect())
            return opened[-1]
        yield make
        for con in opened:
            con.close()


def rows(con, sql):
    return [tuple(r) for r in con.execute(sql).fetchall()]


def everything(con):
    return {t: rows(con, f"SELECT * FROM {t} ORDER BY 1") for t in
            ("sources", "source_urls", "quotes", "quote_checks", "source_facts", "answer_facts", "schema_version")}


@pytest.mark.parametrize("release", ["v0.7.0", "v0.6.0"])
def test_an_answers_page_becomes_one_source_and_loses_nothing(upgrade, release):
    con = upgrade(release)
    assert db.schema_version(con) == db.SCHEMA_VERSION
    # Page 1: cited, and linked too; page 2: linked, so cited. The kept row is the first of cited, inline, listed.
    assert rows(con, "SELECT id, page_id, role, marked, linked, rank FROM sources ORDER BY role, rank") == [
        (1, 3, "cited", 1, 0, 1), (2, 1, "cited", 1, 1, 2), (3, 2, "cited", 0, 1, 3), (5, 4, "listed", 0, 0, 1)]
    assert rows(con, "SELECT title, source_name FROM sources WHERE id = 2") == [("Title 4", "Name 4")]
    assert rows(con, "SELECT url, position FROM source_urls WHERE source_id = 2 ORDER BY position") == [
        ("https://p1.example/", 1), ("https://p1.example/?a=1", 2), ("https://p1.example/?b=1", 3)]
    assert rows(con, "SELECT id, kind, text, position FROM quotes WHERE source_id = 2 ORDER BY id") == [
        (1, "answer", "Orchard Hall is warm.", 1), (3, "page", "rose walk", 1), (4, "answer", "Open all year.", 2)]
    assert rows(con, "SELECT quote_id, found FROM quote_checks") == [(3, 1)]      # its quote moved with it
    for table in ("source_urls", "quotes", "source_facts"):
        assert rows(con, f"SELECT COUNT(*) FROM {table} WHERE source_id NOT IN (SELECT id FROM sources)") == [(0,)]
    assert rows(con, "SELECT n_cited, n_linked, n_listed FROM answer_facts") == [(2, 2, 3)]   # as counted: rebuilt later
    assert rows(con, "SELECT not_told FROM responses") == [(None,)]
    con.execute("INSERT INTO sources (response_id, page_id, rank) VALUES (1, (SELECT MIN(id) FROM pages), 9) "
                "ON CONFLICT (response_id, page_id) DO UPDATE SET role = NULL, marked = NULL, linked = NULL")
    con.rollback()


def test_the_migration_runs_again_without_effect(upgrade):
    con = upgrade("v0.7.0")
    before = everything(con)
    con.commit()
    con.execute("UPDATE schema_version SET version = 1")   # as if it had stopped before writing the version
    con.commit()
    db.ensure_schema(con, "test")
    assert everything(con) == before


@pytest.mark.parametrize("release", ["v0.7.0", "v0.6.0"])
def test_the_first_rebuild_fills_the_new_tables(upgrade, release):
    """The migration leaves them empty: what they hold comes from the stored replies, once, and a second one changes
    nothing."""
    con = upgrade(release)
    tables = ("products", "offers", "ads", "places", "search_queries", "coverage", "ad_brands", "place_brands")
    assert not any(rows(con, f"SELECT * FROM {t}") for t in tables)
    con.execute("UPDATE responses SET raw_json = ?", (gzip.compress(json.dumps(CHATGPT).encode()),))
    con.commit()
    db.seed(con)
    assert derived.due(con)
    derived.rebuild(con)
    first = {t: sorted(rows(con, f"SELECT * FROM {t}"), key=repr) for t in tables}
    assert all(first.values()) and len(first["products"]) == 4 and len(first["ads"]) == 3
    assert not derived.due(con)
    con.execute("UPDATE responses SET extractor_version = NULL, extracted_hash = NULL")
    con.commit()
    derived.rebuild(con)
    assert {t: sorted(rows(con, f"SELECT * FROM {t}"), key=repr) for t in tables} == first


def test_the_dashboard_reads_a_migrated_database_before_the_first_tick(upgrade):
    """The app may open before the tick has extracted anything again: the figures are the old ones, a link counted."""
    con = upgrade("v0.7.0")
    f = metrics.Filters("oxylabs", "2026-11-10", 1)
    assert int(metrics.METRICS["domain_citation_rate"](con, f)["n"].iloc[0]) == 1
    assert int(metrics.METRICS["citation_share"](con, f)["n"].iloc[0]) == 3
    assert set(sources.top_domains(con, f)["domain"]) == {"p1.example", "p2.example", "p3.example"}
    assert [r["sources"] for r in health.history(con)] == [3]
