"""Products, offers, ads, places and search queries: read from each engine's reply (extraction/parsers/), stored in
place, matched to brands (analysis/mentions.py), and never a mention or a source. What the parsers declare
(coverage)."""
import copy
import gzip
import json
import sqlite3

import pytest

import analysis
import config
import export
import rebuild
from analysis import domains, mentions
from card_replies import ACLK, AI_MODE, CHATGPT, GUIDE, OVERVIEW, SHOP, VIEWER
from collection import derived, runs
from common.brands import load_brands
from conftest import DATABASES, database, needs_postgres, postgres
from extraction import declared, parsers, store
from extraction.model import Ad, Offer, Place, Product
from extraction.parsers import common, oxylabs
from storage import config_tables, db
from storage import export as export_files

REPLIES = {"chatgpt": CHATGPT, "google_ai_mode": AI_MODE, "google_ai_overview": OVERVIEW}
TABLES = ("products", "offers", "ads", "places", "search_queries", "product_brands", "ad_brands", "place_brands")


def read(engine):
    return parsers.parse("oxylabs", engine, REPLIES[engine])


# ---- Prices --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("shown,amount,sign", [
    ("€46.70", 46.7, "€"), ("Was €57", 57, "€"), ("£1,187.30", 1187.3, "£"), ("1.187,30 €", 1187.3, "€"),
    ("46,70 €", 46.7, "€"), ("₹1,187", 1187, "₹"), ("CHF 73", 73, "CHF"), ("73 CHF", 73, "CHF"), ("0", 0, None)])
def test_a_price_shown_as_text_is_read(shown, amount, sign):
    """The sign stays as it is shown: "$" could be several currencies."""
    assert common.price(None, shown, None) == (amount, sign)
    assert common.price(None, shown, "CAD") == (amount, "CAD")


@pytest.mark.parametrize("shown", [
    "1.187 €", "€34–€49", "€34 - €49", "From €417", "€34.30/mo", "€1.3M", "73 K", "2 for €34", "€34 £", "-34", "−€34",
    "<€34", "34%", "5 Mio", "1.2 bn", "1.2万", "99¢", "1½", "3 for", "3x", "34g", "5 off", "34 kr", "€" + "9" * 400,
    "Free", "", " ", None, 5j, ["€34"], {"€": 34}])
def test_a_price_that_cannot_be_read_is_none(shown):
    assert common.price(None, shown, None) == (None, None)


def test_the_number_the_reply_gives_comes_first():
    assert common.price(1187.3, "€1,188", "EUR") == (1187.3, "EUR")
    for odd in (True, float("nan"), float("inf"), -1, "x", 10 ** 400):
        assert common.price(odd, "€34", "EUR") == (34, "EUR")


def test_a_count_is_whole_and_fits_its_column():
    assert common.count("1,427") == common.count("1427") == common.count(1427.0) == 1427
    assert common.count(2 ** 31 - 1) == 2 ** 31 - 1
    for odd in (4.5, "4.5", "34.00", "34,00", "1.427", "1,47", "€34", "1.3K", "34 reviews",
                "-34", 2 ** 31, 10 ** 400, "9" * 400, True):
        assert common.count(odd) is None


@pytest.mark.parametrize("url,shown,link,site", [
    ("https://tours.example/a", None, "https://tours.example/a", None),
    ("/aclk?ai=t", "https://www.shop.example › seeds", "https://www.google.com/aclk?ai=t", "shop.example"),
    ("/goto?url=t", "www.shop.example › seeds", "https://www.google.com/goto?url=t", "shop.example"),
    (ACLK, "shop.example", ACLK, "shop.example"), (ACLK, "The Shop", ACLK, None), (ACLK, "https://[shop", ACLK, None),
    (None, {"x": 1}, None, None)])
def test_an_ads_link_stays_and_its_site_is_the_one_shown(url, shown, link, site):
    assert common.ad_link(url, shown) == (link, site)


# ---- Reading a reply -----------------------------------------------------------------------------------------------

def test_chatgpt_products_and_their_offers():
    box, mix, herbs, bulbs = read("chatgpt").products
    assert (box.name, box.placement, box.rating, box.reviews, box.badge) == (
        "Orchard Hall Seed Box", "answer", 3.7, 2718, "Gardener's choice")
    assert box.offers == [Offer("Orchard Hall", 23.4, None, "EUR", SHOP),
                          Offer("Ellerton Supplies", 1187.3, None, "EUR", "https://supplies.example/seeds?variant=2")]
    assert mix.offers == [Offer("Potting Shed", 11.7, None, "EUR", SHOP)] and mix.rating is None
    assert herbs.offers == [Offer(None, 13.35, None, "EUR", None)]   # a price and no merchant
    assert bulbs == Product("Rosewood Gardens Bulbs", "answer")


