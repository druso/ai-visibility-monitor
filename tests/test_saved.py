"""What the dashboards name that the configuration doesn't have any more (figures/saved.py), and where it is said: what needs
attention, the module itself, a preview. Before an import: test_config_files.py."""
import json

import metrics_db
import pytest
import test_mcp_content
from conftest import DATABASES, accounts_database
from tool_calls import call

from dashboards import modules
from figures import basis, saved
from storage import config_tables as ct, dashboards
from storage.config_exchange import CHANGED, NEW, Row

ED = "edna"


@pytest.fixture(scope="module", params=DATABASES)
def world(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp("saved")
    with accounts_database(request.param, folder) as c:
        c.close()
        c = metrics_db.build(folder / "t.db" if request.param == "sqlite" else None)
        test_mcp_content.fill(c)
        c.commit()
        yield c
        c.close()


@pytest.fixture
def con(world):
    yield world
    world.rollback()   # nothing here commits


def module(shows="breakdown", **given):
    return {"shows": shows, "title": "A title", **given}


def store(con, *listed, key="mine"):
    dashboards.put(con, key, {**dashboards.DEFAULTS, "title": "Mine", "modules": list(listed)})


def schema(con, name="orchard_hall"):
    return json.loads(con.execute("SELECT schema FROM current_analyses WHERE name = ?", (name,)).fetchone()[0])


def changed(con, change):
    """A row that gives the analysis another version, its schema changed."""
    new = schema(con)
    change(new["properties"])
    return Row("analysis", "orchard_hall", CHANGED, None, {"version": "next", "config": {}, "prompt": "", "schema": new})


def test_the_starters_and_what_is_there_name_nothing_gone(con):
    store(con, module(measures=["orchard_hall.prominence=key", "orchard_hall.risks"], by=["orchard_hall.sentiment"]),
          module("answers", columns=["orchard_hall.values.nature.quote"], fields=["orchard_hall.values.nature=none"],
                 brand=[basis.US, "Orchard Hall"], prompts=[1], groups=["A"]))
    assert saved.affected(con) == []


def test_a_field_and_a_value_that_an_analysis_would_lose_are_named_wherever_a_module_can_name_them(con):
    store(con, module(measures=["visibility"], by=["orchard_hall.risks"]),
          module("answers", columns=["orchard_hall.risks.quote"], fields=["orchard_hall.prominence=passing"]),
          module("figure", measures=["orchard_hall.prominence=key"]))

    def lose(props):
        del props["risks"]
        props["prominence"]["enum"].remove("passing")
    row = changed(con, lose)
    assert saved.affected(con) == []   # asking changes nothing
    assert [(x["dashboard"], x["module"], x["gone"]) for x in saved.affected(con, [row])] == [
        ("mine", 1, "orchard_hall in use has no field risks"),
        ("mine", 2, "orchard_hall.prominence in use has no value passing; orchard_hall in use has no field risks.quote")]


def test_a_brand_a_prompt_and_a_group_are_named_when_they_go(con):
    store(con, module(measures=["visibility"], by=["engine"], brand=["Elm Lodge"], prompts=[1, 999], groups=["A", "ZZ"]))
    [one] = saved.affected(con)
    assert one["gone"] == "brand Elm Lodge isn't tracked; prompt group ZZ isn't there; prompt 999 isn't there"
    text, group = con.execute("SELECT text, group_code FROM prompts WHERE number = 1").fetchone()
    off = Row("prompt", text, CHANGED, None, {"number": 5000, "group_code": group, "active": 0})   # a row keeps its number
    new = [Row("brand", "Elm Lodge", NEW, None, {}), Row("prompt", "New?", NEW, None, {"number": 999, "group_code": "ZZ", "active": 1})]
    assert [x["gone"] for x in saved.affected(con, [off, *new])] == ["prompt 1 is switched off"]
    con.execute("UPDATE prompts SET active = 0 WHERE group_code = 'A'")
    assert "prompt group A is switched off" in saved.affected(con)[0]["gone"]


def test_a_dashboard_that_would_come_in_is_read_too(con):
    board = {**dashboards.DEFAULTS, "title": "New", "modules": [module("figure", measures=["nope.x=y"])]}
    assert saved.affected(con, [Row("dashboard", "new", NEW, None, board)]) == [
        {"dashboard": "new", "module": 1, "title": "A title", "gone": "there is no analysis nope"}]


def lose_passing(con):
    """A new version of the analysis in use, without a value."""
    r = con.execute("SELECT config, prompt FROM current_analyses WHERE name = 'orchard_hall'").fetchone()
    new = schema(con)
    new["properties"]["prominence"]["enum"].remove("passing")
    ct.put_analysis(con, ED, "orchard_hall", "next", json.loads(r["config"]), r["prompt"], new)


def test_what_is_gone_is_said_for_review_in_its_module_and_in_a_preview(con):
    kept, lost = (module("figure", measures=[f"orchard_hall.prominence={v}"]) for v in ("key", "passing"))
    lose_passing(con)
    store(con, kept, lost)
    says = "orchard_hall.prominence in use has no value passing"
    review = call(con, "get_config", section="dashboards", show="to_review")
    assert review["to_review"] == ["1 module names what the configuration doesn't have any more."]
    assert review["rows"] == [{"dashboard": "mine", "module": 2, "title": "A title", "gone": says}]
    assert call(con, "get_config")["sections"]["dashboards"] == review["to_review"]
    out = call(con, "get_dashboard", dashboard="mine", figures=True)
    assert out[modules.GONE] == {"module_2": [says]} and "problem" not in out["module_2"]   # past answers still count
    assert call(con, "get_dashboard", dashboard="mine", module=2)[modules.GONE] == [says]
    said = call(con, "edit_dashboard", dashboard="other", title="Other", modules=[lost])["be_careful"]
    assert f"module 1 (A title): {says}" in said


def test_the_section_lists_the_dashboards_and_who_changed_them(con):
    does = call(con, "edit_dashboard", ED, dashboard="overview", title="Ours")["prepared"]
    call(con, "apply_change", ED, prepared=does)
    rows = {r["dashboard"]: r for r in call(con, "get_config", section="dashboards")["rows"]}
    assert set(rows) == set(dashboards.starters()) and rows["overview"]["last_changed"].endswith("by edna")
    [one] = call(con, "get_config", section="dashboards", item="sources")["rows"]
    assert one["title"] == "Sources" and one.get("last_changed") is None


def test_a_preview_says_for_which_of_our_brands_our_sites_mean_nothing(con):
    cites = module("figure", measures=["domain_citation_rate"])
    said = "\n".join(call(con, "edit_dashboard", dashboard="mine", title="Mine", modules=[cites])["be_careful"])
    assert "domain_citation_rate means nothing as seen from " in said and "The Gatehouse: no site is labelled as theirs" in said
    assert "Orchard Hall" not in said and basis.US not in said
    seen = call(con, "edit_dashboard", dashboard="mine", title="Mine", modules=[module("figure", measures=["visibility"])])
    assert "means nothing" not in str(seen.get("be_careful"))
    con.execute("DELETE FROM domain_labels")
    assert basis.without_a_site(con)[:1] == [basis.US] and "Orchard Hall" in basis.without_a_site(con)
