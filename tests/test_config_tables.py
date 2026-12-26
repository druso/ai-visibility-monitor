"""The configuration tables (storage/config_tables.py): seeding, the downloads round trip, edits and their log,
rebuild on change (analysis.apply_config()), backfill requests. On a temporary SQLite database."""
import csv
import io
import json
import re
import shutil
import zipfile
from datetime import date

import pytest

import analysis
import config
from conftest import DATABASES, database
from llm import definitions, flatten, triggers
from storage import config_tables as ct
from storage import db
from tasks import analyse

ED = "Tester"


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    analyse.sync_definitions(c)
    yield c
    c.close()


def add_answer(con, text, prompt_number=1):
    run = con.execute("INSERT INTO runs (run_date, provider, started_at) VALUES ('2026-11-02', 'oxylabs', "
                      "'2026-11-02T10:00:00') RETURNING id").fetchone()[0]
    pid = con.execute("SELECT id FROM prompts WHERE number = ?", (prompt_number,)).fetchone()[0]
    rid = con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, status, answer_md) "
                      "VALUES (?,?,'chatgpt','US','done',?) RETURNING id", (run, pid, text)).fetchone()[0]
    con.commit()
    return rid


def brands_of(con, response_id):
    return {r[0] for r in con.execute("SELECT b.name FROM mentions m JOIN brands b ON b.id = m.brand_id "
                                      "WHERE m.response_id = ?", (response_id,))}


# ---- Seeding and downloads -----------------------------------------------------------------------------------------

def test_seed_fills_empty_tables_from_the_files(con):
    assert {b["name"]: (b["kind"], b["patterns"]) for b in ct.brands(con)} == ct.read_brands_file()
    assert con.execute("SELECT COUNT(*) FROM prompts").fetchone()[0] == 20
    assert ct.labels(con) == ct.read_labels_file()
    assert ct.setting(con, "actions") is None and ct.actions_settings(con) == ct.ACTION_DEFAULTS
    assert ct.setting(con, "report.orchard_hall")["headline"] == {"field": "prominence", "value": "key",
                                                                  "label": "Key rate", "weak": ["passing"]}
    assert "natural origin" in ct.setting(con, "explain.orchard_hall")["values"]["keys"]["nature"]


