"""Whose a site and a page are, where labels and addresses disagree: a subdomain labelled apart from its parent, a label
that moves, a page cited through an address on another's site. On the data of test_perspective.py, built anew for each
test. Run with: DATABASE_URL= .venv/bin/pytest"""
import builders
import pytest
from conftest import DATABASES, database
from test_perspective import F, HALL, RIVER, build, by

from analysis import light
from dashboard.queries import actions as qact
from dashboard.queries import evidence as ev
from dashboard.queries import frame
from dashboard.queries import metrics as m
from dashboard.queries import sources as qs
from storage import config_tables, db, false_matches

CABINS, SHOP, OPEN = "cabins.orchardhall.com", "shop.orchardhall.com", "open.orchardhall.com"


@pytest.fixture(params=DATABASES)
def fresh(request, tmp_path):
    """Data a test may change. In a module of its own: a worker has one Postgres database, which `con` there holds."""
    c = build(tmp_path / "t.db")
    if request.param == "sqlite":
        yield c
        c.close()
        return
    with database("postgres", None) as pg:
        db.copy(c, pg)
        c.close()
        yield pg


def label(con, domain, type_, brand):
    con.execute("INSERT INTO domain_labels (domain, type, brand_id) VALUES (?, ?, (SELECT id FROM brands "
                "WHERE name = ?))", (domain, type_, brand))


def add_page(con, url, text=None, main=None, links=()):
    return builders.page(con, url, text, links, alias_of=main, status="alias" if main else "ok")


@pytest.mark.parametrize("cited", [False, True])   # the subdomains only linked to, or classified too
def test_a_subdomain_with_a_label_of_its_own_is_not_its_parents(fresh, cited):
    con = fresh
    label(con, CABINS, "official", RIVER)
    label(con, SHOP, "reseller", HALL)
    linked = [CABINS, SHOP, OPEN, "orchardhall.com"]
    page = add_page(con, "new.example/a", "# New", links=[f"https://{d}/z" for d in linked])
    if cited:
        for d in linked:
            builders.source(con, 3, add_page(con, f"{d}/z"))
    builders.light_again(con)

    def links(brand):
        return {x["url"].split("/")[2] for x in qs.page(con, by(con, brand), page)["context"]["links_to_us"]}
    assert links(None) == {CABINS, OPEN, "orchardhall.com"}
    assert links(HALL) == {OPEN, "orchardhall.com"} and links(RIVER) == {CABINS}
    if cited:
        for brand in (None, HALL, RIVER):
            owners = qs.top_domains(con, by(con, brand)).set_index("domain")["owner"]
            assert {d for d in linked if owners[d] == "ours"} == links(brand)


def test_a_moved_label_is_read_at_once_for_a_link_and_by_new_answers(fresh):
    """A page's link to a site is of today; the sites of past answers are what they were."""
    site = "rivercabins.example"
    before = {b: qs.top_domains(fresh, by(fresh, b)).set_index("domain")["owner"][site] for b in (HALL, RIVER)}
    config_tables.save_label(fresh, "test", site, "official", HALL)
    assert m.our_sites(fresh, by(fresh, HALL), [site]) == {site} and not m.our_sites(fresh, by(fresh, RIVER), [site])
    after = {b: qs.top_domains(fresh, by(fresh, b)).set_index("domain")["owner"][site] for b in (HALL, RIVER)}
    assert after == before == {HALL: m.OUR_OTHER_BRANDS, RIVER: "ours"}
    builders.light_again(fresh)
    assert qs.top_domains(fresh, by(fresh, HALL)).set_index("domain")["owner"][site] == "ours"


@pytest.mark.parametrize("brand", [None, HALL, RIVER])
def test_a_page_has_the_site_the_view_gives_it(fresh, brand):
    """metrics.page_sites() states them for a page's main address: the same as the view's for those cited there."""
    con = fresh
    label(con, "nobrand.example", "official", None)
    for url in ("nobrand.example/a", "rosewoodgardens.com/a", "odd.example/a", "town.gov/a"):
        builders.source(con, 3, add_page(con, url))
    builders.light_again(con)
    con.execute("UPDATE answer_sites SET site_type = 'bygone', site_role = NULL WHERE domain = 'odd.example'")
    f = by(con, brand)
    cols = ["domain", "domain_role", "domain_brand", "brand_kind", "owner", "type_group", "page_type", "text_id"]
    sql, params = m.base_sql(f, 0)
    view = frame(con, "SELECT DISTINCT d.page_id, d.domain, d.domain_role, d.domain_brand, d.brand_kind, d.owner, "
                      "d.type_group, d.page_type, d.text_id FROM source_details d JOIN pages p ON p.id = d.page_id "
                      "WHERE p.alias_of IS NULL AND d.role = 'cited' "
                      f"AND d.answer_id IN (SELECT answer_id FROM ({sql}) b)", params)
    view["owner"] = m.site_owner(f, view["owner"], view["domain_brand"])

    def by_page(df):
        return df.astype(object).where(df.notna(), None).set_index("page_id")[cols].to_dict("index")
    sites = by_page(m.page_sites(con, f))
    assert by_page(view).items() <= sites.items() and len(view) >= 6
    got = {s["domain"]: (s["owner"], s["domain_role"]) for s in sites.values()}
    assert got["rosewoodgardens.com"] == ("competitor", "official")
    assert got["nobrand.example"] == ("third_party", "official")
    assert got["odd.example"][0] == got["town.gov"][0] == "third_party"