def test_chatgpt_ads_places_and_queries():
    out = read("chatgpt")
    assert [(a.placement, a.kind, a.advertiser, a.title, a.price, a.price_before, a.currency) for a in out.ads] == [
        ("answer", "product", "Potting Shed", "The Cliffside Trowel", 41.9, 57.6, "EUR"),
        ("answer", "text", "Orchard Hall", "Walk the orchard at dusk", None, None, None),
        ("answer", None, "Valdoria Tours", "Every garden of Ellerton", None, None, None)]
    garden, view = out.places
    assert (garden.name, garden.category, garden.rating, garden.reviews, garden.price, garden.address) == (
        "Rosewood Gardens", "Garden", 3.6, 6173, "€€", "1 Rose Walk, Ellerton")
    assert garden.website.startswith("http://www.rosewoodgardens.com/")
    assert garden.url == "https://listings.example/rosewood"
    assert (view.name, view.rating, view.website) == ("Old Mill Viewpoint", None, None)
    assert out.search_queries == ["best seed boxes Orchard Hall", "gardens near Ellerton"]


def test_ai_mode_products():
    product, = read("google_ai_mode").products
    assert product == Product("Orchard Hall Seed Box", "answer", "Twelve herbs.", 3, 1427,
                              offers=[Offer("Potting Shed", 27.3, 31.8, "EUR", VIEWER)])


def test_ai_mode_ads_have_no_site():
    """Their links are Google's, and an advertiser's name is a name: "Shed.example" could as well be "Node.js"."""
    assert read("google_ai_mode").ads == [
        Ad("answer", "text", "Valdoria Tours", "Orchard Hall Tickets", "Book today.", url=ACLK),
        Ad("answer", "text", "Shed.example", "Garden seeds", "Sown by hand.", url=ACLK)]


def test_an_old_price_can_be_there_in_one_form_only():
    for field, value in (("price_old", 31.8), ("price_old_str", "€31.80")):
        raw = copy.deepcopy(AI_MODE)
        card = raw["results"][0]["json"]["products"]["items"][0]
        del card["price_old"], card["price_old_str"]
        card[field] = value
        assert parsers.parse("oxylabs", "google_ai_mode", raw).products[0].offers[0].price_before == 31.8
    for field, value in (("price_strikethrough", 57.6), ("price_strikethrough_str", "€57.60")):
        raw = copy.deepcopy(CHATGPT)
        card = raw["results"][0]["json"]["ads"][0]
        del card["price_strikethrough"], card["price_strikethrough_str"]
        card[field] = value
        assert parsers.parse("oxylabs", "chatgpt", raw).ads[0].price_before == 57.6


def test_ai_mode_places():
    garden, pond = read("google_ai_mode").places
    assert garden == Place("Hidden Garden", "answer", "Garden", 3.3, 859, "€310–640", "2 Mill Lane, Ellerton",
                           "https://hiddengarden.com/visit?utm_source=gmb", None)
    assert pond == Place("Mill Pond", "answer", address="Ellerton")


def test_what_google_shows_around_an_ai_overview():
    out = read("google_ai_overview")
    assert {x.placement for x in out.products + out.ads} == {"results_page"}
    seeds, bulbs, herbs = out.products   # two carousels, one order
    assert (seeds.rating, seeds.reviews) == (3.8, 653)
    assert seeds.offers == [Offer("Potting Shed", 1187.3, 1342.6, "EUR", VIEWER)]
    assert bulbs.offers[0].price_before is None   # a usual price is no earlier one
    assert herbs.offers == [Offer("Ellerton Supplies", 9.65, None, "EUR", "https://www.google.com/goto?url=token")]
    assert [(a.kind, a.advertiser, a.title, a.url) for a in out.ads] == [
        ("text", None, "Orchard Hall | Official site", "https://www.orchardhall.com/"),
        ("text", None, "Seeds", "https://www.google.com/goto?url=token")]
    assert [a.site for a in out.ads] == ["orchardhall.com", "potting-shed.example"]


