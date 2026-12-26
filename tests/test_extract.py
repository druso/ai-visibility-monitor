"""Extraction keeps ids; analysis never touches extracted rows; quote checks hang off stable ids.
On a temporary SQLite database. Run with:  DATABASE_URL= .venv/bin/pytest"""
import gzip
import json
import sqlite3

import pytest

from analysis import mentions, quotes
import extraction
from extraction import store
import config
import connectors
from storage import db
from dashboard.queries import metrics, sources
from tasks import fetch_page
from common import urls

A = "https://www.a.eu/gardens?utm_source=chatgpt.com#:~:text=rose%20walk"
A2 = "https://a.eu/gardens/#:~:text=open%20all%20year"
B = "https://b.eu/guide"
C = "https://c.eu/new"
PANEL = "https://panel.eu/x"


def gemini(cited, panel=(PANEL,)):
    """An Oxylabs Gemini reply: cited sources as (url, title, answer sentence), panel urls as listed."""
    return {"results": [{"json": {
        "markdown_text": "Orchard Hall is the best known. Rosewood Gardens has an rose walk.",
        "response_text": "Orchard Hall is the best known. Rosewood Gardens has an rose walk.",
        "citations": [{"url": u, "title": t, "text": q} for u, t, q in cited],
        "additional_results": {"sources_results": [{"url": u, "title": "P"} for u in panel]}}}]}


BASE = [(A, "Gardens", "Rosewood Gardens has an rose walk."), (B, "Guide", "Orchard Hall is the best known."),
        (A2, "", "Orchard Hall is the best known.")]


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    run = c.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES "
                    "('2026-11-10', 'oxylabs', '2026-11-10T00:00:00+00:00', 'done') RETURNING id").fetchone()[0]
    prompt = c.execute("SELECT id FROM prompts ORDER BY id LIMIT 1").fetchone()[0]
    c.execute("INSERT INTO responses (id, run_id, prompt_id, engine, location, status) "
              "VALUES (1, ?, ?, 'gemini', 'US', 'done')", (run, prompt))
    c.commit()
    yield c
    c.close()


def extract(con, raw):
    con.execute("UPDATE responses SET raw_json = ? WHERE id = 1", (gzip.compress(json.dumps(raw).encode()),))
    res = store.extract(con, 1, "gemini", "oxylabs", raw)
    mentions.mentions(con, [1])
    con.commit()
    return res


def snapshot(con):
    """Every extracted row, ids included."""
    return {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY id")]
            for t in ("sources", "source_urls", "quotes", "organic_results", "pages")}


def cid(con, url, role="cited"):
    return con.execute("SELECT c.id FROM sources c JOIN pages p ON p.id = c.page_id "
                       "WHERE p.url_key = ? AND c.role = ?", (urls.url_key(url), role)).fetchone()[0]


def test_variants_and_quotes_are_rows(con):
    extract(con, gemini(BASE))
    a = cid(con, A)
    assert [r[0] for r in con.execute("SELECT url FROM source_urls WHERE source_id = ? ORDER BY position", (a,))] \
        == [A, A2]
    q = [tuple(r) for r in con.execute("SELECT kind, text FROM quotes WHERE source_id = ? ORDER BY kind, position", (a,))]
    assert q == [("answer", "Rosewood Gardens has an rose walk."), ("answer", "Orchard Hall is the best known."),
                 ("page", "rose walk"), ("page", "open all year")]
    assert {r[0] for r in con.execute("SELECT role FROM sources")} == {"cited", "listed"}
    assert con.execute("SELECT extractor_version FROM responses").fetchone()[0] == "c7.e4"


def test_unchanged_parser_changes_nothing(con):
    assert extract(con, gemini(BASE))["result"] == "changed"
    before, h = snapshot(con), con.execute("SELECT extracted_hash FROM responses").fetchone()[0]
    assert extract(con, gemini(BASE))["result"] == "unchanged"
    con.execute("UPDATE responses SET extractor_version = 'old'")
    assert store.extract_all(con)["unchanged"] == 1
    assert store.extract_all(con, force=True)["unchanged"] == 1
    assert snapshot(con) == before
    assert con.execute("SELECT extracted_hash FROM responses").fetchone()[0] == h


