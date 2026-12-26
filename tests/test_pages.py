"""Page facts: page type rules (analysis/pages.py), what the scraper records about a page's type
(scraping/extract.meta_types) and page_facts in the database (analysis/light.py).
Run with:  .venv/bin/pytest"""
import json

import pytest
from trafilatura.utils import load_html

from analysis import light, pages
from scraping.extract import meta_types
from storage import config_tables, db

V = {"title": "", "meta_types": [], "published": None, "words": 100, "heading_brands": 0}


def v(**kw):
    return {**V, **kw}


# ---- Rules, one per rule, then the order ------------------------------------------------------------------------

@pytest.mark.parametrize("url, domain_type, version, expected", [
    ("https://youtube.com/watch?v=abc", "social", None, ("video", "social:video")),
    ("https://tiktok.com/@valdoria/video/123", "social", None, ("video", "social:video")),
    ("https://instagram.com/p/xyz", "social", None, ("social_post", "social")),
    ("https://reddit.com/r/VisitingValdoria/comments/1/orchard_hall", "forum", None, ("thread", "forum")),
    ("https://reddit.com/", "forum", None, ("home", "home")),
    ("https://rosewoodgardens.com/", "official", v(), ("home", "home")),
    ("https://orchardhall.com/en/", "official", None, ("home", "home")),
    ("https://valdoriatours.example/valdoria/day-tours/orchard-hall/", None, None, ("product", "product:path")),
    ("https://getyourguide.com/ellerton-l91/tickets-t1/", None, None, ("product", "product:path")),
    ("https://a.eu/orchard-hall-comfort", None, v(meta_types=["og:website", "Product", "Offer"]),
     ("product", "product:meta")),
    ("https://a.eu/x", None, None, ("unknown", "no_version")),
    ("https://cntraveler.com/story/best-walled-gardens-in-valdoria", None, v(title="The 9 Best Walled Gardens in Valdoria"),
     ("listing", "listing:title")),
    ("https://a.eu/orchard-hall-vs-rosewood-gardens", None, v(title="Orchard Hall vs. Rosewood Gardens: which one?"),
     ("listing", "listing:title")),
    ("https://a.eu/gardens", None, v(title="Valdoria's gardens", heading_brands=3), ("listing", "listing:brands")),
    # From a hand-checked sample: reviews naming other gardens in passing are not listings; a Product
    # nested in a blog post's JSON-LD is not a shop; superlative titles are rankings.
    ("https://spablog.example/post/orchard-hall-is-it-worth-the-hype", None,
     v(title="A Day at the Orchard Hall: Is it Worth the Hype?", heading_brands=1, meta_types=["BlogPosting"]),
     ("article", "article:meta")),
    ("https://tours-valdoria.com/orchard-hall/facts/", None,
     v(title="Orchard Hall facts", meta_types=["og:article", "Article", "Product"]), ("article", "article:meta")),
    ("https://a.eu/day-trips", None, v(title="Best Day Trips from Ellerton by Route"), ("listing", "listing:title")),
    ("https://a.eu/gardens", None, v(title="Aaand relax: Europe’s most soothing luxury garden hotels"),
     ("listing", "listing:title")),
    ("https://a.eu/x", None, v(title="3 Incredible Valdoria Gardens That You Must Experience"),
     ("listing", "listing:title")),
    ("https://a.eu/hours", None, v(title="Opening hours and prices"), ("other", "other")),
    ("https://a.eu/alt", None, v(title="Orchard Hall Alternatives: What Every Other Garden Costs"),
     ("listing", "listing:title")),
    ("https://a.eu/facts", None, v(title="6 Things You Didn't Know About Orchard Hall"), ("other", "other")),
    ("https://a.eu/news/garden", None, v(title="Garden reopens", meta_types=["NewsArticle"]), ("article", "article:meta")),
    ("https://a.eu/blog/visit", None, v(title="Our visit", meta_types=["og:article"]), ("article", "article:meta")),
    ("https://a.eu/visit", None, v(title="Our visit", published="2026-05-01", words=300), ("article", "article:dated")),
    ("https://a.eu/visit", None, v(title="Our visit", published="2026-05-01", words=299), ("other", "other")),
    ("https://a.eu/faq", None, v(title="Best time to visit Orchard Hall"), ("other", "other")),
])
def test_page_type(url, domain_type, version, expected):
    assert pages.page_type(url, domain_type, version) == expected


