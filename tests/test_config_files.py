"""The configuration folder's files and the database (storage/config_files.py, storage/config_exchange.py,
src/configuration.py): what a start reads in, that an export brought in again changes nothing, and what an import adds,
changes and refuses."""
import csv
import io
import json
import re
import shutil
import sys
from pathlib import Path

import builders
import pytest

import config
import configuration
import worlds
from analysis import light
from conftest import DATABASES, database
from storage import config_exchange as cx
from storage import config_files as cf
from storage import config_tables as ct
from storage import dashboards, db

ED = "Tester"
WORLD = config.CONFIG_DIR
HALL = "analyses/orchard_hall"


@pytest.fixture
def con(empty, folder):
    """A database that has read this folder."""
    db.seed(empty)
    yield empty


# ---- What a database lacks, at the start -----------------------------------------------------------------------------------------

def test_seed_fills_empty_tables_from_the_files(con):
    assert {b["name"]: (b["kind"], b["patterns"]) for b in ct.brands(con)} == cf.read_brands_file()
    assert con.execute("SELECT COUNT(*) FROM prompts").fetchone()[0] == 20
    assert ct.labels(con) == cf.read_labels_file()
    assert ct.setting(con, "actions") is None and ct.actions_settings(con) == ct.ACTION_DEFAULTS
    assert ct.setting(con, "report.orchard_hall")["headline"] == {"field": "prominence", "value": "key", "weak": ["passing"]}
    assert "natural origin" in ct.setting(con, "explain.orchard_hall")["values"]["keys"]["nature"]


def test_a_repeated_prompt_number_is_refused_naming_both_lines(tmp_path):
    path = tmp_path / "prompts.csv"
    head = "number,group_code,group_name,text,external_id,analyses\n"
    path.write_text(head + "1,A,G,First garden?,,\n2,A,G,Second garden?,,\n\n1,B,G,Third garden?,,\n")
    with pytest.raises(ValueError, match=r"prompts\.csv, line 5: prompt number 1 is already on line 2"):
        cf.read_prompts_file(path)
    path.write_text(head + '1,A,G,"First\ngarden?",,\n2,A,G,Second garden?,,\n1,B,G,"Third\n\ngarden?",,\n')
    with pytest.raises(ValueError, match=r"line 5: prompt number 1 is already on line 2"):   # where each starts
        cf.read_prompts_file(path)
    path.write_text(head + "1,A,G,First garden?,,\n2,A,G,Second garden?,,\n")
    assert [r["number"] for r in cf.read_prompts_file(path)] == [1, 2]


def test_seed_leaves_tables_with_rows_alone(con):
    ct.delete_label(con, ED, "rosewoodgardens.com")
    con.execute("UPDATE brands SET patterns = '[\"rose\"]' WHERE name = 'Rosewood Gardens'")
    con.commit()
    assert db.seed(con) == 0
    assert "rosewoodgardens.com" not in ct.labels(con)
    assert [b["patterns"] for b in ct.brands(con) if b["name"] == "Rosewood Gardens"] == [["rose"]]


