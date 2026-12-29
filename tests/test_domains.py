"""Domain types and owners (analysis/domains.py): the CSV, its matching, the rules.
Run with:  .venv/bin/pytest"""
import pytest

from analysis import domains
from common.site_types import Types
from common.urls import in_domains, most_specific
from storage import config_files

BRANDS = list(config_files.read_brands_file())
TYPES = Types(config_files.read_tracking_file()["domain_types"])


@pytest.fixture(scope="module")
def labels():
    return config_files.read_labels_file()


def write_csv(tmp_path, *rows):
    p = tmp_path / "d.csv"
    p.write_text("domain,type,brand,source,note\n" + "".join(r + "\n" for r in rows), encoding="utf-8")
    return p


# ---- The labels file ----------------------------------------------------------------------------------------------

def test_the_csv_loads_and_names_only_tracked_brands(labels):
    assert labels["orchardhall.com"] == ("official", "Orchard Hall")
    assert labels["glassdome.eu"] == ("official", "Ashby Botanic Park")
    assert {b for _, b in labels.values() if b} <= set(BRANDS)
    assert {t for t, _ in labels.values()} <= set(TYPES.of_labels())


@pytest.mark.parametrize("row, error", [
    ("a.eu,shop,,hand,", "unknown type 'shop'"),
    ("a.eu,official,Nope Gardens,hand,", "'Nope Gardens' is not a tracked brand"),
    ("a.eu,review,Rosewood Gardens,hand,", "a brand only goes with official or reseller"),
])
def test_a_bad_row_fails_with_its_line(tmp_path, row, error):
    p = write_csv(tmp_path, "b.eu,forum,,hand,", row)
    with pytest.raises(ValueError, match=f"line 3: .*{error}"):
        config_files.read_labels_file(p, BRANDS, types=TYPES)


def test_a_domain_listed_twice_fails(tmp_path):
    with pytest.raises(ValueError, match="line 3: a.eu is listed twice"):
        config_files.read_labels_file(write_csv(tmp_path, "a.eu,forum,,hand,", "A.eu,review,,hand,"))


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


@pytest.mark.parametrize("role, kind, owner", [
    ("official", "own", "ours"), ("official", "own_property", "ours"), ("official", "competitor", "competitor"),
    ("official", None, "third_party"), ("reseller", "own", "third_party"), (None, None, "third_party"),
    ("unclassified", None, "third_party"),
])
def test_owner(role, kind, owner):
    assert domains.owner(role, kind) == owner