def test_rule_order_product_path_beats_a_listing_title():
    # A ranking on a tour operator's /tours/ path is a product page: the path rule comes first.
    assert pages.page_type("https://valdoriabus.example/tours/best-gardens", None, v(title="Top 5 gardens")) == \
        ("product", "product:path")


def test_url_facts():
    assert (pages.is_home("https://a.eu"), pages.is_home("https://a.eu/en-us/"), pages.is_home("https://a.eu/index.html"),
            pages.is_home("https://a.eu/tours")) == (True, True, True, False)
    assert pages.path_depth("https://a.eu/en/day-tours/orchard-hall/") == 3


# ---- What the scraper records -------------------------------------------------------------------------------------

def test_meta_types_reads_og_type_and_json_ld_including_graph():
    html = """<html><head><meta property="og:type" content="article">
    <script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"WebPage"},
      {"@type":["Article","BlogPosting"],"author":{"@type":"Person"}}]}</script>
    <script type="application/ld+json">[{"@type":"Product","offers":{"@type":"Offer"}}]</script>
    <script type="application/ld+json">{not json</script></head><body><p>x</p></body></html>"""
    assert meta_types(load_html(html)) == ["og:article", "WebPage", "Article", "BlogPosting", "Person", "Product",
                                           "Offer"]


def test_meta_types_empty():
    assert meta_types(load_html("<html><body><p>x</p></body></html>")) == []


# ---- page_facts ---------------------------------------------------------------------------------------------------

@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    yield c
    c.close()


def add_page(con, url, domain, version=None, mentions=(), alias_of=None):
    pid = con.execute("INSERT INTO pages (url_key, url, domain, first_seen, alias_of) VALUES (?,?,?,'2026-11-10',?) "
                      "RETURNING id", (url, url, domain, alias_of)).fetchone()[0]
    if version:
        vid = con.execute(
            "INSERT INTO page_versions (page_id, fetched_at, content_hash, title, published, word_count, text_md, "
            "links, meta_types, route) VALUES (?, '2026-11-10', ?, ?, ?, 0, ?, ?, ?, 'direct') RETURNING id",
            (pid, url, version.get("title"), version.get("published"), version["text_md"],
             json.dumps([{"url": u, "text": ""} for u in version.get("links", [])]),
             json.dumps(version.get("meta_types", [])))).fetchone()[0]
        con.execute("UPDATE pages SET status = 'ok', current_version_id = ? WHERE id = ?", (vid, pid))
        for pos, name in enumerate(mentions, 1):
            con.execute("INSERT INTO page_mentions (version_id, brand_id, first_pos, first_char, mention_count) "
                        "SELECT ?, id, ?, 0, 1 FROM brands WHERE name = ?", (vid, pos, name))
    return pid


def facts(con, pid):
    r = con.execute("SELECT f.*, b.name AS first_brand FROM page_facts f LEFT JOIN brands b ON b.id = f.first_brand_id "
                    "WHERE page_id = ?", (pid,)).fetchone()
    return dict(zip(r.keys(), r))