BAD_FILES = {   # a file's name: (its content, what the message says)
    "brands.json": ('{"Foo Garden": {"kind": "own", "patterns": ["foo("]}}', "not a valid regular expression"),
    "prompts.csv": ("number,group_code,group_name,text,external_id,analyses\n1,A,G,,,\n", "prompts.csv, line 2: "),
    "domain_types.csv": ("domain,type,brand,source,note\na.example,shop,,hand,\n", "unknown type 'shop'"),
    "tracking.yaml": ("page_words: {listing_nouns: [yes]}\n", "page_words.listing_nouns: True is not"),
    "analyses/orchard_hall/report.yaml": ("", "orchard_hall/report.yaml: "),
    "analyses/orchard_hall/explain.yaml": ("- a list", "orchard_hall/explain.yaml: "),
    "analyses/orchard_hall/eval/cases.yaml": ("- id: x", "orchard_hall/eval/cases.yaml: "),
}
SEEDED = ("brands", "brand_notes", "prompts", "prompt_analyses", "domain_labels", "settings", "analyses", "eval_cases")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A copy of the test configuration as the one the seed reads, to spoil."""
    copy = shutil.copytree(WORLD, tmp_path / "config")
    monkeypatch.setattr(config, "CONFIG_DIR", copy)
    worlds.configure(monkeypatch, copy)
    return copy


def rows(con):
    return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in SEEDED}


@pytest.fixture(params=DATABASES)
def empty(request, tmp_path):
    with database(request.param, tmp_path / "empty.db") as c:
        yield c


@pytest.mark.parametrize("name", BAD_FILES)
def test_a_fresh_database_takes_nothing_from_a_bad_folder(empty, folder, name):
    text, message = BAD_FILES[name]
    (folder / name).write_text(text, encoding="utf-8")
    before = rows(empty)
    with pytest.raises(ct.ConfigError, match=re.escape(message)):
        db.seed(empty)
    assert rows(empty) == before and not any(before.values())


def test_a_fresh_database_hears_every_problem_at_once(empty, folder):
    for name, (text, _) in BAD_FILES.items():
        (folder / name).write_text(text, encoding="utf-8")
    with pytest.raises(ct.ConfigError) as e:
        db.seed(empty)
    assert all(message in str(e.value) for _, message in BAD_FILES.values())


def test_a_database_in_use_does_not_read_the_files_it_has_the_rows_of(empty, folder, capsys):
    db.seed(empty)
    before = rows(empty)
    for name, (text, _) in BAD_FILES.items():
        (folder / name).write_text(text, encoding="utf-8")
    assert db.seed(empty) == 0
    assert rows(empty) == before and "Not loaded" not in capsys.readouterr().out


@pytest.mark.parametrize("name, clear", [
    ("brands.json", "UPDATE domain_labels SET brand_id = NULL; DELETE FROM brands"), ("prompts.csv", "DELETE FROM prompts"),
    ("domain_types.csv", "DELETE FROM domain_labels"),
    ("tracking.yaml", "DELETE FROM settings WHERE key = 'page_words'"),
    ("analyses/orchard_hall/eval/cases.yaml", "DELETE FROM eval_cases"),
    ("analyses/orchard_hall/report.yaml", "DELETE FROM settings WHERE key = 'report.orchard_hall'"),
    ("analyses/orchard_hall/explain.yaml", "DELETE FROM settings WHERE key = 'explain.orchard_hall'")])
def test_a_database_in_use_goes_on_without_a_bad_file(empty, folder, capsys, name, clear):
    db.seed(empty)
    if name == "prompts.csv":
        empty.execute("DELETE FROM prompt_analyses")
    for sql in clear.split("; "):
        empty.execute(sql)
    empty.commit()
    before, (text, message) = rows(empty), BAD_FILES[name]
    (folder / name).write_text(text, encoding="utf-8")
    assert db.seed(empty) == 0
    out = capsys.readouterr().out
    assert out.count("Not loaded: ") == 1 and message in out and rows(empty) == before
    shutil.copy(WORLD / name, folder / name)      # corrected: loaded by the next seed
    db.seed(empty)
    assert rows(empty) != before


def test_a_report_left_out_leaves_the_main_analysis_open(empty, folder, capsys):
    """Else the first folder with a good report would be the main one for good."""
    shutil.copytree(folder / "analyses" / "orchard_hall", folder / "analyses" / "zz_later")
    db.seed(empty)
    empty.execute("DELETE FROM settings WHERE key IN ('main_analysis', 'report.orchard_hall')")
    empty.commit()
    report = folder / "analyses" / "orchard_hall" / "report.yaml"
    good = report.read_text(encoding="utf-8")
    report.write_text("headline: x", encoding="utf-8")
    db.seed(empty)
    assert "Not loaded: " in capsys.readouterr().out and ct.setting(empty, "main_analysis") is None
    report.write_text(good, encoding="utf-8")
    db.seed(empty)
    assert ct.setting(empty, "main_analysis") == "orchard_hall"


def older(con):
    """The database as the release before this one left it: without what only files held then."""
    for table in ("brand_notes", "eval_cases"):
        con.execute(f"DELETE FROM {table}")
    con.execute("DELETE FROM settings WHERE key IN ('type_order', 'page_words', 'perspective')")
    con.commit()


TRACKING = """
schedule: {every: 3 days, start: 2027-01-04T17:45:00+01:00}
perspective: River Cabins
main_analysis: orchard_hall
actions: {min_answers: 3, stale_months: 12, levers: {seo_gap: 0}}
annotations:
- {date: 2026-11-03, text: A new page, engine: gemini}
- {date: '2026-11-04', text: "The garden: closed"}
"""


def track(folder, text=TRACKING):
    path = folder / "tracking.yaml"
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def note(folder, name="Rosewood Gardens", text="Opened in 1931"):
    path = folder / "brands.json"
    brands = json.loads(path.read_text(encoding="utf-8"))
    brands[name]["note"] = text
    path.write_text(json.dumps(brands), encoding="utf-8")


def test_a_start_reads_the_settings_and_the_notes_of_a_fresh_database(empty, folder):
    track(folder), note(folder)
    db.seed(empty)
    assert ct.setting(empty, "schedule") == {"every": "3 days", "start": "2027-01-04T16:45:00+00:00"}
    assert ct.default_perspective(empty) == "River Cabins" and ct.main_analysis(empty) == "orchard_hall"
    assert ct.setting(empty, "actions") == {"min_answers": 3, "levers": {"seo_gap": 0}}      # not what is a default
    assert [tuple(r) for r in empty.execute("SELECT date, engine, text FROM annotations ORDER BY date")] == \
        [("2026-11-03", "gemini", "A new page"), ("2026-11-04", None, "The garden: closed")]
    assert ct.brand_notes(empty) == {"Rosewood Gardens": "Opened in 1931"}
    assert not empty.execute("SELECT 1 FROM config_changes").fetchall()                      # a start logs nothing


def test_the_first_start_of_this_release_fills_what_only_files_held(con, folder):
    """And the light analysis reads the same as before: no new version."""
    track(folder), note(folder)
    ct.save_brand(con, ED, "Riverside Cabins", "own_property", ["river cabins"], "River Cabins")
    types, words, cases = ct.site_types(con), ct.page_words(con), ct.eval_cases(con, "orchard_hall")
    version = light.version(con)
    older(con)
    db.seed(con)
    assert list(ct.site_types(con).items()) == list(types.items()) and ct.page_words(con) == words
    assert ct.eval_cases(con, "orchard_hall") == cases and len(cases) == 3
    assert ct.default_perspective(con) == "Riverside Cabins"                                 # the brand's name since
    assert ct.brand_notes(con) == {"Rosewood Gardens": "Opened in 1931"} and light.version(con) == version


def test_what_an_editor_took_away_is_not_read_again(con, folder):
    note(folder), track(folder)
    older(con)
    db.seed(con)
    ct.save_brand(con, ED, "Rosewood Gardens", "competitor", ["rosewood gardens"], "Rosewood Gardens")
    ct.save_perspective(con, ED, None)
    for row in con.execute("SELECT id FROM annotations").fetchall():
        ct.delete_annotation(con, ED, row[0])
    db.seed(con)
    assert not ct.brand_notes(con) and ct.default_perspective(con) is None
    assert not con.execute("SELECT 1 FROM annotations").fetchone()


def test_a_changed_folder_changes_nothing_at_the_next_start_and_a_new_analysis_comes_in(con, folder):
    before = cx.files(con)
    spoil_nothing(folder)
    shutil.copytree(folder / HALL, folder / "analyses" / "another")
    db.seed(con)
    after = cx.files(con)
    assert {k: v for k, v in after.items() if "another" not in k} == before
    assert len(ct.eval_cases(con, "another")) == 3 and "analyses/another/report.yaml" in after


def spoil_nothing(folder):
    """A change to every file, each a good one."""
    for name, old, new in (("brands.json", "\"rosewood gardens\"", "\"rosewood\""), ("prompts.csv", "1,A,", "1,B,"),
                           ("domain_types.csv", "rosewoodgardens.com,official,Rosewood Gardens,", "rosewoodgardens.com,blog,,"),
                           ("tracking.yaml", "blog: {group: editorial}", "blog: {group: diaries, role: forum}"),
                           (f"{HALL}/prompt.md", "a", "aa"), (f"{HALL}/report.yaml", "weak: [passing]", "weak: []"),
                           (f"{HALL}/eval/cases/p3-crowded-control.md", "---\n", "---\n")):
        text = (folder / name).read_text(encoding="utf-8")
        assert re.search(re.escape(old), text), (name, old)
        (folder / name).write_text(re.sub(re.escape(old), new, text, count=1), encoding="utf-8")


# ---- The files of tracking.yaml's sections ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, says", [
    ("domain_types: [dealer]\n", "domain_types must be a mapping"),
    ("domain_types:\n  dealer: commerce\n", "domain_types.dealer must be a mapping of group"),
    ("domain_types:\n  dealer: {groups: commerce}\n", "domain_types.dealer must be a mapping of group"),
    ("domain_types:\n  dealer: {role: reseller}\n", "domain_types.dealer needs a group"),
    ("domain_types:\n  dealer: {group: commerce, role: shop}\n", "domain_types.dealer.role must be one of official"),
    ("domain_types:\n  dealer: {group: ours}\n", "'ours' is no group"),
    ("domain_types:\n  dealer: {group: our_other_brands}\n", "'our_other_brands' is no group"),
    ("domain_types:\n  dealer: {group: our other brands}\n", "'our other brands' is no group"),
    ("domain_types:\n  Bike Shop: {group: commerce}\n", "a type is a lower-case word"),
    ("domain_types:\n  forum: {group: talk, role: social}\n", "the role of this type is its name"),
    ("domain_types:\n  unclassified: {group: rest}\n", "unclassified is the core's"),
    ("page_words:\n  product_words: [bikes]\n", "unknown page_words entry 'product_words'"),
    ("page_words:\n  product_paths: bikes\n", "page_words.product_paths must be a list"),
    ("page_words:\n  product_paths: ['bikes?']\n", "is not a word of an address"),
    ("page_words:\n  product_schemas: [vehicle]\n", "is not a schema.org type"),
    ("page_words:\n  listing_nouns: [on]\n", "True is not a word or two"),
    ("schedule: 7\n", "schedule must be a mapping"),
    *[(f"schedule:\n  every: {v}\n", "schedule.every must be a whole number of hours or days, at least 1 hour, with its "
                                      "unit: 6 hours, 7 days") for v in ("30 minutes", 0, 7, "0 days", "weekly", "null")],
    *[(f"schedule:\n  start: {v}\n", "schedule.start must be a date and time, UTC unless it says otherwise: 2027-01-04T")
      for v in ("2027-01-04", "monday", 5)],
    ("schedule:\n  weekday: monday\n", "unknown schedule entry 'weekday'"),
    ("perspective: [River Cabins]", "perspective must be one of our brands' names"),
    ("perspective: ''", "perspective must be one of our brands' names"),
    ("actions: {min_answers: 0}", "actions: min_answers must be a whole number"),
    ("actions: {levers: {seo: 1}}", "actions: levers has no rule 'seo'"),
    ("annotations: {date: 2026-11-03}", "annotations must be a list"),
    ("annotations: [{date: 2026-11-03}]", "annotations, entry 1: an annotation needs a date"),
    ("annotations: [{date: 2026-11-03, text: a, engine: gemni}]", "annotations, entry 1: unknown engine 'gemni'"),
    ("annotations: [{date: 2026-11-03, text: a, by: me}]", "annotations, entry 1: must be a mapping"),
    ("domain_type: {}", "unknown setting 'domain_type'"), ("schedule: {start: 2026-13-45}", "can't be read"),
])
def test_a_bad_tracking_file_is_refused_in_words(tmp_path, text, says):
    path = tmp_path / "tracking.yaml"
    path.write_text(text + "\n", encoding="utf-8")
    values = cf.read_tracking_file(path, problems=(found := []))
    assert not values and len(found) == 1 and found[0].startswith("tracking.yaml: ") and says in found[0], found


# ---- Export and import ------------------------------------------------------------------------------------------------

def write(con, folder):
    for name, text in cx.files(con).items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
    return folder


def everything(con):
    return {t: [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in (
        "brands", "brand_notes", "prompts", "prompt_analyses", "domain_types", "domain_labels", "settings",
        "annotations", "analyses", "eval_cases", "dashboards", "config_changes")}


SEEN = {"shows": "figure", "title": "Seen: “yes”", "measures": ["visibility"], "engines": ["gemini"]}


def changes_dashboards(con):
    """One of the starters deleted, one changed, one of our own."""
    mine = {**dashboards.DEFAULTS, "title": "Mine: é", "weeks": 8, "modules": [
        SEEN, {"shows": "text", "title": "Note", "text": "Two\n\n- lines: *so*\n"}]}
    for key, board in (("actions", None), ("overview", {**dashboards.starters()["overview"], "pinned": False}), ("mine", mine)):
        dashboards.put(con, key, board)
        ct.log(con, ED, "dashboards", key, None, board)
    con.commit()


@pytest.mark.parametrize("world", worlds.WORLDS)
def test_an_export_brought_in_again_changes_nothing(empty, tmp_path, world):
    """In the same database, and a fresh one that starts on it has the same configuration."""
    with worlds.living_in(world):
        db.seed(empty)
    ct.save_brand(empty, ED, "Foo, \"Garden\"", "competitor", ["foo\\b", "f, g"], None, "Two\nlines: é")
    ct.add_prompt(empty, ED, "Which \"foo\",\nor bar?", "Z", "New, odd", "learn", 0.35, external_id="x;1", active=0)
    ct.save_label(empty, ED, "foo.example", ct.site_types(empty).having("official")[0], 'Foo, "Garden"', "a, b")
    ct.save_type(empty, ED, "club", "society", "forum")
    ct.save_type_order(empty, ED, ["club", *(t for t in ct.declared_types(empty) if t != "club")])
    ct.set_setting(empty, ED, "schedule", {"every": "36 hours", "start": "2027-01-04T16:45:00+00:00"})
    builders.setting(empty, "actions", {"min_answers": 3, "gone": 1})   # a rule of an earlier release
    ct.save_perspective(empty, ED, world.us)
    ct.add_annotation(empty, ED, "2026-11-03", "yes: no", "gemini")
    changes_dashboards(empty)
    folder, before = write(empty, tmp_path / "out"), everything(empty)
    assert not cx.compare(empty, folder).rows
    assert cx.bring_in(empty, ED, folder, changed=True)[1:] == ([], []) and everything(empty) == before
    texts = cx.files(empty)
    with pytest.MonkeyPatch.context() as mp:
        worlds.configure(mp, folder)
        fresh = db.connect(tmp_path / "fresh.db")
        db.seed(fresh)
        assert cx.files(fresh) == texts and light_words(fresh) == light_words(empty)
        fresh.close()


def light_words(con):
    """What the light analysis reads, but for the brands' ids."""
    brands, labels, roles, words = ct.light_tables(con)
    names = {b[0]: b[1] for b in brands}
    return sorted(b[1:] for b in brands), [(d, t, names.get(b)) for d, t, b in labels], roles, words


