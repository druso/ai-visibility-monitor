"""The configuration tables (storage/config_tables.py): edits, their checks and their log. On a temporary SQLite
database."""
import json
import re
from datetime import date

import builders
import pytest

import config
import worlds
from llm import definitions, flatten, triggers
from storage import config_tables as ct
from storage import config_files, db, schedule
from tasks import analyse

ED = "Tester"


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.seed(c)
    yield c
    c.close()


def add_answer(con, text, prompt_number=1):
    rid = builders.answer(con, builders.collection(con), prompt_number, text=text)
    con.commit()
    return rid


def brands_of(con, answer_id):
    return {r[0] for r in con.execute("SELECT b.name FROM mentions m JOIN brands b ON b.id = m.brand_id "
                                      "WHERE m.answer_id = ?", (answer_id,))}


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
    assert log[0] == (ED, "brands", "Foo Garden", None, {"name": "Foo Garden", "kind": "competitor",
                                                                   "patterns": ["foo garden"], "note": None})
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
    for name in ("Orchard Hall", "River Cabins", None):            # own and own_property
        ct.save_perspective(con, ED, name)
        assert ct.default_perspective(con) == name
    for name, says in (("Nobody", "no tracked brand"), ("Rosewood Gardens", "a competitor")):
        with pytest.raises(ct.ConfigError, match=f"'{name}' is {says}"):
            ct.save_perspective(con, ED, name)
        with monkeypatch.context() as mp, pytest.raises(ct.ConfigError, match=f"'{name}' is {says}"):
            worlds.opens_on(mp, name)                              # in the table all the same: no other "us" is read
            ct.default_perspective(con)
    assert [r[2:] for r in changes(con)] == [("perspective", None, "Orchard Hall"),
                                             ("perspective", "Orchard Hall", "River Cabins"),
                                             ("perspective", "River Cabins", None)]


def test_the_default_perspective_follows_a_rename(con):
    ct.save_perspective(con, ED, "River Cabins")
    ct.save_brand(con, ED, "Riverside Cabins", "own_property", ["river cabins"], old_name="River Cabins")
    assert ct.default_perspective(con) == "Riverside Cabins"


def test_the_default_perspective_cant_be_deleted_or_made_a_competitor(con):
    ct.save_perspective(con, ED, "River Cabins")
    with pytest.raises(ct.ConfigError, match="default perspective"):
        ct.delete_brand(con, ED, "River Cabins")
    with pytest.raises(ct.ConfigError, match="default perspective"):
        ct.save_brand(con, ED, "River Cabins", "competitor", ["river cabins"], old_name="River Cabins")
    ct.save_brand(con, ED, "River Cabins", "own", ["river cabins"], old_name="River Cabins")   # still ours: allowed
    ct.save_brand(con, ED, "Linden Hotel", "competitor", ["linden hotel"], old_name="Linden Hotel")   # another brand
    ct.delete_brand(con, ED, "Linden Hotel")
    ct.save_perspective(con, ED, None)
    ct.delete_brand(con, ED, "River Cabins")


def test_a_note_is_part_of_its_brand(con):
    ct.save_brand(con, ED, "Rosewood Gardens", "competitor", ["rosewood gardens"], "Rosewood Gardens", "Opened in May")
    ct.save_brand(con, ED, "Rose", "competitor", ["rosewood gardens"], "Rosewood Gardens", "Opened in May")
    assert ct.brand_notes(con) == {"Rose": "Opened in May"} and changes(con)[-1][4]["note"] == "Opened in May"
    ct.save_brand(con, ED, "Rose", "competitor", ["rosewood gardens"], "Rose")
    assert ct.brand_notes(con) == {} and changes(con)[-1][3]["note"] == "Opened in May"


# ---- Site types and page words ---------------------------------------------------------------------------------------

def test_a_site_type_is_declared_changed_and_taken_back(con):
    before = ct.site_types(con)
    ct.save_type(con, ED, "club", "society", "forum")
    assert ct.site_types(con)["club"] == {"group": "society", "role": "forum"}
    assert list(ct.declared_types(con))[-1] == "club" and ct.site_types(con).groups()[-2:] == ["society", "other"]
    ct.save_type_order(con, ED, ["club", *(t for t in ct.declared_types(con) if t != "club")])
    assert ct.site_types(con).groups()[0] == "society"
    ct.save_label(con, ED, "club.example", "club")
    with pytest.raises(ct.ConfigError, match="1 domain label has the type 'club'"):
        ct.delete_type(con, ED, "club")
    ct.save_label(con, ED, "club.example", "blog")
    ct.delete_type(con, ED, "club")
    assert ct.site_types(con) == before and list(ct.site_types(con)) == list(before)
    assert [r[1:3] for r in changes(con) if r[1] == "domain_types"] == [("domain_types", "club")] * 2


@pytest.mark.parametrize("name, group, role, says", [
    ("Club", "society", None, "a lower-case word"), ("club", "", None, "needs a group"),
    ("club", "society", "park", "role must be one of"), ("club", "ours", None, "is no group"),
    ("unclassified", "society", None, "is the core's")])
