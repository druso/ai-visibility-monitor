"""An answer is written once and never changed; analysis never touches extracted rows; quote checks hang off stable ids.
On a temporary SQLite database. Run with:  .venv/bin/pytest"""
import gzip
import json

import builders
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
    builders.reply(c, builders.collection(c, "2026-11-10"), engine="gemini")
    c.commit()
    yield c
    c.close()


def extract(con, raw):
    """Store this as the reply and read it: a new answer, the one that counts. Returns its id."""
    con.execute("UPDATE replies SET raw_json = ? WHERE id = 1", (gzip.compress(json.dumps(raw).encode()),))
    answer_id = store.extract(con, 1, "gemini", "oxylabs", raw)
    mentions.mentions(con, [answer_id])
    con.commit()
    return answer_id


def snapshot(con):
    """Every extracted row, ids included."""
    return {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY id")]
            for t in ("answers", "sources", "quotes", "organic_results", "pages")}


def cid(con, url, role="cited"):
    return con.execute("SELECT c.id FROM sources c JOIN pages p ON p.id = c.page_id "
                       "WHERE p.url_key = ? AND c.role = ?", (urls.url_key(url), role)).fetchone()[0]


def first_url(con, source_id):
    return con.execute("SELECT url FROM sources WHERE id = ?", (source_id,)).fetchone()[0]


def test_a_page_keeps_its_first_address_and_every_quote(con):
    extract(con, gemini(BASE))
    a = cid(con, A)
    assert first_url(con, a) == A      # the first of its two addresses, as given
    q = [tuple(r) for r in con.execute("SELECT kind, text FROM quotes WHERE source_id = ? ORDER BY kind, position", (a,))]
    assert q == [("answer", "Rosewood Gardens has an rose walk."), ("answer", "Orchard Hall is the best known."),
                 ("page", "rose walk"), ("page", "open all year")]
    assert {r[0] for r in con.execute("SELECT role FROM sources")} == {"cited", "listed"}
    assert con.execute("SELECT parser_version FROM answers").fetchone()[0] == "c7.e4"


def test_a_reply_read_again_leaves_the_earlier_answer_as_it_was(con):
    """The same parser or a fixed one: a new answer with rows of its own, and `replies.answer_id` moves to it."""
    first = extract(con, gemini(BASE))
    before = snapshot(con)
    # The fixed parser no longer produces B, finds C, and puts A2's variant first.
    second = extract(con, gemini([(C, "New", ""), (A2, "", "Orchard Hall is the best known."),
                                  (A, "Gardens", "Rosewood Gardens has an rose walk.")]))
    assert con.execute("SELECT answer_id FROM replies").fetchone()[0] == second != first
    after = snapshot(con)
    assert all(set(before[t]) <= set(after[t]) for t in before)
    used = {r["url_key"]: r for r in con.execute(
        "SELECT p.url_key, s.rank, s.url FROM sources s JOIN pages p ON p.id = s.page_id WHERE s.answer_id = ? "
        "AND s.role = 'cited'", (second,))}
    assert set(used) == {urls.url_key(C), urls.url_key(A)}
    assert (used[urls.url_key(A)]["rank"], used[urls.url_key(A)]["url"]) == (2, A2)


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
    target = builders.page(con, "https://a.eu/new")
    con.execute("UPDATE pages SET status = 'alias', alias_of = ? WHERE id = ?", (target, page))
    vid = builders.version(con, target, "A **rose** walk by the river.", fetched_at="2026-11-11T00:00:00+00:00")
    assert quotes.check_quotes(con) == 2
    assert quotes.check_quotes(con) == 0                                    # each pair once
    pc = sources.page_context(con, metrics.Filters("oxylabs", "2026-11-15"), vid)
    cit = [c for c in pc["sources"] if c["role"] == "cited"][0]
    assert cit["url"] == A
    assert {q["quote"]: q["found"] for q in cit["page_quotes"]} == {"rose walk": True, "open all year": False}
    listed = {r["url_key"]: r for r in fetch_page.scrape_list(con, due_only=False)}
    assert urls.url_key(B) in listed and urls.url_key(PANEL) not in listed
    assert listed[urls.url_key(B)]["engines"] == ["gemini"]


def test_every_provider_engine_has_a_parser_version():
    for provider in config.PROVIDERS:
        for engine in connectors.PROVIDERS[provider].ENGINES:
            assert extraction.parser_version(provider, engine)


def test_the_rebuild_after_a_deploy_reads_no_reply_again(con, monkeypatch):
    """The tick's rebuild (collection/derived.py): due on a fresh database, not after it ran, due again when the code
    that derives data from the answers changes. A parser's new version is for `rebuild.py extract`, by hand."""
    from collection import derived
    from extraction.parsers import oxylabs
    extract(con, gemini(BASE))
    assert derived.due(con)
    derived.rebuild(con)
    assert not derived.due(con)
    monkeypatch.setitem(oxylabs.VERSION, "gemini", oxylabs.VERSION["gemini"] + 1)
    assert not derived.due(con)
    monkeypatch.setattr(mentions, "VERSION", mentions.VERSION + 1)
    assert derived.due(con)
    con.execute("DELETE FROM mentions")
    con.commit()
    derived.rebuild(con)
    assert con.execute("SELECT COUNT(*) FROM answers").fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM mentions").fetchone()[0] > 0
    assert not derived.due(con)


def _page(con, key, fetched=False, alias_of=None):
    """A page under a key of older rules: its address as it was given."""
    pid = builders.page(con, key, url_key=key, status="alias" if alias_of else ("ok" if fetched else None),
                        alias_of=alias_of)
    if fetched:
        builders.version(con, pid, "Rose walk.")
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
    variant = _page(con, base + "tin?variant=3")                            # becomes its alias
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
    assert store.remap_pages(con) == {}
    assert _pages(con) == pages