def test_an_import_adds_what_is_new_and_changes_only_when_asked(con, folder):
    ct.save_label(con, ED, "here.example", "blog")
    spoil_nothing(folder)
    track(folder)
    with open(folder / "prompts.csv", "a", encoding="utf-8") as f:
        f.write("1000,Z,New,Which new garden?,,orchard_hall,,2\n")
    case = folder / HALL / "eval" / "cases" / "p3-crowded-control.md"
    case.write_text(case.read_text(encoding="utf-8") + "\nMore.", encoding="utf-8")
    before = {k: v for k, v in everything(con).items() if k != "config_changes"}
    state = lambda found: {(r.what, r.key if isinstance(r.key, str) else r.key[2]): r.state for r in found.rows}   # noqa: E731
    assert state(cx.compare(con)) == {
        ("brand", "Rosewood Gardens"): "differs", ("prompt", "What are the best gardens in Valdoria right now?"): "differs",
        ("prompt", "Which new garden?"): "new", ("domain label", "rosewoodgardens.com"): "differs",
        ("domain label", "here.example"): "only in the database", ("site type", "blog"): "differs",
        ("analysis", "orchard_hall"): "differs", ("report", "orchard_hall"): "differs",
        ("test case", "orchard_hall/p3-crowded-control"): "differs", ("schedule", ""): "new",
        ("default perspective", ""): "new", ("action settings", ""): "new", ("note on charts", "A new page"): "new",
        ("note on charts", "The garden: closed"): "new"}
    assert {k: v for k, v in everything(con).items() if k != "config_changes"} == before     # a comparison writes nothing

    _, rows, _ = cx.bring_in(con, "Data team")
    assert {r.what for r in rows} == {"prompt", "schedule", "default perspective", "action settings", "note on charts"}
    assert ct.default_perspective(con) == "River Cabins" and ct.site_types(con)["blog"]["group"] == "editorial"
    number, weight = con.execute("SELECT number, weight FROM prompts WHERE text = 'Which new garden?'").fetchone()
    assert (number, weight) == (1000, 2.0)

    _, rows, effects = cx.bring_in(con, "Data team", changed=True)
    assert {r.what for r in rows} == {"brand", "prompt", "domain label", "site type", "analysis", "report", "test case"}
    assert {r.what for r in cx.compare(con).rows} == {"domain label"}                        # here.example, left alone
    assert ct.site_types(con)["blog"] == {"group": "diaries", "role": "forum"}
    logged = {(r[0], r[1]) for r in con.execute("SELECT table_name, key FROM config_changes WHERE editor = 'Data team'")}
    assert logged >= {("brands", "Rosewood Gardens"), ("domain_labels", "rosewoodgardens.com"), ("domain_types", "blog"),
                      ("analyses", "orchard_hall"), ("settings", "report.orchard_hall"), ("settings", "schedule"),
                      ("settings", "perspective"), ("settings", "actions"),
                      ("eval_cases", "orchard_hall/p3-crowded-control")}
    said = "\n".join(effects)
    assert "Figures change at once" in said and "New answers are read with it: brand, site type, domain label" in said
    assert "orchard_hall: version" in said and "0 " in said


