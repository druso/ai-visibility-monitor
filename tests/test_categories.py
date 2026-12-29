"""The core holds no category of any industry: an instance declares its site types and words
(docs/configuration.md, "Site types" and "Page-type words"), and the code asks for a type's role. Tried on a second
industry, a maker of bicycles with types and words of its own; on the core alone, with nothing declared; and on the
code itself. Run with:  .venv/bin/pytest"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import builders
import pytest

import config
import worlds
from analysis import domains, light, pages
from common.site_types import Types
from conftest import DATABASES, database
from figures import basis, seo, sources
from figures import actions as qa
from storage import config_tables as ct
from storage import config_files, db

ROOT = Path(__file__).parent.parent
ED = "Tester"


@pytest.fixture
def bicycles(monkeypatch, tmp_path):
    """The second world, in a copy a test can write to."""
    worlds.configure(monkeypatch, shutil.copytree(worlds.BICYCLES.folder, tmp_path / "config"))


@pytest.fixture(params=DATABASES)
def con(request, bicycles, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        yield c


F = basis.Filters("oxylabs", "2026-11-08", 4)
SITES = ["pedalwick.example", "cogsworthy.example", "sprocket.example", "pedalwick-sale.example", "wheels.example",
         "spokes.example", "ask.example", "clips.example", "federation.example", "nowhere.example", "town.gov"]


def cited(con, answers=2):
    """`answers` answers, each citing a fetched page of every one of SITES."""
    run = builders.collection(con)
    ids = [builders.answer(con, run, text="A bicycle.") for _ in range(answers)]
    for site in SITES:
        page = builders.page(con, f"{site}/x", "About bicycles.")
        for r in ids:
            builders.source(con, r, page)
    con.commit()
    builders.light_again(con)
    return ids


# ---- A second industry ----------------------------------------------------------------------------------------------

def test_the_figures_follow_the_declared_groups_and_roles(con):
    cited(con)
    got = {r["domain"]: (r["domain_type"], r["type_group"], r["domain_role"], r["owner"], r["page_type"])
           for r in con.execute("SELECT * FROM source_details")}
    assert got == {
        "pedalwick.example": ("maker", "makers", "official", "ours", "other"),
        "cogsworthy.example": ("maker", "makers", "official", "competitor", "other"),
        "sprocket.example": ("maker", "makers", "official", "third_party", "other"),
        "pedalwick-sale.example": ("outlet", "outlets", "reseller", "third_party", "other"),
        "wheels.example": ("dealer", "commerce", None, "third_party", "other"),
        "spokes.example": ("magazine", "press", None, "third_party", "other"),
        "ask.example": ("question_board", "community", "forum", "third_party", "thread"),
        "clips.example": ("clip_site", "community", "social", "third_party", "social_post"),
        "federation.example": ("federation", "reference", "institution", "third_party", "other"),
        "nowhere.example": ("unclassified", "other", "unclassified", "third_party", "other"),
        "town.gov": ("institution", "institution", "institution", "third_party", "other"),   # a rule's type: its own group
    }
    mix = sources.mix(con, F)
    assert set(mix["group"]) == {"ours", "competitor", "untracked brand site", "reseller", "commerce", "press",
                                 "community", "reference", "institution", "other"}
    assert basis.our_sites(con, F, SITES) == {"pedalwick.example"}


def test_the_view_and_the_code_have_the_same_owner_rule(con):
    cited(con)
    rows = con.execute("SELECT d.domain_role, b.kind, d.owner FROM source_details d "
                       "LEFT JOIN brands b ON b.name = d.domain_brand").fetchall()
    assert rows and all(domains.owner(r["domain_role"], r["kind"]) == r["owner"] for r in rows)


def test_the_actions_ask_for_roles(con):
    cited(con)
    got = {(a["rule"], a["domain"]) for _, a in qa.actions(con, F).iterrows()}
    assert ("reseller_cited", "pedalwick-sale.example") in got
    onto = {d for rule, d in got if rule == "get_onto_page"}
    assert "wheels.example" in onto and "ask.example" in onto
    assert not onto & {"federation.example", "town.gov", "pedalwick-sale.example", "pedalwick.example"}


def test_our_rank_in_the_organic_results_is_found_by_role(con):
    rid = cited(con)[0]
    con.execute("UPDATE replies SET engine = 'google_ai_overview' WHERE answer_id = ?", (rid,))
    builders.organic(con, rid, 3, "pedalwick.example/x")
    con.commit()
    assert seo.searches(con, F)["best_rank"].tolist() == [3]


def test_a_brand_goes_with_the_types_that_have_an_owner(con):
    ct.save_label(con, ED, "pedalwick.test", "maker", "Pedalwick")
    ct.save_label(con, ED, "cheap.example", "outlet", "Pedalwick")
    with pytest.raises(ct.ConfigError, match="a brand only goes with maker or outlet"):
        ct.save_label(con, ED, "x.example", "dealer", "Pedalwick")
    with pytest.raises(ct.ConfigError, match="unknown type 'booking'"):
        ct.save_label(con, ED, "x.example", "booking")


def test_groups_keep_the_declared_order(con):
    assert ct.site_types(con).groups() == ["commerce", "press", "community", "reference",    # as declared
                                           "forum", "social", "institution", "other"]        # the roles' own types


@pytest.mark.parametrize("url, version, expected", [
    ("https://a.example/bikes/north", None, ("product", "product:path")),
    ("https://a.example/bikes-for-children", None, ("product", "product:path")),
    ("https://a.example/frame-sets", None, ("product", "product:path")),
    ("https://a.example/bikeshed", None, ("unknown", "no_version")),
    ("https://a.example/x", {"meta_types": ["Vehicle"]}, ("product", "product:meta")),
    ("https://a.example/x", {"title": "The most comfortable bicycles of the year"}, ("listing", "listing:title")),
    ("https://a.example/x", {"title": "7 bright bike lights"}, ("listing", "listing:title")),
    ("https://a.example/x", {"title": "12 hills to ride before winter"}, ("listing", "listing:title")),
    # Not this industry's words:
    ("https://a.example/tours/north", None, ("unknown", "no_version")),
    ("https://a.example/x", {"meta_types": ["Hotel"]}, ("other", "other")),
    ("https://a.example/x", {"title": "The most charming gardens"}, ("other", "other")),
])
def test_page_types_read_the_declared_words(bicycles, url, version, expected):
    assert pages.page_type(url, None, config_files.read_tracking_file()["page_words"], version) == expected


def test_a_changed_declaration_is_a_new_version_and_a_redo_applies_it(con):
    cited(con)
    before = light.version(con)
    ct.save_type(con, ED, "dealer", "shops", "social")
    ct.set_setting(con, ED, "page_words", {**ct.page_words(con), "product_paths": ["bikes", "x"]})
    db.seed(con)                          # a start leaves them
    assert light.version(con) != before
    builders.light_again(con)
    got = {r["domain"]: (r["type_group"], r["page_type"]) for r in con.execute("SELECT * FROM source_details")}
    assert got["wheels.example"] == ("shops", "social_post") and got["spokes.example"] == ("press", "product")


# ---- A type that isn't declared -------------------------------------------------------------------------------------

def test_stored_labels_of_an_undeclared_type_stay_and_are_named(con, capsys):
    """No edit leaves one: a database can have it from before."""
    cited(con)
    before = ct.labels(con)
    con.execute("UPDATE domain_types SET type = 'shop' WHERE type = 'dealer'")
    capsys.readouterr()
    db.seed(con)
    assert "isn't declared" in (out := capsys.readouterr().out) and "dealer (1)" in out
    builders.light_again(con)
    assert ct.labels(con) == before and ct.undeclared_types(con) == {"dealer": 1}
    assert con.execute("SELECT DISTINCT domain_type, type_group, domain_role, owner FROM source_details "
                       "WHERE domain = 'wheels.example'").fetchone()[:] == ("dealer", "other", None, "third_party")
    qa.actions(con, F), sources.mix(con, F), sources.top_domains(con, F)
    ct.save_label(con, ED, "wheels.example", "shop")
    db.seed(con)
    assert ct.undeclared_note(con) is None and "declare" not in capsys.readouterr().out


def test_an_undeclared_type_in_the_file_is_refused(bicycles, tmp_path):
    path = tmp_path / "l.csv"
    path.write_text("domain,type,brand,source,note\na.example,booking,,hand,\n")
    types = Types(config_files.read_tracking_file()["domain_types"])
    with pytest.raises(ValueError, match="line 2: unknown type 'booking'"):
        config_files.read_labels_file(path, types=types)


# ---- The core alone, and the code itself ----------------------------------------------------------------------------

def test_the_core_alone_declares_only_the_roles_and_works(tmp_path):
    """The defaults of config.py, as a new instance with an empty configuration folder has them."""
    (tmp_path / "config").mkdir()
    code = ("import json, config\nfrom analysis import domains, pages\n"
            "from figures import basis, metrics, windows\nfrom storage import config_tables as ct, db\n"
            "con = db.connect()\ndb.seed(con)\nct.save_brand(con, 'x', 'Pedalwick', 'own', ['pedalwick'])\n"
            "ct.save_label(con, 'x', 'pedalwick.example', 'official', 'Pedalwick')\n"
            "types = [r[0] for r in con.execute('SELECT type FROM domain_types')]\n"
            "declared, words = ct.site_types(con), ct.page_words(con)\n"
            "print(json.dumps([sorted(declared), sorted(types), sorted(config.ROLES), words, "
            "declared.groups(), sorted(basis.our_sites(con, basis.Filters('oxylabs', '2026-11-08'), "
            "['pedalwick.example', 'other.example'])), "
            "domains.classify('town.gov', {}, [])[0], "
            "pages.page_type('https://a.example/products/x', None, words), "
            "pages.page_type('https://a.example/tours/x', None, words), "
            "pages.page_type('https://a.example/x', 'forum', words)]))")
    env = {**os.environ, "GEO_CONFIG_DIR": str(tmp_path / "config"), "GEO_DATA_DIR": str(tmp_path / "data"),
           "DATABASE_URL": "", "PYTHONPATH": str(ROOT / "src")}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    types, stored, roles, words, groups, ours, gov, product, tour, thread = json.loads(out.splitlines()[-1])
    assert types == stored == roles
    assert not any(words.values())
    assert groups == ["forum", "social", "institution", "other"]
    assert ours == ["pedalwick.example"] and gov == "institution"
    assert (product[0], tour[0], thread[0]) == ("product", "unknown", "thread")


# A type or a word of one industry in the code: declare it in an instance's tracking.yaml instead. The two readers of
# provider replies are left out: `hotels` and the like are names of the providers' fields.
INDUSTRY = re.compile(r"travel|touris|\btours?\b|tour_|hotel|lodging|(?<!round )(?<!round-)\btrips?\b|\bspas?\b|"
                      r"\btickets?\b|booking|resort|museum|airline|local_guide|retailer|skincare|cosmetic|restaurant|\bbeauty\b", re.I)
READS_REPLIES = ("extraction/", "connectors/")
ALLOWED = (":material/travel_explore:",)      # an icon's name


def test_the_code_and_the_template_have_no_word_of_one_industry():
    files = [*(ROOT / "src").rglob("*.py"), *(ROOT / "src").rglob("*.sql"),
             *(p for p in (ROOT / "templates").rglob("*") if p.suffix in (".md", ".yaml", ".json") and "cases" not in p.parts)]
    found = []
    for path in files:
        name = str(path.relative_to(ROOT))
        if name.removeprefix("src/").startswith(READS_REPLIES):
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for ok in ALLOWED:
                line = line.replace(ok, "")
            if hit := INDUSTRY.search(line):
                found.append(f"{name}:{n}: {hit.group()}")
    assert not found, "\n".join(found)


def test_no_sql_and_no_view_of_the_dashboard_lists_the_types():
    """The groups and types are read from the declaration: outside config.py, which documents the roles, only a role's
    name may stand in the code."""
    schemas = [(ROOT / "src" / "storage" / f).read_text() for f in ("schema.sql", "schema_pg.sql")]
    for sql in schemas:
        view = sql.split("CREATE VIEW source_details", 1)[1].split(";", 1)[0]
        assert set(re.findall(r"'([a-z_]+)'", view)) <= {
            *config.ROLES, config.OTHER_GROUP, *ct.OWN_KINDS, "competitor", "ours", "third_party"}
    listed = re.compile(r"""["'](editorial|commerce|reference|blog|review|magazine|marketplace)["']""")
    assert not [f"{p.name}:{n}" for p in (ROOT / "src").rglob("*.py")
                for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1) if listed.search(line)]