def test_a_results_page_without_an_ai_overview_keeps_its_products_and_ads():
    raw = copy.deepcopy(OVERVIEW)
    del raw["results"][0]["json"]["results"]["ai_overviews"]
    out = parsers.parse("oxylabs", "google_ai_overview", raw)
    assert not out.has_answer and len(out.products) == 3 and len(out.ads) == 2


ODD = (None, "", "x", 7, True, [], {}, [None], ["x"], [[]], [{}], {"items": None}, {"items": [{}, 3]}, {"items": "x"})


@pytest.mark.parametrize("odd", ODD, ids=repr)
def test_an_odd_field_never_fails_an_answer(odd):
    """Each field of each card, then each list of cards, in another shape: the rest of the answer is still read."""
    lists = [("chatgpt", ("shopping_products",)), ("chatgpt", ("ads",)), ("chatgpt", ("places", "items")),
             ("chatgpt", ("search_queries",)), ("google_ai_mode", ("products", "items")),
             ("google_ai_mode", ("sponsored_results",)), ("google_ai_mode", ("places", "items")),
             ("google_ai_overview", ("results", "popular_products", 0, "items")),
             ("google_ai_overview", ("results", "paid"))]

    def at(raw, path):
        o = raw["results"][0]["json"]
        for k in path:
            o = o[k]
        return o

    for engine, path in lists:
        whole = at(REPLIES[engine], path)
        variants = [(path[:-1], path[-1])] + ([(path[:-2], path[-2])] if path[-1] == "items" else [])
        if isinstance(whole[0], dict):
            variants += [((*path, 0), field) for field in whole[0]]
        for parent, key in variants:
            raw = copy.deepcopy(REPLIES[engine])
            at(raw, parent)[key] = odd
            out = parsers.parse("oxylabs", engine, raw)
            assert out.answer_md and [x.url for x in out.sources] == [GUIDE], (engine, parent, key)
            store.extraction(out)
            for o in [*out.products, *out.places]:
                assert isinstance(o.name, str) and o.name
            for p in out.products:
                assert all(o.merchant or o.price is not None for o in p.offers)


# ---- Stored --------------------------------------------------------------------------------------------------------

@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    with database(request.param, tmp_path / "t.db") as c:
        collect(c)
        yield c


def collect(c):
    """A run with the three replies, stored as an answer that arrives is."""
    db.seed(c)
    run = c.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES "
                    "('2026-12-22', 'oxylabs', '2026-12-22', 'done') RETURNING id").fetchone()[0]
    prompt = c.execute("SELECT id FROM prompts ORDER BY id LIMIT 1").fetchone()[0]
    for i, engine in enumerate(REPLIES, 1):
        c.execute("INSERT INTO responses (id, run_id, prompt_id, engine, location, status) "
                  "VALUES (?, ?, ?, ?, 'US', 'pending')", (i, run, prompt, engine))
    c.commit()
    for i, (engine, raw) in enumerate(REPLIES.items(), 1):
        runs.store_result(c, i, engine, "oxylabs", raw, load_brands(c))
    assert {r[0] for r in c.execute("SELECT status FROM responses")} == {"done"}


def rows(con, sql, *params):
    return [tuple(r) for r in con.execute(sql, params).fetchall()]


def everything(con, tables=TABLES):
    return {t: sorted(rows(con, f"SELECT * FROM {t}"), key=repr) for t in tables}


def named(con, item):
    return {tuple(r) for r in con.execute(
        f"SELECT b.name, x.{'title' if item == 'ad' else 'name'} FROM {item}_brands j "
        f"JOIN brands b ON b.id = j.brand_id JOIN {item}s x ON x.id = j.{item}_id")}