def test_ignored_risks_travel_with_the_report(con, tmp_path):
    report = ct.setting(con, "report.orchard_hall")
    with_them = {**report, "risks": {**report["risks"], "ignore": ["price", "other"]}}
    ct.set_setting(con, ED, "report.orchard_hall", with_them)
    out = write(con, tmp_path / "out")
    assert not cx.compare(con, out).rows
    ct.set_setting(con, ED, "report.orchard_hall", report)
    (row,) = cx.compare(con, out).rows
    assert cx.describe(row) == "report orchard_hall: risks.ignore: none → price, other"
    cx.bring_in(con, ED, out, changed=True)
    assert ct.setting(con, "report.orchard_hall") == with_them


def test_a_reworded_prompt_is_a_new_one_and_a_taken_number_gives_way(con, folder):
    path = folder / "prompts.csv"
    old = "What are the best gardens in Valdoria right now?"
    path.write_text(path.read_text(encoding="utf-8").replace(old, "What are the best gardens in Valdoria?"), encoding="utf-8")
    assert [(r.state, r.key) for r in cx.compare(con).rows if r.what == "prompt"] == [
        ("new", "What are the best gardens in Valdoria?"), ("only in the database", old)]
    cx.bring_in(con, ED)
    assert dict(con.execute("SELECT text, number FROM prompts WHERE text LIKE 'What are the best gardens in Valdoria%'")
                .fetchall()) == {old: 1, "What are the best gardens in Valdoria?": 21}


