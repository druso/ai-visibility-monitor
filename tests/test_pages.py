"""Page facts: page type rules (analysis/pages.py), what the scraper records about a page's type
(scraping/extract.meta_types) and what a citation keeps of its page (analysis/light.py).
Run with:  .venv/bin/pytest"""
import json

import builders
import pytest
from trafilatura.utils import load_html

from analysis import light, pages
from scraping.extract import meta_types
from storage import config_files, db

WORDS = config_files.read_tracking_file()["page_words"]
V = {"title": "", "meta_types": [], "published": None, "words": 100, "heading_brands": 0}


def v(**kw):
    return {**V, **kw}


# ---- Rules, one per rule, then the order ------------------------------------------------------------------------

@pytest.mark.parametrize("url, role, version, expected", [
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
def test_page_type(url, role, version, expected):
    assert pages.page_type(url, role, WORDS, version) == expected


def test_rule_order_product_path_beats_a_listing_title():
    # A ranking on a tour operator's /tours/ path is a product page: the path rule comes first.
    assert pages.page_type("https://valdoriabus.example/tours/best-gardens", None, WORDS, v(title="Top 5 gardens")) == \
        ("product", "product:path")


def test_home_pages():
    assert (pages.is_home("https://a.eu"), pages.is_home("https://a.eu/en-us/"), pages.is_home("https://a.eu/index.html"),
            pages.is_home("https://a.eu/tours")) == (True, True, True, False)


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


# ---- Kept with a citation ------------------------------------------------------------------------------------------

@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    yield c
    c.close()


def kept(con, page_id):
    """What an answer citing the page keeps of it."""
    source = builders.source(con, builders.answer(con, builders.collection(con)), page_id)
    return tuple(con.execute("SELECT text_id, page_type FROM source_light WHERE source_id = ?", (source,)).fetchone())


def test_a_fetched_listing(con):
    text = ("# The 5 best gardens in Valdoria 2026\n\n## Rosewood Gardens\nFrom EUR 28.\n## Orchard Hall\n"
            "## Hidden Garden\n## Why the Timber Maze?\n- a\n- b\n")
    page = builders.page(con, "https://a.eu/gardens")
    text_id = builders.version(con, page, text, title="Valdoria's gardens")
    assert kept(con, page) == (text_id, "listing")   # by its headings
    assert tuple(con.execute("SELECT text_id, light_version, words, question_headings, site_type FROM text_light")
                 .fetchone()) == (text_id, light.version(con), 22, 1, "unclassified")


def test_without_a_text_the_address_alone_tells_the_type(con):
    assert kept(con, builders.page(con, "https://valdoriabus.example/tours/orchard-hall")) == (None, "product")


def test_a_page_cited_by_another_address_is_its_main_one(con):
    target = builders.page(con, "https://orchardhall.com/", "Orchard Hall and Rosewood Gardens")
    alias = builders.page(con, "https://orchardhall.eu/x", alias_of=target, status="alias")
    assert kept(con, alias) == kept(con, target) == (builders.current(con, target), "home")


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
    assert f["question_headings"] == 6
    brands = [(i, n, [re.compile(p, re.I) for p in pats])
              for i, (n, (_, pats)) in enumerate(config_files.read_brands_file().items())]
    in_headings = [h["brand"] for h in brand_mentions(heading_text(md), brands)]
    assert len(in_headings) == 12 and in_headings[0] == "Oak Pavilion" and in_headings[-1] == "Orchard Hall"   # #12 to #1
    assert pages.page_type(meta["url"], None, WORDS, {**meta, "words": f["words"], "heading_brands": len(in_headings)}) == \
        ("listing", "listing:title")
    assert pages.page_type(meta["url"], None, WORDS, {**meta, "title": "Gardens", "words": f["words"],
                                                      "heading_brands": len(in_headings)}) == ("listing", "listing:brands")


def test_a_product_page():
    from analysis.text import text_facts
    md, meta = stored_page("product_harboursuites")
    assert meta["meta_types"][:2] == ["og:website", "Hotel"]
    assert pages.page_type(meta["url"], None, WORDS, {**meta, "words": text_facts(md)["words"]}) == ("product", "product:meta")