def test_everything_is_stored_once_with_its_place(con):
    assert rows(con, "SELECT response_id, placement, position, name FROM products ORDER BY 1, 3") == [
        (1, "answer", 1, "Orchard Hall Seed Box"), (1, "answer", 2, "Meadow Mix"), (1, "answer", 3, "Herb Set"),
        (1, "answer", 4, "Rosewood Gardens Bulbs"), (2, "answer", 1, "Orchard Hall Seed Box"),
        (3, "results_page", 1, "Seed Box"), (3, "results_page", 2, "Bulb Box"), (3, "results_page", 3, "Herb Set")]
    assert rows(con, "SELECT p.response_id, p.position, o.position, o.merchant, o.price, o.price_before, o.currency, "
                     "o.domain FROM offers o JOIN products p ON p.id = o.product_id ORDER BY 1, 2, 3") == [
        (1, 1, 1, "Orchard Hall", 23.4, None, "EUR", "potting-shed.example"),
        (1, 1, 2, "Ellerton Supplies", 1187.3, None, "EUR", "supplies.example"),
        (1, 2, 1, "Potting Shed", 11.7, None, "EUR", "potting-shed.example"), (1, 3, 1, None, 13.35, None, "EUR", None),
        (2, 1, 1, "Potting Shed", 27.3, 31.8, "EUR", None),   # Google's viewer is no shop
        (3, 1, 1, "Potting Shed", 1187.3, 1342.6, "EUR", None), (3, 2, 1, "Potting Shed", 46.7, None, "EUR", None),
        (3, 3, 1, "Ellerton Supplies", 9.65, None, "EUR", None)]
    assert rows(con, "SELECT DISTINCT url_key FROM offers WHERE domain = 'potting-shed.example'") == [
        ("https://potting-shed.example/seeds",)]
    assert rows(con, "SELECT COUNT(*) FROM offers WHERE domain IS NULL AND url_key IS NOT NULL") == [(0,)]
    assert rows(con, "SELECT response_id, placement, position, kind, domain FROM ads ORDER BY 1, 3") == [
        (1, "answer", 1, "product", "potting-shed.example"), (1, "answer", 2, "text", "orchardhall.com"),
        (1, "answer", 3, None, "tours.example"), (2, "answer", 1, "text", None),   # Google's redirect is no site
        (2, "answer", 2, "text", None), (3, "results_page", 1, "text", "orchardhall.com"),
        (3, "results_page", 2, "text", "potting-shed.example")]
    # The site an ad shows is its domain; the redirect it links to is no page's key.
    assert rows(con, "SELECT url, url_key FROM ads WHERE response_id = 3 AND position = 2") == [
        ("https://www.google.com/goto?url=token", None)]
    # A place's site is its own, never the listing's.
    assert rows(con, "SELECT response_id, position, name, url_key, domain, url FROM places ORDER BY 1, 2") == [
        (1, 1, "Rosewood Gardens", "https://rosewoodgardens.com/visit", "rosewoodgardens.com",
         "https://listings.example/rosewood"),
        (1, 2, "Old Mill Viewpoint", None, None, "https://listings.example/mill"),
        (2, 1, "Hidden Garden", "https://hiddengarden.com/visit", "hiddengarden.com", None),
        (2, 2, "Mill Pond", None, None, None)]
    assert rows(con, "SELECT response_id, position, text FROM search_queries ORDER BY 2") == [
        (1, 1, "best seed boxes Orchard Hall"), (1, 2, "gardens near Ellerton")]


def test_products_ads_and_places_are_no_mention_and_no_source(con):
    """The answer's text names no brand and cites one page: what is around it adds nothing to either."""
    assert named(con, "product") and named(con, "ad") and named(con, "place")
    assert rows(con, "SELECT COUNT(*) FROM mentions") == [(0,)]
    assert rows(con, "SELECT s.response_id, p.url_key, s.role FROM sources s JOIN pages p ON p.id = s.page_id "
                     "ORDER BY 1") == [(i, GUIDE, "cited") for i in (1, 2, 3)]
    assert rows(con, "SELECT url_key FROM pages") == [(GUIDE,)]   # nothing of theirs is ever fetched
    analysis.rebuild(con)
    assert rows(con, "SELECT COUNT(*) FROM mentions") == [(0,)]
    assert rows(con, "SELECT DISTINCT n_brands, n_cited_domains, cited_ours FROM answer_facts") == [(0, 1, 0)]


@pytest.mark.parametrize("kind", ["shopping_products", "ads", "places"])
def test_a_page_the_text_also_cites_is_a_source_for_that_alone(con, kind):
    """The cited page is also the product's shop, the ad's page or the place's site: one source, cited as before."""
    raw = copy.deepcopy(CHATGPT)
    cards = raw["results"][0]["json"][kind]
    card = (cards["items"] if kind == "places" else cards)[0]
    card["website" if kind == "places" else "url"] = GUIDE
    before = rows(con, "SELECT * FROM sources WHERE response_id = 1")
    store.extract(con, 1, "chatgpt", "oxylabs", raw)
    assert rows(con, "SELECT * FROM sources WHERE response_id = 1") == before