def test_new_types_take_the_files_place_in_the_order(con, folder):
    path = folder / "tracking.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("  review: {", "  club: {group: society}\n  review: {"),
                    encoding="utf-8")
    cx.bring_in(con, ED)
    order = list(ct.declared_types(con))
    assert order[order.index("club") + 1] == "review"
    assert {r.what for r in cx.compare(con).rows} == {"main analysis"}


def test_a_file_may_name_what_another_brings(con, folder):
    """A new brand, type and analysis, named by a label, a prompt and the perspective of the same import."""
    brands = json.loads((folder / "brands.json").read_text(encoding="utf-8"))
    brands["Foo Garden"] = {"kind": "own_property", "patterns": ["foo garden"]}
    (folder / "brands.json").write_text(json.dumps(brands), encoding="utf-8")
    shutil.copytree(folder / HALL, folder / "analyses" / "another")
    path = folder / "tracking.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace(
        "domain_types:\n", "perspective: Foo Garden\ndomain_types:\n  club: {group: society, role: official}\n"),
        encoding="utf-8")
    for name, line in (("domain_types.csv", "foo.example,club,Foo Garden,desk,"),
                       ("prompts.csv", "21,Z,New,Which foo?,,another,,1")):
        with open(folder / name, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    cx.bring_in(con, ED)
    assert not [r for r in cx.compare(con).rows if r.state != "only in the database"]
    assert ct.labels(con)["foo.example"] == ("club", "Foo Garden") and ct.default_perspective(con) == "Foo Garden"
    with pytest.raises(ct.ConfigError, match="brand 'Bar Garden' is not a tracked brand"):
        (folder / "domain_types.csv").write_text("domain,type,brand,source,note\nbar.example,club,Bar Garden,,\n")
        cx.compare(con, kinds=("labels",))


@pytest.mark.parametrize("name", BAD_FILES)
def test_one_bad_row_and_nothing_is_written(con, folder, name):
    with open(folder / "prompts.csv", "a", encoding="utf-8") as f:
        f.write("21,Z,New,Which new garden?,,,,1\n")
    (folder / name).write_text(BAD_FILES[name][0], encoding="utf-8")
    before = everything(con)
    con.commit()
    with pytest.raises(ct.ConfigError, match=re.escape(BAD_FILES[name][1])):
        cx.bring_in(con, ED, changed=True)
    assert everything(con) == before


def test_a_refused_change_undoes_the_whole_import(con, folder):
    """The files are good; the database refuses one row: its default perspective can't become a competitor."""
    ct.save_perspective(con, ED, "River Cabins")
    with open(folder / "domain_types.csv", "a", encoding="utf-8") as f:
        f.write("new.example,blog,,,\n")
    brands = json.loads((folder / "brands.json").read_text(encoding="utf-8"))
    brands["Foo Garden"] = {"kind": "competitor", "patterns": ["foo garden"]}
    brands["River Cabins"]["kind"] = "competitor"
    (folder / "brands.json").write_text(json.dumps(brands), encoding="utf-8")
    before = everything(con)
    con.commit()
    with pytest.raises(ct.ConfigError, match="'River Cabins' is the default perspective"):
        cx.bring_in(con, ED, changed=True)
    assert everything(con) == before


def test_a_missing_file_is_not_compared(con, folder):
    (folder / "brands.json").unlink()
    found = cx.compare(con)
    assert found.missing == ["brands.json", "dashboards"] and "brand" not in {r.what for r in found.rows}


def test_the_log_does_not_hold_a_test_case(con, folder):
    """The MCP server's role reads the log, and has no right to the cases."""
    case = folder / HALL / "eval" / "cases" / "p3-crowded-control.md"
    case.write_text(case.read_text(encoding="utf-8") + "\nA secret line.", encoding="utf-8")
    cx.bring_in(con, ED, changed=True)
    old, new = con.execute("SELECT old, new FROM config_changes WHERE table_name = 'eval_cases'").fetchone()
    assert set(json.loads(old)) == set(json.loads(new)) == {"content"} and old != new and "secret" not in new


# ---- The command ------------------------------------------------------------------------------------------------------

@pytest.fixture
def run(con, monkeypatch, capsys):
    """run(*args): its output, on the test's database."""
    if not db.is_postgres():
        monkeypatch.setattr(config, "DB_PATH", Path(con.execute("PRAGMA database_list").fetchone()[2]))

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["configuration.py", *map(str, args)])
        con.commit()
        capsys.readouterr()
        configuration.main()
        return capsys.readouterr().out
    return run