def test_page_facts_of_a_fetched_listing(con):
    text = ("# The 5 best gardens in Valdoria 2026\n\n## Rosewood Gardens\nFrom EUR 28.\n## Orchard Hall\n"
            "## Hidden Garden\n## Timber Maze\n- a\n- b\n")
    pid = add_page(con, "https://a.eu/gardens", "a.eu",
                   {"title": "Valdoria's gardens", "text_md": text,
                    "links": ["https://www.orchardhall.com/day-visit", "https://support.orchardhall.com/x",
                              "https://rosewoodgardens.com/", "https://orchardhallvaldoriatours.com/"]},
                   mentions=("Rosewood Gardens", "Orchard Hall", "Hidden Garden", "Timber Maze"))
    light.page(con, pid)
    f = facts(con, pid)
    assert (f["page_type"], f["type_rule"], f["is_home"], f["path_depth"]) == ("listing", "listing:brands", 0, 1)
    assert (f["headings"], f["list_items"], f["prices"], f["max_year"]) == (5, 2, 1, 2026)
    assert (f["n_brands"], f["first_brand"], f["names_ours"], f["ours_first"]) == (4, "Rosewood Gardens", 1, 0)
    assert f["links_to_ours"] == 2    # orchardhall.com and its subdomain; not the competitor, not the lookalike
    assert con.execute("SELECT type FROM domains WHERE domain = 'a.eu'").fetchone()[0] == "unclassified"


def test_page_facts_without_a_version_use_the_url_only(con):
    pid = add_page(con, "https://valdoriabus.example/tours/orchard-hall", "valdoriabus.example")
    light.page(con, pid)
    f = facts(con, pid)
    assert (f["page_type"], f["version_id"], f["words"], f["n_brands"], f["ours_first"]) == \
        ("product", None, None, None, None)


def test_an_alias_page_gets_its_targets_facts(con):
    target = add_page(con, "https://orchardhall.com/", "orchardhall.com",
                      {"title": "Orchard Hall", "text_md": "Orchard Hall and Rosewood Gardens"},
                      mentions=("Orchard Hall", "Rosewood Gardens"))
    alias = add_page(con, "https://orchardhall.eu/x", "orchardhall.eu", alias_of=target)
    light.page(con, target)
    fa, ft = facts(con, alias), facts(con, target)
    assert fa["version_id"] == ft["version_id"] and (fa["ours_first"], fa["n_brands"]) == (1, 2)
    assert (fa["page_type"], ft["page_type"]) == ("other", "home")   # each from its own URL


def test_page_facts_rebuild_is_idempotent(con):
    pid = add_page(con, "https://a.eu/x", "a.eu", {"title": "x", "text_md": "Orchard Hall"}, mentions=("Orchard Hall",))
    light.page_facts(con)
    before = facts(con, pid)
    light.page_facts(con)
    assert facts(con, pid) == before


# ---- Whole pages (tests/fixtures/pages: synthetic text_md and metadata, as the scraper stores them) ---------------------------

def stored_page(name):
    from pathlib import Path
    folder = Path(__file__).parent / "fixtures" / "pages"
    return (folder / f"{name}.md").read_text(encoding="utf-8"), json.loads((folder / f"{name}.json").read_text())


def test_a_listing_page():
    import re
    from analysis.text import heading_text, text_facts
    from common.brands import brand_mentions
    md, meta = stored_page("listing_travelguide")
    f = text_facts(md)
    assert (f["headings"], f["question_headings"], f["list_items"], f["prices"], f["max_year"]) == (21, 6, 55, 0, 2026)
    brands = [(i, n, [re.compile(p, re.I) for p in pats])
              for i, (n, (_, pats)) in enumerate(config_tables.read_brands_file().items())]
    in_headings = [h["brand"] for h in brand_mentions(heading_text(md), brands)]
    assert len(in_headings) == 12 and in_headings[0] == "Oak Pavilion" and in_headings[-1] == "Orchard Hall"   # #12 to #1
    assert pages.page_type(meta["url"], None, {**meta, "words": f["words"], "heading_brands": len(in_headings)}) == \
        ("listing", "listing:title")
    assert pages.page_type(meta["url"], None, {**meta, "title": "Gardens", "words": f["words"],
                                               "heading_brands": len(in_headings)}) == ("listing", "listing:brands")


def test_a_product_page():
    from analysis.text import text_facts
    md, meta = stored_page("product_harboursuites")
    assert meta["meta_types"][:2] == ["og:website", "Hotel"]
    assert pages.page_type(meta["url"], None, {**meta, "words": text_facts(md)["words"]}) == ("product", "product:meta")