def test_a_site_type_the_rules_refuse(con, name, group, role, says):
    with pytest.raises(ct.ConfigError, match=says):
        ct.save_type(con, ED, name, group, role)
    assert not changes(con)


def test_a_roles_own_type_stays_and_keeps_its_role(con):
    with pytest.raises(ct.ConfigError, match="role's own type"):
        ct.delete_type(con, ED, "forum")
    ct.save_type(con, ED, "forum", "community", "social")
    assert ct.site_types(con)["forum"] == {"group": "community", "role": "forum"}


def test_the_order_names_every_declared_type(con):
    with pytest.raises(ct.ConfigError, match="every declared type once"):
        ct.save_type_order(con, ED, ["blog"])


def test_page_words_are_checked(con):
    with pytest.raises(ct.ConfigError, match="page_words.listing_nouns: False is not"):
        ct.set_setting(con, ED, "page_words", {"listing_nouns": [False]})
    ct.set_setting(con, ED, "page_words", {"listing_nouns": ["orchards"]})
    assert ct.page_words(con) == {**config.PAGE_WORDS, "listing_nouns": ["orchards"]}


def test_a_new_prompt_is_branded_from_our_brands_and_switched_on(con):
    pid = ct.add_prompt(con, ED, "Is Linden Hotel worth it?", "Z", "New", weight=1.5, analyses=["orchard_hall"])
    row = con.execute("SELECT number, weight FROM prompts WHERE id = ?", (pid,)).fetchone()
    assert tuple(row) == (21, 1.5) and pid in ct.prompts_naming(con)
    assert ct.switched_on_since(con, "orchard_hall")[pid] is None                # with the prompt itself
    with pytest.raises(ct.ConfigError, match="exists already"):
        ct.add_prompt(con, ED, "Is Linden Hotel worth it?", "Z", "New")


# ---- Analyses ------------------------------------------------------------------------------------------------------

def test_triggers_check_brands_against_the_names_passed_in():
    triggers.check("trigger", {"brands": ["Foo Garden"]}, allow_always=True, brand_names=["Foo Garden"])
    triggers.check("trigger", {"brands": ["Anything"]}, allow_always=True)   # no names: not checked
    with pytest.raises(ValueError, match="unknown brands"):
        triggers.check("trigger", {"brands": ["Orchard Hall"]}, allow_always=True, brand_names=["Foo Garden"])


def test_a_definition_is_checked_against_the_brands_table(con):
    ct.save_brand(con, ED, "Foo Garden", "competitor", ["foo garden"])
    d = definitions.load(config.ANALYSES_DIR / "orchard_hall", brand_names=ct.brand_names(con))
    cfg = dict(d["config"], trigger={"brands": ["Foo Garden"]})
    new = definitions.from_parts("orchard_hall", cfg, d["prompt"], d["schema"], brand_names=ct.brand_names(con))
    assert ct.save_analysis(con, ED, "orchard_hall", new["version"], cfg, new["prompt"], new["schema"])
    assert analyse.definition(con, "orchard_hall")["config"]["trigger"] == {"brands": ["Foo Garden"]}
    assert not ct.save_analysis(con, ED, "orchard_hall", new["version"], cfg, new["prompt"], new["schema"])


# ---- Settings ------------------------------------------------------------------------------------------------------

def test_the_rhythm_is_a_logged_setting_with_a_default(con, monkeypatch):
    assert schedule.collect_every(con) == "7 days" and schedule.rhythm(con).start is None   # no setting: the default
    schedule.save(con, "tester", "3 days", "2026-11-02 17:45")
    assert ct.setting(con, "schedule") == {"every": "3 days", "start": "2026-11-02T17:45:00+00:00"}
    assert con.execute("SELECT editor FROM config_changes WHERE key = 'schedule'").fetchone()[0] == "tester"
    monkeypatch.setattr(config, "SCHEDULE", {"every": "1 day", "start": None})
    assert schedule.collect_every(con) == "3 days"   # the app's wins
    for every, start, name in (("0 days", None, "every"), ("often", None, "every"), ("1 day", "monday", "start")):
        with pytest.raises(ct.ConfigError, match=f"^{name} must be"):
            schedule.save(con, "tester", every, start)
    schedule.save(con, "tester", "1 hour")
    assert schedule.phrase(con) == "every hour" and schedule.rhythm(con).start is None


def test_report_and_explain_settings_are_checked(con):
    """A bad report.<name> or explain.<name> is refused on save; one saved before the check reads as missing."""
    folder = config.ANALYSES_DIR / "orchard_hall"
    assert config_files.read_folder_setting(folder, "report") == (ct.setting(con, "report.orchard_hall"), [])
    assert config_files.read_folder_setting(folder, "explain") == (ct.setting(con, "explain.orchard_hall"), [])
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
        ct.set_setting(con, ED, "report.orchard_hall", {"headline": {"field": "mood", "value": "good"}}, fields)
    con.execute("UPDATE settings SET value = ? WHERE key = 'report.orchard_hall'", (json.dumps({"headline": "x"}),))
    assert ct.checked_setting(con, "report.orchard_hall") is None
    ct.set_setting(con, ED, "actions", {"min_answers": 2})        # other settings are not checked here