def test_their_sites_get_the_same_labels_as_any_other(con):
    types = dict(rows(con, "SELECT domain, type FROM domains"))
    assert types["orchardhall.com"] == types["rosewoodgardens.com"] == "official"
    assert types["potting-shed.example"] == types["supplies.example"] == types["tours.example"] == "unclassified"
    before = rows(con, "SELECT domain, type, brand_id FROM domains ORDER BY 1")
    con.execute("DELETE FROM domains")
    domains.sync(con)
    assert rows(con, "SELECT domain, type, brand_id FROM domains ORDER BY 1") == before


def test_a_card_with_an_unreadable_url_is_stored_without_its_page(con):
    raw = copy.deepcopy(CHATGPT)
    j = raw["results"][0]["json"]
    bad = "https://shop.example:x/a"
    j["shopping_products"][1]["url"] = j["ads"][0]["url"] = j["places"]["items"][0]["website"] = bad
    j["places"]["items"][0]["rating_count"] = 10 ** 400
    store.extract(con, 1, "chatgpt", "oxylabs", raw)
    for sql in ("offers WHERE merchant = 'Potting Shed' AND url LIKE '%:x/a'",
                "ads WHERE position = 1 AND response_id = 1", "places WHERE position = 1 AND response_id = 1"):
        assert rows(con, f"SELECT url_key, domain FROM {sql}") == [(None, None)]
    assert rows(con, "SELECT reviews FROM places WHERE position = 1 AND response_id = 1") == [(None,)]


def test_a_re_extraction_keeps_the_ids(con):
    before = everything(con)
    con.execute("UPDATE responses SET extractor_version = 'old', extracted_hash = 'other'")
    assert store.extract_all(con)["changed"] == 3
    assert everything(con) == before


def test_a_parser_change_updates_in_place_and_drops_what_is_gone(con):
    ids = dict(rows(con, "SELECT position, id FROM products WHERE response_id = 1"))
    raw = copy.deepcopy(CHATGPT)
    j = raw["results"][0]["json"]
    del j["shopping_products"][1:], j["shopping_products"][0]["offers"][1]
    j["shopping_products"][0]["title"] = "Cliffside Seed Box"
    del j["ads"], j["places"], j["search_queries"]
    store.extract(con, 1, "chatgpt", "oxylabs", raw)
    mentions.object_brands(con, [1])
    assert rows(con, "SELECT id, name FROM products WHERE response_id = 1") == [(ids[1], "Cliffside Seed Box")]
    assert rows(con, "SELECT COUNT(*) FROM offers WHERE product_id = ?", ids[1]) == [(1,)]
    for t in ("ads", "places", "search_queries"):
        assert rows(con, f"SELECT COUNT(*) FROM {t} WHERE response_id = 1") == [(0,)]
    assert named(con, "product") == {("Cliffside", "Cliffside Seed Box"), ("Orchard Hall", "Orchard Hall Seed Box")}


def test_brands_are_matched_as_in_an_answer(con):
    """A product's name; an ad's advertiser or title, each on its own; a place's name. Same patterns and exclusions."""
    assert named(con, "product") == {("Orchard Hall", "Orchard Hall Seed Box"),
                                     ("Rosewood Gardens", "Rosewood Gardens Bulbs")}
    assert named(con, "ad") == {("Cliffside", "The Cliffside Trowel"), ("Orchard Hall", "Walk the orchard at dusk"),
                                ("Orchard Hall", "Orchard Hall | Official site"),
                                ("Orchard Hall", "Orchard Hall Tickets")}
    assert named(con, "place") == {("Rosewood Gardens", "Rosewood Gardens"), ("Hidden Garden", "Hidden Garden")}
    con.execute("UPDATE products SET name = 'Orchard Hall Cider'")            # excluded by the brand's pattern
    con.execute("UPDATE ads SET advertiser = 'Orchard', title = 'Hall seeds'")   # a name across two fields is none
    mentions.object_brands(con)
    assert not named(con, "product") and not named(con, "ad")


def test_brands_are_matched_again_when_they_change(con):
    analysis.apply_config(con)
    before = everything(con, ("product_brands", "ad_brands", "place_brands"))
    config_tables.save_brand(con, "Tester", "Potting Shed", "competitor", ["potting shed"])
    assert analysis.config_changed(con)
    analysis.apply_config(con)
    assert ("Potting Shed", "The Cliffside Trowel") in named(con, "ad")
    config_tables.delete_brand(con, "Tester", "Potting Shed")
    assert everything(con, tuple(before)) == before