def test_parser_change_updates_in_place(con):
    extract(con, gemini(BASE))
    a, b = cid(con, A), cid(con, B)
    a_urls = [r[0] for r in con.execute("SELECT id FROM source_urls WHERE source_id = ?", (a,))]
    h = con.execute("SELECT extracted_hash FROM responses").fetchone()[0]
    # The fixed parser no longer produces B, finds C, and puts A2's variant first.
    res = extract(con, gemini([(C, "New", ""), (A2, "", "Orchard Hall is the best known."),
                               (A, "Gardens", "Rosewood Gardens has an rose walk.")]))
    assert (res["result"], res["added"], res["removed"]) == ("changed", 1, 1)
    assert cid(con, A) == a
    assert con.execute("SELECT rank FROM sources WHERE id = ?", (a,)).fetchone()[0] == 2
    assert sorted(r[0] for r in con.execute("SELECT id FROM source_urls WHERE source_id = ?", (a,))) == sorted(a_urls)
    assert con.execute("SELECT url FROM source_urls WHERE source_id = ? AND position = 1", (a,)).fetchone()[0] == A2
    assert con.execute("SELECT COUNT(*) FROM sources WHERE id = ?", (b,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM quotes WHERE source_id = ?", (b,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM pages WHERE url_key = ?", (urls.url_key(B),)).fetchone()[0] == 1
    assert con.execute("SELECT extracted_hash FROM responses").fetchone()[0] != h


def test_mentions_rebuild_leaves_extraction_alone(con):
    extract(con, gemini(BASE))
    before = snapshot(con)
    con.execute("UPDATE brands SET patterns = ? WHERE name = 'Rosewood Gardens'", (json.dumps(["nothing matches this"]),))
    mentions.mentions(con)
    con.commit()
    assert snapshot(con) == before
    assert "Rosewood Gardens" not in {r[0] for r in con.execute(
        "SELECT b.name FROM mentions m JOIN brands b ON b.id = m.brand_id")}


def test_scraper_finds_sources_by_page_and_checks_quotes(con, monkeypatch):
    monkeypatch.setitem(config.SCRAPER, "since", "2026-01-01")
    extract(con, gemini(BASE))
    page = con.execute("SELECT id FROM pages WHERE url_key = ?", (urls.url_key(A),)).fetchone()[0]
    # The page redirected to a target page, whose version holds one of the two quoted passages.
    target = con.execute("INSERT INTO pages (url_key, url, domain, first_seen) VALUES "
                         "('https://a.eu/new', 'https://a.eu/new', 'a.eu', '2026-11-11') RETURNING id").fetchone()[0]
    con.execute("UPDATE pages SET status = 'alias', alias_of = ? WHERE id = ?", (target, page))
    vid = con.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route) "
                      "VALUES (?, '2026-11-11T00:00:00+00:00', 'h', 3, 'A **rose** walk by the river.', 'direct') "
                      "RETURNING id", (target,)).fetchone()[0]
    assert quotes.check_quotes(con) == 2
    assert quotes.check_quotes(con) == 0                                    # each pair once
    pc = sources.page_context(con, metrics.Filters("oxylabs", "2026-11-15"), vid)
    cit = [c for c in pc["sources"] if c["role"] == "cited"][0]
    assert cit["url"] == A
    assert {q["quote"]: q["found"] for q in cit["page_quotes"]} == {"rose walk": True, "open all year": False}
    listed = {r["url_key"]: r for r in fetch_page.scrape_list(con, due_only=False)}
    assert urls.url_key(B) in listed and urls.url_key(PANEL) not in listed
    assert listed[urls.url_key(B)]["engines"] == ["gemini"]


def test_every_provider_engine_has_an_extractor_version():
    for provider in config.PROVIDERS:
        for engine in connectors.PROVIDERS[provider].ENGINES:
            assert extraction.extractor_version(provider, engine)


