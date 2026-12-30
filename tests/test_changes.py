"""Changing things from an assistant: prepare, apply, undo (changes.py), what a preview of a dashboard says and refuses
(dashboards/edits.py). Through the server, with its database role: test_editing_tools.py."""
import json
from datetime import datetime, timedelta, timezone

import metrics_db
import pytest
import test_mcp_content
from conftest import DATABASES, accounts_database
from tool_calls import call

import changes
from dashboards import edits
from figures.fields import CannotAnswer
from operations import setup
from storage import config_tables as ct, dashboards


def module(shows, title="A title", **given):
    return {"shows": shows, "title": title, **given}


SEEN, NOTE = module("figure", "Seen", measures=["visibility"]), module("text", "Read me", text="See [these](/answers).")
ACTIONS = module("actions", "To do")


@pytest.fixture(scope="module", params=DATABASES)
def world(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp("changes")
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


def does(con, tool="edit_dashboard", who="edna", **given):
    """Prepared and applied: the reply of apply_change."""
    return call(con, "apply_change", who, prepared=call(con, tool, who, **given)["prepared"])


# ---- The steps ---------------------------------------------------------------------------------------------------------

def test_a_preview_changes_nothing_and_apply_does_it_with_a_line_in_the_log(con):
    before = dashboards.listed(con)
    said = call(con, "edit_dashboard", dashboard="mine", title="Mine", modules=[SEEN, NOTE])
    assert said["would"] == "create" and dashboards.listed(con) == before and said["module_1"]["rows"] and "module_2" not in said
    done = call(con, "apply_change", prepared=said["prepared"])
    assert done["done"] == "create" and edits.read(con, "mine") == {
        "title": "Mine", "description": None, "weeks": 4, "pinned": False, "position": 4, "modules": [SEEN, NOTE]}
    [line] = call(con, "get_history", section="dashboards", item="mine")["rows"]
    assert (line["change"], line["editor"], line["table"]) == (done["change"], "edna", "dashboards")
    assert setup.before_and_after(con, [done["change"]])[done["change"]] == (None, edits.read(con, "mine"))


def test_a_change_goes_back_and_forth_and_a_deleted_dashboard_comes_back_the_same(con):
    first, was = does(con, dashboard="mine", title="Mine", modules=[SEEN, NOTE]), edits.read(con, "mine")
    renamed = does(con, dashboard="mine", title="Ours", description="All of it.")
    gone = does(con, dashboard="mine", delete=True)
    assert gone["done"] == "delete" and edits.read(con, "mine") is None
    said = call(con, "undo_change", change=renamed["change"])
    assert said["would"] == "create" and [x.split(",")[0] for x in said["also_undone"]] == [f"change {gone['change']}"]
    back = call(con, "apply_change", prepared=said["prepared"])
    assert edits.read(con, "mine") == was
    does(con, "undo_change", change=back["change"])   # the undo is a change too
    assert edits.read(con, "mine") is None
    with pytest.raises(changes.Refused, match="nothing would change"):
        call(con, "undo_change", change=first["change"])


def test_what_was_prepared_is_applied_once_in_time_by_the_same_person_and_on_the_same_state(con):
    def refused(says, number, who="edna"):
        with pytest.raises(changes.Refused, match=says):
            call(con, "apply_change", who, prepared=number)
    one, other = (call(con, "edit_dashboard", dashboard="overview", title=t)["prepared"] for t in ("One", "Other"))
    refused("nothing is prepared under 99999", 99999)
    refused("by someone else", one, "ben")
    call(con, "apply_change", prepared=one)
    refused("applied already", one)
    refused("was changed since", other)
    late = call(con, "edit_dashboard", dashboard="overview", title="Late")["prepared"]

    def aged(**time):
        at = datetime.now(timezone.utc) - timedelta(**time)
        con.execute("UPDATE prepared_changes SET at = ? WHERE id = ?", (at.isoformat(timespec="seconds"), late))
    aged(hours=25)
    refused("more than 24 hours ago", late)
    aged(days=8)
    call(con, "edit_dashboard", dashboard="overview", title="Newer")
    refused("nothing is prepared", late)
    assert edits.read(con, "overview")["title"] == "One"


def test_undoing_what_cant_be_undone_here_is_refused(con):
    with pytest.raises(changes.Refused, match="no change 99999"):
        call(con, "undo_change", change=99999)
    ct.put_annotation(con, "ben", "2026-11-03", "The gate was repainted.")
    line = con.execute("SELECT MAX(id) FROM config_changes").fetchone()[0]
    with pytest.raises(changes.Refused, match="is of annotations"):
        call(con, "undo_change", change=line)


# ---- What a preview of a dashboard says ----------------------------------------------------------------------------------

def test_a_preview_names_each_module_added_changed_moved_and_removed():
    a, b, c, d = (module("actions", t) for t in "abcd")
    said = setup.what_changed({"modules": [a, b, c]}, {"modules": [c, a, {**b, "width": "half"}, d]})
    assert said == ["modules: added “d”, place 4", "modules: moved “c” to place 1", "modules: changed “b”: width: none → half"]
    assert setup.what_changed({"modules": [a, b]}, {"modules": [{**a, "title": "x"}]}) == [
        "modules: removed “b”", "modules: changed “a”: title: a → x"]
    assert setup.what_changed({"modules": [a, a]}, {"modules": [a]}) == ["modules: removed “a”"]


def test_only_what_is_new_or_changed_is_asked_and_shown(con):
    does(con, dashboard="mine", title="Mine", modules=[SEEN, ACTIONS])
    con.execute("UPDATE dashboards SET modules = ? WHERE key = 'mine'", (json.dumps([module("figure", "Old", measures=["gone.x=y"]), SEEN]),))
    said = call(con, "edit_dashboard", dashboard="mine", title="Ours")   # one that broke since stops no other change
    assert said["changes"] == ["title: Mine → Ours"] and "module_1" not in said and "module_2" not in said
    assert {"module_1", "module_2"} <= set(call(con, "undo_change", change=does(con, dashboard="mine", weeks=8, modules=[SEEN])["change"]))


def test_a_copy_a_starter_and_the_place_of_a_new_one(con):
    does(con, dashboard="overview", title="Changed", modules=[SEEN])
    does(con, dashboard="overview", copy_from="starter:overview")
    assert edits.read(con, "overview") == dashboards.starters()["overview"]
    does(con, dashboard="twin", copy_from="overview", title="Twin")
    twin, one = edits.read(con, "twin"), edits.read(con, "overview")
    assert (twin["modules"], twin["title"], twin["pinned"], twin["position"]) == (one["modules"], "Twin", False, 4)
    assert call(con, "edit_dashboard", dashboard="twin", description="")["changes"] == [
        f"description: {one['description']} → none"]


def test_the_preview_says_what_to_be_careful_about(con):
    few = module("breakdown", "Few", measures=["visibility"], by=["engine"])
    nothing = module("answers", "Nothing", words="zeppelin")
    said = call(con, "edit_dashboard", dashboard="first", title="First", pinned=True, position=0, modules=[few, nothing])["be_careful"]
    assert any("would open on first instead of overview" in s for s in said)
    assert any(s.startswith("module 1 (Few): ") and "fewer than 30 answers" in s for s in said)
    assert "module 2 (Nothing): shows nothing with today's data" in said
    assert len(call(con, "edit_dashboard", dashboard="first", title="First", modules=[module(
        "breakdown", measures=["visibility"], by=["engine", "brand"])])["module_1"]["rows"]) == edits.PREVIEWED
    about = module("distribution", "About one", measures=["orchard_hall.prominence"])
    said = call(con, "edit_dashboard", dashboard="first", title="First", modules=[about])["be_careful"]
    assert any("orchard_hall is about Orchard Hall: it can't be answered as seen from another" in s for s in said), said


@pytest.mark.parametrize("given, says", [
    ({"modules": [SEEN]}, "title"), ({"title": "T"}, "needs a title and modules"),
    ({"title": "T", "modules": [SEEN, module("figure", "Bad", measures=["nope"])]}, r"module 2 \(Bad\): unknown measure 'nope'"),
    ({"title": "T", "modules": [module("pie")]}, "module 1: shows is one of"),
    ({"title": "T", "modules": [ACTIONS] * 13}, "at most 12"),
    ({"title": "T", "modules": [module("text", text="[x](https://x.example)")]}, "links to https://x.example"),
    ({"title": "T", "copy_from": "starter:nope"}, "no starter:nope: starter:overview"),
    ({"title": "T", "copy_from": "nope"}, "no dashboard 'nope'"), ({"delete": True}, "no dashboard 'new' to delete"),
    ({"dashboard": "overview", "delete": True, "title": "T"}, "delete goes alone"),
    ({"dashboard": "Not A Key", "title": "T", "modules": [SEEN]}, "lowercase letters"),
    ({"dashboard": "overview", "pinned": True}, "nothing would change"),
])
def test_what_cant_be_is_refused_and_nothing_is_kept(con, given, says):
    with pytest.raises((changes.Refused, CannotAnswer), match=says):
        call(con, "edit_dashboard", **{"dashboard": "new", **given})
    assert con.execute("SELECT COUNT(*) FROM prepared_changes").fetchone()[0] == 0