def test_the_command_matches_brands_again(tmp_path, monkeypatch, con):
    """python src/rebuild.py mentions: also the brands of products, ads and places."""
    if not isinstance(con, db.PgConnection):
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    tables = ("product_brands", "ad_brands", "place_brands")
    before = everything(con, tables)
    for table in tables:
        con.execute(f"DELETE FROM {table}")
    con.commit()
    monkeypatch.setattr("sys.argv", ["rebuild.py", "mentions"])
    rebuild.main()
    assert everything(con, tables) == before


def test_deleting_answers_deletes_what_hangs_off_them(con):
    con.execute("DELETE FROM responses")
    con.execute("DELETE FROM runs")
    assert not any(everything(con).values())


def test_new_url_rules_reach_their_keys(con):
    for table in ("offers", "ads", "places"):
        con.execute(f"UPDATE {table} SET url_key = 'old' WHERE url_key IS NOT NULL")
    before = rows(con, "SELECT COUNT(*) FROM offers WHERE url_key IS NULL")
    assert dict(store.remap_pages(con)) == {"offers re-keyed": 3, "ads re-keyed": 4, "places re-keyed": 2}
    assert rows(con, "SELECT url_key FROM places WHERE response_id = 1 AND position = 1") == [
        ("https://rosewoodgardens.com/visit",)]
    assert rows(con, "SELECT COUNT(*) FROM offers WHERE url_key IS NULL") == before
    assert store.remap_pages(con) == {}


# ---- Coverage ------------------------------------------------------------------------------------------------------

def coverage(con):
    return sorted(rows(con, "SELECT provider, engine, object, since FROM coverage"), key=repr)


def test_coverage_says_what_the_parsers_declare(con, monkeypatch):
    derived.rebuild(con)
    assert coverage(con) == sorted(declared(), key=repr)
    assert ("brightdata", "chatgpt", "cited", None) in coverage(con)
    assert {c[2] for c in coverage(con) if c[0] == "brightdata"} <= {"cited", "listed", "organic"}
    # A declaration changed in a deploy, with no parser's version: the next tick writes it.
    monkeypatch.setitem(oxylabs.COVERS, "gemini", {"cited": "2026-11-11", "ads": "2027-01-05"})
    assert derived.due(con)
    derived.rebuild(con)
    assert not derived.due(con) and coverage(con) == sorted(declared(), key=repr)
    assert [c[2] for c in coverage(con) if c[1] == "gemini" and c[0] == "oxylabs"] == ["ads", "cited"]


# ---- Copies --------------------------------------------------------------------------------------------------------

def test_an_export_restores_and_replays_with_everything(tmp_path, monkeypatch, con):
    """From either database: the export holds every row; restored or replayed, they are the same again. The replayed
    answers are extracted although today's parsers, which made the export, find nothing changed in them."""
    if not isinstance(con, db.PgConnection):
        monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    store.write_coverage(con)
    con.commit()
    expected = everything(con, (*TABLES, "coverage", "sources", "quotes"))
    assert all(expected.values())
    path = tmp_path / "export.zip"
    path.write_bytes(export_files.build_export())
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    for load, name in ((export.restore, "restored.db"), (export.replay, "replayed.db")):
        monkeypatch.setattr(config, "DB_PATH", tmp_path / name)
        load(path)
        with sqlite3.connect(tmp_path / name) as out:
            got = everything(out, tuple(expected))
            assert {t: len(v) for t, v in got.items()} == {t: len(v) for t, v in expected.items()}
            if load is export.restore:
                assert got == expected


@needs_postgres
def test_everything_copies_into_postgres(tmp_path):
    with postgres(), db.connect(tmp_path / "t.db") as src:
        collect(src)
        dst = db.connect()
        db.copy(src, dst)
        assert everything(dst) == everything(src)
        dst.close()


def test_a_reply_that_fails_leaves_the_others(con, monkeypatch):
    con.execute("UPDATE responses SET extractor_version = 'old'")
    con.execute("UPDATE responses SET raw_json = ? WHERE id = 2", (gzip.compress(json.dumps([]).encode()),))
    parse = parsers.parse
    monkeypatch.setattr(parsers, "parse", lambda p, e, raw: 1 / 0 if raw == [] else parse(p, e, raw))
    counts = store.extract_all(con)
    assert counts["failed"] == 1 and counts["unchanged"] == 2