def test_a_page_action_goes_by_the_main_address(fresh):
    """Pages cited only through other addresses: one of Orchard Hall's (a sister's old address, a short link), a third
    party's (Orchard Hall's old address) and a competitor's (a short link)."""
    con = fresh
    main = add_page(con, "orchardhall.com/cabins", "# Cabins\n\nRosewood Gardens.")
    old, short = add_page(con, "rivercabins.example/old", main=main), add_page(con, "short.example/1", main=main)
    other = add_page(con, "mill.example/new", "# Mill\n\nRosewood Gardens.")
    moved = add_page(con, "orchardhall.eu/mill", main=other)
    rival = add_page(con, "rosewoodgardens.com/a", "# Roses\n\nRosewood Gardens.")
    for r in (3, 4):   # they name Rosewood Gardens first
        builders.source(con, r, add_page(con, f"short.example/r{r}", main=rival))
    for r in (3, 7):
        builders.source(con, r, old)
    for r in (3, 4, 7):
        builders.source(con, r, short)
        builders.source(con, r, moved)
    builders.light_again(con)

    def fired(brand, page):
        df = qact.actions(con, by(con, brand))
        df = df[df["page_id"] == page]
        return {(a.rule, a.title, a.domain, a.url, a.answers) for a in df.itertuples()}
    ours = ("strengthen_page", "Strengthen https://orchardhall.com/cabins", "orchardhall.com",
            "https://orchardhall.com/cabins", 3)
    theirs = ("get_onto_page", "Get onto mill.example", "mill.example", "https://mill.example/new", 3)
    assert fired(None, main) == fired(HALL, main) == {ours} and fired(RIVER, main) == set()   # a sister's page
    for brand in (None, HALL, RIVER):
        assert fired(brand, other) == {theirs}
        assert {(rule, domain) for rule, _, domain, _, _ in fired(brand, rival)} == \
            {("displace_competitor", "rosewoodgardens.com")}
        top = qs.top_pages(con, by(con, brand)).set_index("page_id")
        assert (top.loc[main, "answers"], top.loc[other, "answers"]) == (3, 3)


def test_the_source_to_own_goes_by_the_site_as_cited(fresh):
    """R8 and R9 name Orchard Hall. They cite its page through a short link, no site of ours: the rule fires, as the
    domain citation rate says, and the page, cited on Gemini too, is the one to improve."""
    con = fresh
    main = add_page(con, "orchardhall.com/cabins", "# Cabins\n\nRosewood Gardens.")
    short = add_page(con, "short.example/1", main=main)
    con.execute("UPDATE replies SET engine = 'gemini' WHERE answer_id = 9")
    con.execute("DELETE FROM sources WHERE answer_id IN (8, 9)")
    builders.source(con, 8, short)
    builders.source(con, 9, short)
    config_tables.set_setting(con, "Tester", "actions", {"min_answers": 1})
    builders.light_again(con)
    f = by(con, HALL)
    df = qact.actions(con, f)
    own = df[(df["rule"] == "own_the_source") & (df["number"] == 4)].set_index("engine")
    assert set(own.index) == {"chatgpt", "gemini"} and set(own["type"]) == {"refresh"}
    assert all("https://orchardhall.com/cabins" in d for d in own["detail"])
    assert ev.citations(con, f, "ours").query("number == 4").empty


def test_the_text_of_a_named_brand_is_the_one_counted(fresh):
    """R1 names Orchard Hall, then River Cabins; its Orchard Hall is confirmed a false match."""
    con = fresh
    con.execute("UPDATE mentions SET snippet = 'of ' || (SELECT name FROM brands b WHERE b.id = brand_id)")
    false_matches.confirm(con, "test", "answer", 1, "Orchard Hall")

    def said(f, brand, condition="named"):
        return ev.brand_answers(con, f, brand, condition).set_index("answer_id")["snippet"].to_dict()
    assert said(F, m.US)[1] == "of River Cabins" and said(F, m.US)[8] == "of Orchard Hall"
    assert said(by(con, HALL), HALL) == {8: "of Orchard Hall", 9: "of Orchard Hall"}
    assert said(by(con, HALL), HALL, "not_named")[1] == ""
