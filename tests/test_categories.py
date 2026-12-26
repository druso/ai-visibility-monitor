"""The core holds no category of any industry: an instance declares its site types and words in settings.yaml
(docs/configuration.md, "Site types" and "Page-type words"), and the code asks for a type's role. Tried on a second
industry, a maker of bicycles with types and words of its own; on the core alone, with nothing declared; and on the
code itself. Run with:  DATABASE_URL= .venv/bin/pytest"""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import analysis
import config
import labels
from analysis import domains, pages
from conftest import DATABASES, database
from dashboard.queries import actions as qa
from dashboard.queries import metrics as m
from dashboard.queries import seo, sources
from storage import config_tables as ct
from storage import db

ROOT = Path(__file__).parent.parent
ED = "Tester"
BICYCLES = """
domain_types:
  dealer: {group: commerce}
  magazine: {group: press}
  question_board: {group: community, role: forum}
  clip_site: {group: community, role: social}
  federation: {group: reference, role: institution}
  maker: {group: makers, role: official}
  outlet: {group: outlets, role: reseller}
page_words:
  product_paths: [bikes, frame-sets]
  product_schemas: [Vehicle]
  listing_nouns: [bicycles, bike lights]
  listing_verbs: [ride]
"""


def declare(monkeypatch, tmp_path, text):
    """The settings with this settings.yaml, for the test."""
    path = tmp_path / "settings.yaml"
    path.write_text(text, encoding="utf-8")
    target = {**{n: getattr(config, n) for n in config.OVERRIDABLE}, "DOMAIN_TYPES": config.ROLE_TYPES,
              "PAGE_WORDS": {k: [] for k in config.PAGE_WORDS}}
    config.apply_settings(path, target)
    for name in ("DOMAIN_TYPES", "PAGE_WORDS"):
        monkeypatch.setattr(config, name, target[name])


@pytest.fixture
def bicycles(monkeypatch, tmp_path):
    declare(monkeypatch, tmp_path, BICYCLES)
    monkeypatch.setattr(config, "BRANDS", {"Pedalwick": ("own", ["pedalwick"]), "Cogsworthy": ("competitor", ["cogsworthy"])})
    seeds = tmp_path / "config"
    seeds.mkdir()
    (seeds / "brands.json").write_text(json.dumps({n: {"kind": k, "patterns": p} for n, (k, p) in config.BRANDS.items()}))
    (seeds / "prompts.csv").write_text("number,group_code,group_name,text,external_id,analyses\n"
                                       "1,A,Buying,Which touring bicycle should I buy?,,\n")
    (seeds / "domain_types.csv").write_text(
        "domain,type,brand,source,note\npedalwick.example,maker,Pedalwick,hand,\ncogsworthy.example,maker,Cogsworthy,hand,\n"
        "sprocket.example,maker,,hand,not tracked\npedalwick-sale.example,outlet,Pedalwick,hand,\n"
        "wheels.example,dealer,,hand,\nspokes.example,magazine,,hand,\nask.example,question_board,,hand,\n"
        "clips.example,clip_site,,hand,\nfederation.example,federation,,hand,\n")
    for name, file in (("BRANDS_FILE", "brands.json"), ("PROMPTS_FILE", "prompts.csv"),
                       ("DOMAIN_TYPES_FILE", "domain_types.csv")):
        monkeypatch.setattr(config, name, seeds / file)
    monkeypatch.setattr(config, "ANALYSES_DIR", seeds / "analyses")


@pytest.fixture(params=DATABASES)
def con(request, bicycles, tmp_path):
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        yield c


F = m.Filters("oxylabs", "2026-11-08", 4)
SITES = ["pedalwick.example", "cogsworthy.example", "sprocket.example", "pedalwick-sale.example", "wheels.example",
         "spokes.example", "ask.example", "clips.example", "federation.example", "nowhere.example", "town.gov"]


