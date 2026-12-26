"""Domain types and owners (analysis/domains.py): the CSV, its matching, the rules, the sync.
Run with:  DATABASE_URL= .venv/bin/pytest"""
import pytest

import config
from analysis import domains
from storage import config_tables
from common.urls import in_domains, most_specific
from storage import db

BRANDS = list(config.BRANDS)


@pytest.fixture(scope="module")
def labels():
    return config_tables.read_labels_file()


def write_csv(tmp_path, *rows):
    p = tmp_path / "d.csv"
    p.write_text("domain,type,brand,source,note\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
    return p


# ---- The labels file ----------------------------------------------------------------------------------------------

def test_the_csv_loads_and_names_only_tracked_brands(labels):
    assert labels["orchardhall.com"] == ("official", "Orchard Hall")
    assert labels["glassdome.eu"] == ("official", "Ashby Botanic Park")
    assert {b for _, b in labels.values() if b} <= set(config.BRANDS)
    assert {t for t, _ in labels.values()} <= set(config_tables.label_types())


@pytest.mark.parametrize("row, error", [
    ("a.eu,shop,,hand,", "unknown type 'shop'"),
    ("a.eu,official,Nope Gardens,hand,", "'Nope Gardens' is not a tracked brand"),
    ("a.eu,review,Rosewood Gardens,hand,", "a brand only goes with official or reseller"),
])
def test_a_bad_row_fails_with_its_line(tmp_path, row, error):
    p = write_csv(tmp_path, "b.eu,forum,,hand,", row)
    with pytest.raises(ValueError, match=f"line 3: .*{error}"):
        config_tables.read_labels_file(p)


def test_a_domain_listed_twice_fails(tmp_path):
    with pytest.raises(ValueError, match="line 3: a.eu is listed twice"):
        config_tables.read_labels_file(write_csv(tmp_path, "a.eu,forum,,hand,", "A.eu,review,,hand,"))


# ---- Matching and rules -------------------------------------------------------------------------------------------

def test_in_domains():
    assert in_domains("support.orchardhall.com", ["orchardhall.com"])
    assert in_domains("orchardhall.com", ["orchardhall.com"])
    assert not in_domains("notorchardhall.com", ["orchardhall.com"])


def test_the_most_specific_name_speaks_for_a_domain():
    names = ["orchardhall.com", "cabins.orchardhall.com", "s.com"]
    assert most_specific("a.cabins.orchardhall.com", names) == "cabins.orchardhall.com"
    assert most_specific("shop.orchardhall.com", names) == "orchardhall.com" and most_specific("x.example", names) is None


def test_a_row_covers_its_subdomains(labels):
    assert domains.classify("support.orchardhall.com", labels, BRANDS) == ("official", "Orchard Hall", "csv")
    assert domains.classify("en.wikipedia.org", labels, BRANDS) == ("institution", None, "csv")
    assert domains.classify("pubmed.ncbi.nlm.nih.gov", labels, BRANDS)[0] == "institution"


def test_the_most_specific_row_wins():
    labels = {"michelin.com": ("other", None), "guide.michelin.com": ("editorial", None)}
    assert domains.classify("guide.michelin.com", labels, BRANDS)[0] == "editorial"
    assert domains.classify("fr.guide.michelin.com", labels, BRANDS)[0] == "editorial"
    assert domains.classify("tyres.michelin.com", labels, BRANDS)[0] == "other"


@pytest.mark.parametrize("domain", ["fda.gov", "floridakeys.noaa.gov", "law.cornell.edu", "hants.gov.uk",
                                    "safetravel.govt.nz", "ox.ac.uk", "coe.int"])
def test_government_and_education_suffixes_are_institutions(domain):
    assert domains.classify(domain, {}, BRANDS) == ("institution", None, "rule:institution")


@pytest.mark.parametrize("domain", ["gov.example.com", "education.eu", "acme.uk"])
def test_not_institutions(domain):
    assert domains.classify(domain, {}, BRANDS)[0] == "unclassified"


@pytest.mark.parametrize("domain, brand", [
    ("orchardhallvaldoriatours.com", "Orchard Hall"),
    ("silvercircleorchardhall.com", "Orchard Hall"),
    ("rosewoodgardensfromellerton.com", "Rosewood Gardens"),
    ("rosewood-gardens-tickets.com", "Rosewood Gardens"),
    ("oak-pavilion.eu", "Oak Pavilion"),
])
def test_lookalikes_of_a_brand_name_are_resellers(labels, domain, brand):
    assert domains.classify(domain, labels, BRANDS) == ("reseller", brand, "rule:lookalike")


def test_a_brand_listed_in_the_csv_is_not_a_lookalike(labels):
    assert domains.classify("rosewoodgardens.com", labels, BRANDS) == ("official", "Rosewood Gardens", "csv")
    assert domains.classify("ridgewayarboretum.com", labels, BRANDS) == ("official", "Ridgeway Arboretum", "csv")


def test_short_brand_names_are_not_matched():
    assert domains.classify("oakrentals.eu", {}, ["Oak"])[0] == "unclassified"
    assert domains.classify("verdiashop.eu", {}, ["Verdia"])[:2] == ("reseller", "Verdia")   # 6 letters: matched


def test_the_longest_brand_name_wins():
    assert domains.classify("thegatehouseorchardhall.com", {}, ["Orchard Hall", "The Gatehouse Orchard Hall"])[1] \
        == "The Gatehouse Orchard Hall"


def test_an_unknown_domain_is_unclassified(labels):
    assert domains.classify("travelblog.example", labels, BRANDS) == ("unclassified", None, None)


def test_fold():
    assert domains.fold("Ashby Botanic Park") == "ashbybotanicpark"
    assert domains.fold("Rökkurböð") == "rokkurbod"
    assert domains.fold("Ridgeway Arboretum") == "ridgewayarboretum"


@pytest.mark.parametrize("type_, kind, owner", [
    ("official", "own", "ours"), ("official", "own_property", "ours"), ("official", "competitor", "competitor"),
    ("official", None, "third_party"), ("reseller", "own", "third_party"), ("review", None, "third_party"),
    ("unclassified", None, "third_party"),
])
def test_owner(type_, kind, owner):
    assert domains.owner(type_, kind) == owner


# ---- Sync into the database ---------------------------------------------------------------------------------------

@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    for d in ("orchardhall.com", "support.orchardhall.com", "rosewoodgardensfromellerton.com", "travelblog.example"):
        c.execute("INSERT INTO pages (url_key, url, domain, first_seen) VALUES (?,?,?,'2026-11-10')",
                  (f"https://{d}/", f"https://{d}/", d))
    c.execute("INSERT INTO domains (domain, route, blocked_count) VALUES ('travelblog.example', 'oxylabs', 2)")
    c.commit()
    yield c
    c.close()


def rows(con):
    return {r["domain"]: (r["type"], r["brand"], r["type_source"]) for r in con.execute(
        "SELECT d.domain, d.type, b.name AS brand, d.type_source FROM domains d LEFT JOIN brands b ON b.id = d.brand_id")}


def test_sync_classifies_every_known_domain_and_keeps_the_scrapers_columns(con):
    assert domains.sync(con) == 4
    assert rows(con) == {
        "orchardhall.com": ("official", "Orchard Hall", "csv"),
        "support.orchardhall.com": ("official", "Orchard Hall", "csv"),
        "rosewoodgardensfromellerton.com": ("reseller", "Rosewood Gardens", "rule:lookalike"),
        "travelblog.example": ("unclassified", None, None),
    }
    assert tuple(con.execute("SELECT route, blocked_count FROM domains WHERE domain = 'travelblog.example'")
                 .fetchone()) == ("oxylabs", 2)
    before = rows(con)
    domains.sync(con)
    assert rows(con) == before


def test_sync_of_some_domains_only(con):
    assert domains.sync(con, ["orchardhall.com", ""]) == 1
    assert set(rows(con)) == {"orchardhall.com", "travelblog.example"}


def test_unclassified_worklist_ranks_by_answers(con):
    run = con.execute("INSERT INTO runs (run_date, provider, started_at, status) VALUES "
                      "('2026-11-10', 'oxylabs', '2026-11-10T00:00:00+00:00', 'done') RETURNING id").fetchone()[0]
    prompt = con.execute("SELECT id FROM prompts LIMIT 1").fetchone()[0]
    page = con.execute("SELECT id FROM pages WHERE domain = 'travelblog.example'").fetchone()[0]
    for i in (1, 2):
        con.execute("INSERT INTO responses (id, run_id, prompt_id, engine, location, sample_no, status) "
                    "VALUES (?, ?, ?, 'chatgpt', 'US', ?, 'done')", (i, run, prompt, i))
        con.execute("INSERT INTO sources (response_id, role, page_id, rank) VALUES (?, 'cited', ?, 1)",
                    (i, page))
    domains.sync(con)
    assert [tuple(r) for r in domains.unclassified(con)] == [("travelblog.example", 2, 1)]