def test_the_command_exports_compares_and_imports(con, folder, tmp_path, run):
    out = tmp_path / "out"
    assert "Wrote 1 files" in run("export", "labels", "--to", out)
    assert [p.name for p in out.iterdir()] == ["domain_types.csv"]
    with open(out / "domain_types.csv", "a", encoding="utf-8") as f:
        f.write("new.example,blog,,desk,a new one\n")
    (folder / "domain_types.csv").write_text((out / "domain_types.csv").read_text(encoding="utf-8").replace(
        "rosewoodgardens.com,official,Rosewood Gardens", "rosewoodgardens.com,blog,"), encoding="utf-8")
    said = run("compare", "labels", "--from", folder)
    assert "new      domain label new.example: type blog, note a new one" in said
    assert "differs  domain label rosewoodgardens.com: type: official → blog; brand: Rosewood Gardens → none" in said
    assert "1 new, 1 differ, 0 only in the database" in said and "new.example" not in ct.labels(con)
    said = run("import", "labels", "--from", folder, "--editor", "Data team")
    assert "Added 1, changed 0; 1 differ, changed only with --changed" in said and "New answers are read with it" in said
    assert con.execute("SELECT source FROM domain_labels WHERE domain = 'new.example'").fetchone()[0] == "desk"
    assert "Added 0, changed 1" in run("import", "labels", "--from", folder, "--editor", "Data team", "--changed")
    assert ct.labels(con)["rosewoodgardens.com"] == ("blog", None)
    assert con.execute("SELECT COUNT(*) FROM logs WHERE source = 'configuration'").fetchone()[0] == 2
    (folder / "domain_types.csv").write_text("domain,type,brand,source,note\na.example,shop,,,\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="Nothing changed:\n.*unknown type 'shop'"):
        run("import", "labels", "--from", folder, "--editor", ED)


@pytest.mark.parametrize("args", [["import"], ["import", "--editor", " "], ["compare", "brand"], ["export"],
                                  ["compare", "--from", "/no/such/folder"], []])
def test_the_command_says_what_is_missing(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["configuration.py", *args])
    with pytest.raises(SystemExit) as e:
        configuration.main()
    assert e.value.code == 2


# ---- Dashboards --------------------------------------------------------------------------------------------------------

def board_file(folder, key="mine", text="title: Mine\nmodules:\n- {shows: figure, title: Seen, measures: [visibility]}\n"):
    (folder / "dashboards").mkdir(exist_ok=True)
    (folder / "dashboards" / f"{key}.yaml").write_text(text, encoding="utf-8")


def test_a_new_instance_starts_from_its_own_dashboards_and_one_in_use_reads_none(empty, folder):
    board_file(folder)
    db.seed(empty)
    assert list(dashboards.every(empty)) == ["mine"]
    board_file(folder, "second")
    db.seed(empty)
    assert list(dashboards.every(empty)) == ["mine"]            # read once
    for key, board in {**dashboards.starters(), "mine": None}.items():
        dashboards.put(empty, key, board)
    db.seed(empty)
    assert list(dashboards.every(empty)) == sorted(dashboards.starters())


def test_an_instance_still_without_brands_keeps_what_an_editor_did_to_its_dashboards(empty, folder):
    for name in ("brands.json", "prompts.csv", "domain_types.csv", "tracking.yaml"):
        (folder / name).unlink()
    shutil.rmtree(folder / "analyses")
    dashboards.put(empty, "sources", None)
    ct.log(empty, ED, "dashboards", "sources", {}, None)
    board_file(folder)
    db.seed(empty)
    assert list(dashboards.every(empty)) == ["actions", "overview"]


def test_a_bad_dashboard_stops_a_fresh_start(empty, folder):
    board_file(folder, text="title: Mine\nmodules: []\n")
    with pytest.raises(ct.ConfigError, match="dashboards/mine.yaml: modules: List should have at least 1"):
        db.seed(empty)
    assert list(dashboards.every(empty)) == sorted(dashboards.starters())


def test_the_command_brings_dashboards_in_and_names_the_modules_an_import_would_break(con, folder, run):
    board_file(folder, text=json.dumps({"title": "Mine", "modules": [{**SEEN, "prompts": [1]}]}))
    said = run("compare", "dashboards", "--from", folder)
    assert "new      dashboard mine: Mine, 1 module" in said and "only in the database: dashboard overview" in said
    assert "Modules of the dashboards" not in said
    assert "Added 1" in run("import", "dashboards", "--from", folder, "--editor", "Data team")
    assert dashboards.every(con)["mine"]["modules"] == [{**SEEN, "prompts": [1]}]
    assert con.execute("SELECT editor FROM config_changes WHERE table_name = 'dashboards' AND key = 'mine'").fetchone()[0] == "Data team"
    prompts = folder / "prompts.csv"
    rows_ = list(csv.DictReader(io.StringIO(prompts.read_text(encoding="utf-8"))))
    out = io.StringIO()
    w = csv.DictWriter(out, [*rows_[0], "active"])
    w.writeheader()
    w.writerows({**r, "active": int(r["number"] != "1")} for r in rows_)
    prompts.write_text(out.getvalue(), encoding="utf-8")
    line = "mine, module 1 (Seen: “yes”): prompt 1 is switched off"
    assert line in run("compare", "prompts", "--from", folder)
    assert line not in run("import", "prompts", "--from", folder, "--editor", ED)            # not changed: only said to differ
    assert line in run("import", "prompts", "--from", folder, "--editor", ED, "--changed")
    assert line not in run("compare", "prompts", "--from", folder)                           # already so: nothing new
    board_file(folder, text=json.dumps({"title": "Mine", "modules": [{**SEEN, "shows": "pie"}]}))
    with pytest.raises(SystemExit, match="dashboards/mine.yaml: module 1: shows is one of"):
        run("import", "dashboards", "--from", folder, "--editor", ED)


def test_a_comparison_leaves_a_database_of_the_earlier_schema_as_it_is(con, folder, run):
    older(con)
    for table in ("brand_notes", "eval_cases", "dashboards"):
        con.execute(f"DROP TABLE {table}")
    con.execute("UPDATE schema_version SET version = version - 1")
    con.commit()
    said = run("compare")
    assert "new      test case orchard_hall/p3-crowded-control" in said and "new      page words listing_nouns" in said
    assert not db.has_table(con, "eval_cases") and db.schema_version(con) == db.SCHEMA_VERSION - 1