def cited(con, answers=2):
    """`answers` answers, each citing a fetched page of every one of SITES."""
    run = con.execute("INSERT INTO runs (run_date, provider, started_at) VALUES ('2026-11-02', 'oxylabs', '2026-11-02') "
                      "RETURNING id").fetchone()[0]
    prompt = con.execute("SELECT id FROM prompts").fetchone()[0]
    ids = [con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no, status, answer_md, "
                       "extracted_hash) VALUES (?,?,'chatgpt','US',?,'done','A bicycle.','h') RETURNING id",
                       (run, prompt, i)).fetchone()[0] for i in range(1, answers + 1)]
    for rank, site in enumerate(SITES, 1):
        pid = con.execute("INSERT INTO pages (url_key, url, domain, first_seen, status) VALUES (?,?,?,'2026-11-02','ok') "
                          "RETURNING id", (site, f"https://{site}/x", site)).fetchone()[0]
        vid = con.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route) "
                          "VALUES (?, '2026-11-03', 'h', 9, 'About bicycles.', 'direct') RETURNING id", (pid,)).fetchone()[0]
        con.execute("UPDATE pages SET current_version_id = ? WHERE id = ?", (vid, pid))
        for r in ids:
            con.execute("INSERT INTO sources (response_id, role, page_id, rank) VALUES (?, 'cited', ?, ?)", (r, pid, rank))
    con.commit()
    analysis.apply_config(con)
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
    assert m.our_sites(con, F, [r[0] for r in con.execute("SELECT domain FROM domains")]) == {"pedalwick.example"}
    assert con.execute("SELECT cited_ours, cited_competitor, cited_third_party, cited_unclassified FROM answer_facts") \
        .fetchone()[:] == (1, 1, 9, 1)


def test_the_view_and_the_code_have_the_same_owner_rule(con):
    cited(con)
    rows = con.execute("SELECT d.domain_type, b.kind, d.owner FROM source_details d "
                       "LEFT JOIN brands b ON b.name = d.domain_brand").fetchall()
    assert rows and all(domains.owner(r["domain_type"], r["kind"]) == r["owner"] for r in rows)


def test_the_actions_ask_for_roles(con):
    cited(con)
    got = {(a["rule"], a["domain"]) for _, a in qa.actions(con, F).iterrows()}
    assert ("reseller_cited", "pedalwick-sale.example") in got
    onto = {d for rule, d in got if rule == "get_onto_page"}
    assert "wheels.example" in onto and "ask.example" in onto
    assert not onto & {"federation.example", "town.gov", "pedalwick-sale.example", "pedalwick.example"}


def test_our_rank_in_the_organic_results_is_found_by_role(con):
    rid = cited(con)[0]
    con.execute("UPDATE responses SET engine = 'google_ai_overview' WHERE id = ?", (rid,))
    con.execute("INSERT INTO organic_results (response_id, rank, url, url_key, domain, title) VALUES "
                "(?, 3, 'https://pedalwick.example/x', 'pedalwick.example/x', 'pedalwick.example', 'x')", (rid,))
    con.commit()
    assert seo.searches(con, F)["best_rank"].tolist() == [3]


def test_a_brand_goes_with_the_types_that_have_an_owner(con):
    ct.save_label(con, ED, "pedalwick.test", "maker", "Pedalwick")
    ct.save_label(con, ED, "cheap.example", "outlet", "Pedalwick")
    with pytest.raises(ct.ConfigError, match="a brand only goes with maker or outlet"):
        ct.save_label(con, ED, "x.example", "dealer", "Pedalwick")
    with pytest.raises(ct.ConfigError, match="unknown type 'booking'"):
        ct.save_label(con, ED, "x.example", "booking")


def test_groups_keep_the_declared_order(bicycles):
    assert config.type_groups() == ["commerce", "press", "community", "reference",          # as declared
                                    "forum", "social", "institution", "other"]              # the roles' own types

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
    assert pages.page_type(url, None, version) == expected


def test_a_changed_declaration_is_applied_by_the_next_tick(con, monkeypatch, tmp_path):
    cited(con)
    assert not analysis.config_changed(con)
    declare(monkeypatch, tmp_path, BICYCLES.replace("dealer: {group: commerce}", "dealer: {group: shops, role: social}")
            .replace("[bikes, frame-sets]", "[bikes, x]"))
    db.seed(con)                          # every start
    assert analysis.config_changed(con)
    analysis.apply_config(con)
    got = {r["domain"]: (r["type_group"], r["page_type"]) for r in con.execute("SELECT * FROM source_details")}
    assert got["wheels.example"] == ("shops", "social_post") and got["spokes.example"] == ("press", "product")
    assert not analysis.config_changed(con)


# ---- A type that isn't declared -------------------------------------------------------------------------------------

def test_stored_labels_of_an_undeclared_type_stay_and_are_named(con, monkeypatch, tmp_path, capsys):
    cited(con)
    before = ct.labels(con)
    declare(monkeypatch, tmp_path, BICYCLES.replace("dealer:", "shop:"))
    capsys.readouterr()
    db.seed(con)
    assert "doesn't declare" in (out := capsys.readouterr().out) and "dealer (1)" in out
    analysis.apply_config(con)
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
    with pytest.raises(ValueError, match="line 2: unknown type 'booking'"):
        ct.read_labels_file(path)


# ---- Applying the labels file to a running database (src/labels.py) -------------------------------------------------