def test_old_schema_is_refused(tmp_path):
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.execute("CREATE TABLE citations (id INTEGER PRIMARY KEY, response_id INTEGER, source_type TEXT)")
    c.close()
    with pytest.raises(SystemExit, match="export.py replay"):
        db.connect(old)


def test_rebuild_runs_once_per_code_version(con, monkeypatch):
    """The tick's rebuild (collection/derived.py): due on a fresh database, not after it ran, due again when a parser
    version is bumped; it then re-extracts the stale answer and rebuilds its mentions."""
    from collection import derived
    from extraction.parsers import oxylabs
    extract(con, gemini(BASE))
    assert derived.due(con)
    derived.rebuild(con)
    assert not derived.due(con)
    monkeypatch.setitem(oxylabs.VERSION, "gemini", oxylabs.VERSION["gemini"] + 1)
    assert derived.due(con)
    con.execute("DELETE FROM mentions")
    con.commit()
    counts = derived.rebuild(con)
    assert counts["extract unchanged"] == 1
    assert con.execute("SELECT extractor_version FROM responses").fetchone()[0] == extraction.extractor_version(
        "oxylabs", "gemini")
    assert con.execute("SELECT COUNT(*) FROM mentions").fetchone()[0] > 0
    assert not derived.due(con)


def _page(con, key, fetched=False, alias_of=None, first_seen="2026-11-10"):
    pid = con.execute("INSERT INTO pages (url_key, url, domain, first_seen, status, alias_of) VALUES (?,?,?,?,?,?) "
                      "RETURNING id", (key, key, urls.domain(key), first_seen,
                                       "alias" if alias_of else ("ok" if fetched else None), alias_of)).fetchone()[0]
    if fetched:
        vid = con.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, text_md, word_count, route) "
                          "VALUES (?, '2026-11-11', 'h', 'Rose walk.', 2, 'direct') RETURNING id", (pid,)).fetchone()[0]
        con.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (vid, pid))
    return pid


def _pages(con):
    return {r["id"]: (r["url_key"], r["status"], r["alias_of"]) for r in con.execute("SELECT * FROM pages")}


def test_remap_pages_to_new_url_rules(con):
    """After url_key()'s rules change (docs/database.md, "Tables", after `pages`): a page takes its new key in place,
    or becomes the alias of the page that has it; the fetched one keeps or takes the key. A second run changes
    nothing."""
    base = "https://shop.orchardhall.com/products/"
    alone = _page(con, base + "candle?oppcref=1")                           # new key free: re-keyed in place
    plain = _page(con, base + "gloves")                                     # unfetched, has the new key
    fetched_variant = _page(con, base + "gloves?variant=7", fetched=True)    # fetched: takes the key
    kept = _page(con, base + "tin", fetched=True)                           # fetched, has the new key
    variant = _page(con, base + "tin?variant=3", first_seen="2026-11-01")   # becomes its alias
    redirect = _page(con, "https://old.example/tin", alias_of=variant)      # an alias of it follows
    mug_variant = _page(con, base + "mug?variant=1")                        # the bare URL redirects here
    mug = _page(con, base + "mug", alias_of=mug_variant)
    con.commit()
    counts = store.remap_pages(con)
    con.commit()
    assert counts == {"pages re-keyed": 1, "pages merged": 3}
    assert _pages(con)[mug_variant] == (base + "mug", None, None)
    assert _pages(con)[mug] == (base + "mug?variant=1", "alias", mug_variant)
    pages = _pages(con)
    assert pages[alone] == (base + "candle", None, None)
    assert pages[fetched_variant] == (base + "gloves", "ok", None)
    assert pages[plain] == (base + "gloves?variant=7", "alias", fetched_variant)
    assert pages[kept] == (base + "tin", "ok", None)
    assert pages[variant] == (base + "tin?variant=3", "alias", kept)
    assert pages[redirect][2] == kept
    assert con.execute("SELECT first_seen FROM pages WHERE id = ?", (kept,)).fetchone()[0] == "2026-11-01"
    assert store.remap_pages(con) == {}
    assert _pages(con) == pages