def test_a_repeated_prompt_number_is_refused_naming_both_lines(tmp_path):
    path = tmp_path / "prompts.csv"
    head = "number,group_code,group_name,text,external_id,analyses\n"
    path.write_text(head + "1,A,G,First garden?,,\n2,A,G,Second garden?,,\n\n1,B,G,Third garden?,,\n")
    with pytest.raises(ValueError, match=r"prompts\.csv, line 5: prompt number 1 is already on line 2"):
        ct.read_prompts_file(path)
    path.write_text(head + '1,A,G,"First\ngarden?",,\n2,A,G,Second garden?,,\n1,B,G,"Third\n\ngarden?",,\n')
    with pytest.raises(ValueError, match=r"line 5: prompt number 1 is already on line 2"):   # where each starts
        ct.read_prompts_file(path)
    path.write_text(head + "1,A,G,First garden?,,\n2,A,G,Second garden?,,\n")
    assert [r["number"] for r in ct.read_prompts_file(path)] == [1, 2]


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
    "analyses/orchard_hall/report.yaml": ("", "orchard_hall/report.yaml: "),
    "analyses/orchard_hall/explain.yaml": ("- a list", "orchard_hall/explain.yaml: "),
}
SEEDED = ("brands", "prompts", "prompt_analyses", "domain_labels", "settings")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A copy of the test configuration as the one the seed reads, to spoil."""
    copy = shutil.copytree(config.CONFIG_DIR, tmp_path / "config")
    for name in ("BRANDS_FILE", "PROMPTS_FILE", "DOMAIN_TYPES_FILE", "ANALYSES_DIR"):
        monkeypatch.setattr(config, name, copy / getattr(config, name).name)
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
    ("brands.json", "DELETE FROM brands"), ("prompts.csv", "DELETE FROM prompts"),
    ("domain_types.csv", "DELETE FROM domain_labels"),
    ("analyses/orchard_hall/report.yaml", "DELETE FROM settings WHERE key = 'report.orchard_hall'"),
    ("analyses/orchard_hall/explain.yaml", "DELETE FROM settings WHERE key = 'explain.orchard_hall'")])
def test_a_database_in_use_goes_on_without_a_bad_file(empty, folder, capsys, name, clear):
    db.seed(empty)
    if name == "prompts.csv":
        empty.execute("DELETE FROM prompt_analyses")
    empty.execute(clear)
    empty.commit()
    before, (text, message) = rows(empty), BAD_FILES[name]
    (folder / name).write_text(text, encoding="utf-8")
    assert db.seed(empty) == 0
    out = capsys.readouterr().out
    assert out.count("Not loaded: ") == 1 and message in out and rows(empty) == before
    shutil.copy(config.CONFIG_DIR / name, folder / name)      # corrected: loaded by the next seed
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


def test_what_json_cannot_hold_is_refused_on_save_but_not_on_read(con):
    for value, says in (({"values": {"values": {True: "good"}}}, "values.values: the key True must be a text"),
                        ({"values": {"text": "a", "since": date(2026, 1, 1)}}, "values.since: 2026-01-01 can't be"),
                        ({"values": {"n": float("nan")}}, "values.n: nan can't be stored")):
        with pytest.raises(ct.ConfigError, match=re.escape(says)):
            ct.set_setting(con, ED, "explain.orchard_hall", value)
    con.execute("UPDATE settings SET value = '{\"values\": {\"n\": NaN}}' WHERE key = 'explain.orchard_hall'")
    assert ct.checked_setting(con, "explain.orchard_hall")        # stored before the rule: read by its form alone


def test_a_prompt_the_database_cannot_hold_is_refused(con):
    for weight in (1e300, 1e-50, 0, "x"):
        with pytest.raises(ct.ConfigError, match="weight must be a number"):
            ct.add_prompt(con, ED, "A new garden?", "Z", "New", weight=weight)
        with pytest.raises(ct.ConfigError, match="weight must be a number"):
            ct.update_prompt(con, ED, 1, weight=weight)


def test_downloads_round_trip_to_the_seed_files(con):
    rows = list(csv.DictReader(io.StringIO(ct.prompts_csv(con))))
    seed = list(csv.DictReader(open(config.PROMPTS_FILE, encoding="utf-8")))
    assert [{k: r[k] for k in seed[0]} for r in rows] == seed
    assert {r["weight"] for r in rows} == {"1"}
    labels = list(csv.DictReader(io.StringIO(ct.domain_types_csv(con))))
    assert sorted(labels, key=lambda r: r["domain"]) == sorted(
        csv.DictReader(open(config.DOMAIN_TYPES_FILE, encoding="utf-8")), key=lambda r: r["domain"].lower())
    assert json.loads(ct.brands_json(con)) == json.loads(config.BRANDS_FILE.read_text(encoding="utf-8"))


def test_the_analysis_zip_is_a_valid_folder(con, tmp_path):
    with zipfile.ZipFile(io.BytesIO(ct.analysis_zip(con, "orchard_hall"))) as z:
        z.extractall(tmp_path)
    folder = definitions.load(tmp_path / "orchard_hall", brand_names=ct.brand_names(con))
    assert folder["version"] == definitions.load(definitions.ROOT / "orchard_hall")["version"]
    assert (tmp_path / "orchard_hall" / "report.yaml").exists() and (tmp_path / "orchard_hall" / "explain.yaml").exists()


# ---- Edits and the log ---------------------------------------------------------------------------------------------

def changes(con):
    return [(r["editor"], r["table_name"], r["key"], json.loads(r["old"]) if r["old"] else None,
             json.loads(r["new"]) if r["new"] else None)
            for r in con.execute("SELECT * FROM config_changes ORDER BY id")]


def test_every_edit_is_logged_with_before_and_after(con):
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"])
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"], old_name="Foo Garden")   # no change: no row
    ct.set_setting(con, ED, "actions", {"min_answers": 3})
    ct.update_prompt(con, ED, 1, weight=2.0)
    log = changes(con)
    assert log[0] == (ED, "brands", "Foo Garden", None, {"name": "Foo Garden", "kind": "competitor", "patterns": ["foo garden"]})
    assert log[1][1:3] == ("settings", "actions") and log[1][4] == {"min_answers": 3}
    assert log[2] == (ED, "prompts", "1", {"weight": 1.0}, {"weight": 2.0})
    assert len(log) == 3
    assert ct.actions_settings(con)["min_answers"] == 3 and ct.actions_settings(con)["levers"]["seo_gap"] == 0.4


def test_an_edit_needs_an_editor_and_valid_values(con):
    with pytest.raises(ct.ConfigError, match="editor"):
        ct.save_brand(con, " ", "Foo Garden", "competitor", ["foo"])
    with pytest.raises(ct.ConfigError, match="not a valid regular expression"):
        ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo("])
    with pytest.raises(ct.ConfigError, match="not a tracked brand"):
        ct.save_label(con, ED, "foo.eu", "official", "Nope")
    with pytest.raises(ct.ConfigError, match="weight"):
        ct.update_prompt(con, ED, 1, weight=0)
    with pytest.raises(ct.ConfigError, match="cannot edit"):
        ct.update_prompt(con, ED, 1, text="Reworded?")


def test_a_rename_is_refused_while_an_analysis_names_the_brand(con):
    with pytest.raises(ct.ConfigError, match="orchard_hall"):
        ct.save_brand(con, ED, "OH", "own", ["orchard hall"], old_name="Orchard Hall")
    with pytest.raises(ct.ConfigError, match="orchard_hall"):
        ct.delete_brand(con, ED, "Orchard Hall")


def test_a_rename_carries_over_to_the_labels_and_maps_old_names(con):
    ct.save_brand(con, ED, "Rosewood Gardens Ellerton", "competitor", ["rosewood gardens"], old_name="Rosewood Gardens")
    assert ct.labels(con)["rosewoodgardens.com"] == ("official", "Rosewood Gardens Ellerton")
    ct.save_brand(con, ED, "Rose", "competitor", ["rosewood gardens"], old_name="Rosewood Gardens Ellerton")
    assert ct.renamed_brands(con) == {"Rosewood Gardens": "Rose", "Rosewood Gardens Ellerton": "Rose"}


def test_the_default_perspective_is_one_of_our_brands(con, monkeypatch):
    assert ct.default_perspective(con) is None                    # unset: our brands as one
    for name in ("Orchard Hall", "River Cabins"):                  # own and own_property
        monkeypatch.setattr(config, "PERSPECTIVE", name)
        assert ct.default_perspective(con) == name
    for name, says in (("Nobody", "which is no brand"), ("Rosewood Gardens", "which is a brand of kind competitor")):
        monkeypatch.setattr(config, "PERSPECTIVE", name)
        with pytest.raises(ct.ConfigError, match=f"perspective: '{name}', {says}"):
            ct.default_perspective(con)


def test_the_default_perspective_follows_a_rename(con, monkeypatch):
    monkeypatch.setattr(config, "PERSPECTIVE", "River Cabins")
    ct.save_brand(con, ED, "Riverside Cabins", "own_property", ["river cabins"], old_name="River Cabins")
    assert ct.default_perspective(con) == "Riverside Cabins"


def test_the_default_perspective_cant_be_deleted_or_made_a_competitor(con, monkeypatch):
    monkeypatch.setattr(config, "PERSPECTIVE", "River Cabins")
    with pytest.raises(ct.ConfigError, match="default perspective"):
        ct.delete_brand(con, ED, "River Cabins")
    with pytest.raises(ct.ConfigError, match="default perspective"):
        ct.save_brand(con, ED, "River Cabins", "competitor", ["river cabins"], old_name="River Cabins")
    ct.save_brand(con, ED, "River Cabins", "own", ["river cabins"], old_name="River Cabins")   # still ours: allowed
    ct.save_brand(con, ED, "Linden Hotel", "competitor", ["linden hotel"], old_name="Linden Hotel")   # another brand
    ct.delete_brand(con, ED, "Linden Hotel")
    monkeypatch.setattr(config, "PERSPECTIVE", None)
    ct.delete_brand(con, ED, "River Cabins")


def test_a_new_prompt_is_branded_from_our_brands_and_switched_on(con):
    pid = ct.add_prompt(con, ED, "Is Linden Hotel worth it?", "Z", "New", weight=1.5, analyses=["orchard_hall"])
    row = con.execute("SELECT number, branded, weight FROM prompts WHERE id = ?", (pid,)).fetchone()
    assert tuple(row) == (21, 1, 1.5)
    assert con.execute("SELECT since FROM prompt_analyses WHERE prompt_id = ?", (pid,)).fetchone()[0] == ct.today()
    with pytest.raises(ct.ConfigError, match="exists already"):
        ct.add_prompt(con, ED, "Is Linden Hotel worth it?", "Z", "New")


# ---- Rebuild on change ---------------------------------------------------------------------------------------------

def test_a_brand_edit_rebuilds_mentions_pages_and_branded(con):
    analysis.apply_config(con)
    rid = add_answer(con, "Try Foo Garden, then the Orchard Hall.")
    page = con.execute("INSERT INTO pages (url_key, url, domain, first_seen) VALUES ('a.eu/x', 'https://a.eu/x', "
                       "'a.eu', '2026-11-02') RETURNING id").fetchone()[0]
    con.execute("INSERT INTO page_versions (page_id, fetched_at, content_hash, word_count, text_md, route) "
                "VALUES (?, '2026-11-03', 'h', 3, 'Foo Garden is lovely', 'direct')", (page,))
    con.commit()
    analysis.apply_config(con)
    assert brands_of(con, rid) == {"Orchard Hall"} and not analysis.config_changed(con)

    ct.save_brand(con, ED, "Foo Garden", "own_property", ["foo garden"])
    con.execute("UPDATE prompts SET text = 'Is Foo Garden good?' WHERE number = 1")   # a test shortcut: never in the app
    con.commit()
    assert analysis.config_changed(con)
    counts = analysis.apply_config(con)
    assert brands_of(con, rid) == {"Foo Garden", "Orchard Hall"}
    assert con.execute("SELECT COUNT(*) FROM page_mentions").fetchone()[0] == 1
    assert counts["branded_changed"] == 1
    assert not analysis.config_changed(con)


def test_a_label_edit_changes_the_config_version(con):
    v = ct.config_version(con)
    ct.save_label(con, ED, "example.eu", "review")
    assert ct.config_version(con) != v


# ---- Analyses ------------------------------------------------------------------------------------------------------

def test_triggers_check_brands_against_the_names_passed_in():
    triggers.check("trigger", {"brands": ["Foo Garden"]}, allow_always=True, brand_names=["Foo Garden"])
    triggers.check("trigger", {"brands": ["Anything"]}, allow_always=True)   # no names: not checked
    with pytest.raises(ValueError, match="unknown brands"):
        triggers.check("trigger", {"brands": ["Orchard Hall"]}, allow_always=True, brand_names=["Foo Garden"])


def test_a_definition_is_checked_against_the_brands_table(con):
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"])
    d = definitions.load(definitions.ROOT / "orchard_hall", brand_names=ct.brand_names(con))
    cfg = dict(d["config"], trigger={"brands": ["Foo Garden"]})
    new = definitions.from_parts("orchard_hall", cfg, d["prompt"], d["schema"], brand_names=ct.brand_names(con))
    assert ct.save_analysis(con, ED, "orchard_hall", new["version"], cfg, new["prompt"], new["schema"])
    assert analyse.definition(con, "orchard_hall")["config"]["trigger"] == {"brands": ["Foo Garden"]}
    assert not ct.save_analysis(con, ED, "orchard_hall", new["version"], cfg, new["prompt"], new["schema"])


def test_a_backfill_request_is_queued_by_the_tick(con):
    analysis.apply_config(con)
    con.execute("UPDATE responses SET extracted_hash = 'x'")
    rid = add_answer(con, "The Orchard Hall is lovely.")
    con.execute("UPDATE responses SET extracted_hash = 'x' WHERE id = ?", (rid,))
    analysis.apply_config(con)
    req = ct.request_backfill(con, ED, "orchard_hall", prompt_ids=[1], date_from="2026-11-01")
    assert analyse.run_backfills(con) == {req: {"new": 1, "failed": 0, "older": 0}}
    assert con.execute("SELECT item_key FROM jobs").fetchone()[0] == f"orchard_hall:{rid}:{analyse.answer_hash('The Orchard Hall is lovely.')}"
    assert analyse.run_backfills(con) == {}
    assert con.execute("SELECT n_queued FROM analysis_backfills").fetchone()[0] == 1


# ---- Settings ------------------------------------------------------------------------------------------------------

def test_the_collection_interval_is_a_logged_setting_with_a_default(con):
    assert ct.collect_every_days(con) == config.SCHEDULE["collect_every_s"] // 86400   # no setting: the default
    ct.set_collect_every_days(con, "tester", 3)
    assert ct.collect_every_days(con) == 3
    assert con.execute("SELECT editor FROM config_changes WHERE key = 'schedule'").fetchone()[0] == "tester"
    for bad in (0, 61, "often"):
        with pytest.raises(ct.ConfigError):
            ct.set_collect_every_days(con, "tester", bad)


def test_report_and_explain_settings_are_checked(con):
    """A bad report.<name> or explain.<name> is refused on save; one saved before the check reads as missing."""
    folder = config.ANALYSES_DIR / "orchard_hall"
    assert ct.read_folder_setting(folder, "report") == (ct.setting(con, "report.orchard_hall"), [])
    assert ct.read_folder_setting(folder, "explain") == (ct.setting(con, "explain.orchard_hall"), [])
    with pytest.raises(ct.ConfigError, match="headline must be a mapping"):
        ct.set_setting(con, ED, "report.orchard_hall", {"headline": "prominence"})
    with pytest.raises(ct.ConfigError, match="headline needs value"):
        ct.set_setting(con, ED, "report.orchard_hall", {"headline": {"field": "prominence"}})
    ct.set_setting(con, ED, "report.orchard_hall", {"headlines": {"field": "x", "value": "y"}})   # another version's
    stored = ct.checked_setting(con, "report.orchard_hall")
    assert ct.report_warnings(stored) == ["unknown section 'headlines', ignored"]
    with pytest.raises(ct.ConfigError, match="values must be a mapping"):
        ct.set_setting(con, ED, "explain.orchard_hall", {"prominence": {"values": ["key"]}})
    fields = flatten.fields(definitions.load(config.ANALYSES_DIR / "orchard_hall")["schema"])
    with pytest.raises(ct.ConfigError, match="mood"):           # the app knows the schema
        ct.set_setting(con, ED, "report.orchard_hall", {"tone": {"field": "mood"}}, fields)
    con.execute("UPDATE settings SET value = ? WHERE key = 'report.orchard_hall'", (json.dumps({"headline": "x"}),))
    assert ct.checked_setting(con, "report.orchard_hall") is None
    ct.set_setting(con, ED, "actions", {"min_answers": 2})        # other settings are not checked here