@pytest.fixture
def run_labels(con, monkeypatch, capsys):
    """run(*args): its output, on the test's database."""
    if not db.is_postgres():
        monkeypatch.setattr(config, "DB_PATH", Path(con.execute("PRAGMA database_list").fetchone()[2]))

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["labels.py", *args])
        con.commit()
        capsys.readouterr()
        labels.main()
        return capsys.readouterr().out
    return run


def test_the_labels_file_is_applied_to_a_running_database(con, run_labels):
    ct.save_label(con, ED, "here.example", "dealer")
    changes = con.execute("SELECT COUNT(*) FROM config_changes").fetchone()[0]
    text = config.DOMAIN_TYPES_FILE.read_text().replace("wheels.example,dealer,,hand,", "wheels.example,magazine,,desk,moved")
    config.DOMAIN_TYPES_FILE.write_text(text + "new.example,dealer,,desk,a new one\n")

    out = run_labels("--dry-run", "--changed")
    assert "Would add 1, would change 1; 1 only in the database" in out
    assert "wheels.example: dealer -> magazine (moved)" in out
    assert con.execute("SELECT COUNT(*) FROM config_changes").fetchone()[0] == changes

    assert "Added 1, changed 0; 1 differ" in run_labels("--editor", "Data team")
    assert ct.labels(con)["new.example"] == ("dealer", None) and ct.labels(con)["wheels.example"] == ("dealer", None)

    assert "Added 0, changed 1" in run_labels("--editor", "Data team", "--changed")
    assert ct.labels(con)["wheels.example"] == ("magazine", None) and "here.example" in ct.labels(con)
    log = con.execute("SELECT editor, key, old, new FROM config_changes ORDER BY id DESC LIMIT 2").fetchall()
    assert [(r["editor"], r["key"]) for r in log] == [("Data team", "wheels.example"), ("Data team", "new.example")]
    assert json.loads(log[0]["old"])["type"] == "dealer" and json.loads(log[0]["new"])["type"] == "magazine"
    assert con.execute("SELECT source FROM domain_labels WHERE domain = 'new.example'").fetchone()[0] == "desk"
    assert "Added 0, changed 0; 1 only" in run_labels("--editor", "Data team", "--changed")


def test_a_bad_labels_file_changes_nothing(con, run_labels):
    with config.DOMAIN_TYPES_FILE.open("a") as f:
        f.write("new.example,dealer,,hand,\nbad.example,booking,,hand,\n")
    with pytest.raises(SystemExit, match="Nothing changed: .*unknown type 'booking'"):
        run_labels("--editor", ED)
    assert "new.example" not in ct.labels(con)


def test_applying_labels_needs_an_editor(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["labels.py"])
    with pytest.raises(SystemExit):
        labels.main()


# ---- The core alone, and the code itself ----------------------------------------------------------------------------

def test_the_core_alone_declares_only_the_roles_and_works(tmp_path):
    """The defaults of config.py, as a new instance with an empty configuration folder has them."""
    (tmp_path / "config").mkdir()
    code = ("import json, config\nfrom analysis import domains, pages\n"
            "from dashboard.queries import metrics as m\nfrom storage import config_tables as ct, db\n"
            "con = db.connect()\ndb.seed(con)\nct.save_brand(con, 'x', 'Pedalwick', 'own', ['pedalwick'])\n"
            "ct.save_label(con, 'x', 'pedalwick.example', 'official', 'Pedalwick')\n"
            "types = [r[0] for r in con.execute('SELECT type FROM domain_types')]\n"
            "print(json.dumps([sorted(config.DOMAIN_TYPES), sorted(types), sorted(config.ROLES), config.PAGE_WORDS, "
            "config.type_groups(), sorted(m.our_sites(con, m.Filters('oxylabs', '2026-11-08'), "
            "['pedalwick.example', 'other.example'])), "
            "domains.classify('town.gov', {}, [])[0], "
            "pages.page_type('https://a.example/products/x', None), pages.page_type('https://a.example/tours/x', None), "
            "pages.page_type('https://a.example/x', 'forum')]))")
    env = {**os.environ, "GEO_CONFIG_DIR": str(tmp_path / "config"), "GEO_DATA_DIR": str(tmp_path / "data"),
           "DATABASE_URL": "", "PYTHONPATH": str(ROOT / "src")}
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout
    types, stored, roles, words, groups, ours, gov, product, tour, thread = json.loads(out.splitlines()[-1])
    assert types == stored == roles
    assert not any(words.values())
    assert groups == ["forum", "social", "institution", "other"]
    assert ours == ["pedalwick.example"] and gov == "institution"
    assert (product[0], tour[0], thread[0]) == ("product", "unknown", "thread")


# A type or a word of one industry in the code: declare it in an instance's settings.yaml instead. The two readers of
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
