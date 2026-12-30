"""What every MCP reply has in common (questions/reply.py) and the inputs the tools share (figures/inputs.py)."""
import json

import metrics_db
import pandas as pd
import pytest
import worlds

from figures import basis, fields, inputs
from questions import reply
from questions.reply import Invalid
from storage import db


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    c = metrics_db.build(tmp_path_factory.mktemp("reply") / "t.db")
    yield c
    c.close()


def shown(out):
    return json.loads(reply.render(out)[0])


# ---- Rows and length -------------------------------------------------------------------------------------------------

def test_a_reply_that_is_too_long_loses_rows_and_says_where_to_go_on():
    data = [{"n": i, "text": "x" * 200} for i in range(300)]
    seen, start = [], 0
    while start is not None:
        text, _ = reply.render({"us": "Our brands", "rows": reply.rows(data, 500, start)})
        assert len(text) <= reply.MAX_CHARS
        out = json.loads(text)
        assert out["total"] == 300 and out["given"] == len(out["rows"]) > 1
        seen += [r["n"] for r in out["rows"]]
        start = out.get("next_from")
    assert seen == list(range(300))   # every row, once


def test_the_limit_and_the_start_choose_the_rows():
    df = pd.DataFrame({"n": range(5), "none": None})
    assert shown({"rows": reply.rows(df, 2, 1)}) == {"rows": [{"n": 1}, {"n": 2}], "given": 2, "total": 5, "next_from": 3}
    assert shown({"rows": reply.rows(df, 2, 3)}) == {"rows": [{"n": 3}, {"n": 4}], "given": 2, "total": 5}
    assert shown({"rows": reply.rows(df.iloc[:0], 2)}) == {"rows": [], "given": 0, "total": 0}
    with pytest.raises(Invalid, match="there are 5 rows"):
        reply.rows(df, 2, 5)


def test_of_several_lists_the_longest_is_cut():
    out = shown({"rows": reply.rows([{"a": 1}] * 3), "pages": reply.rows([{"b": "y" * 500}] * 100)})
    assert len(out["rows"]) == 3 and out["pages"]["given"] < out["pages"]["total"] == 100


def test_a_text_gives_way_when_the_rest_takes_the_room():
    text = "".join(chr(97 + i % 26) for i in range(20_000))
    out = shown({"text": reply.part(text, 0, 12_000), "analyses": [{"output": "y" * 9_000}]})
    assert text.startswith(out["text"]) and out["next_from_char"] == len(out["text"]) < 6_000


def test_a_reply_without_rows_to_take_off_is_a_fault():
    with pytest.raises(reply.TooLong):
        reply.render({"text": "x" * (reply.MAX_CHARS + 1)})


def test_a_long_text_in_a_row_is_cut():
    row, = reply.rows([{"text": "z" * 5000, "several": ["z" * 5000, "short"]}]).rows
    assert len(row["text"]) < reply.CELL + 10 and row["text"].endswith("[…]") and row["several"][1] == "short"


def test_a_text_is_read_to_its_end_in_parts():
    text, got, at = "".join(chr(97 + i % 26) for i in range(30_000)), "", 0
    while at is not None:
        p = shown({"text": reply.part(text, at, 50_000)})
        assert len(p["text"]) <= reply.MAX_PART and p["length"] == 30_000
        got, at = got + p["text"], p.get("next_from_char")
    assert got == text
    assert shown({"text": reply.part("abc")}) == {"text": "abc", "length": 3}
    assert shown({"text": reply.part(None)}) == {"text": "", "length": 0}
    with pytest.raises(Invalid, match="30000 characters"):
        reply.part(text, 30_000)


def test_web_text_is_told_to_the_server_and_not_shown():
    assert reply.render(reply.carries_web_text({"a": 1})) == ('{"a":1}', True)
    assert reply.render({"a": 1}) == ('{"a":1}', False)


# ---- The shared inputs -----------------------------------------------------------------------------------------------

def test_the_defaults_are_the_pages(con):
    f = inputs.filters(con)
    assert (f.provider, f.weeks, f.end, f.branded, f.perspective) == ("oxylabs", 4, "2026-11-09", 0, None)
    assert reply.head(f, prompts=[1])["prompts"] == "non-branded"   # a filter of that name hides nothing
    assert reply.head(f, compared=True, engines=None, groups=["A"]) == {
        "window": "2026-10-19 to 2026-11-15", "compared_with": "2026-09-21 to 2026-10-18", "us": basis.US,
        "provider": "oxylabs", "prompts": "non-branded", "filters": {"groups": ["A"]}}


def test_every_filter_reaches_the_figures(con):
    page = con.execute("SELECT id FROM pages WHERE domain = 'guide.example'").fetchone()[0]
    number, prompt = con.execute("SELECT number, id FROM prompts ORDER BY number DESC").fetchone()
    f = inputs.filters(con, engines=["gemini"], prompts=[number], brand=["Rosewood Gardens", basis.US], branded="both",
                      site=["guide.example"], page=[page], fields=["orchard_hall.prominence=key"], weeks=2, end="2026-11-08")
    assert (f.engines, f.prompts, f.brands, f.branded, f.sites, f.pages, f.weeks) == (
        ("gemini",), (prompt,), ("Rosewood Gardens", basis.US), None, ("guide.example",), (page,), 2)
    assert f.fields[0].asked[0].name == "orchard_hall.prominence=key"


@pytest.mark.parametrize("given, says", [
    ({"provider": "nobody"}, "unknown provider 'nobody': oxylabs"),
    ({"engines": ["bing"]}, "chatgpt"),
    ({"groups": ["nope"]}, "unknown prompt group"),
    ({"prompts": [999]}, "no prompt 999: the numbers go from 1 to"),
    ({"brand": ["Nobody"]}, "Rosewood Gardens"),
    ({"site": ["example"]}, "it has guide.example"),
    ({"site": ["nowhere.test"]}, "The lists of sources"),
    ({"page": [999]}, "no page 999"),
    ({"end": "last week"}, "YYYY-MM-DD"), ({"end": "2026-13-01"}, "YYYY-MM-DD"),
    ({"perspective": "Rosewood Gardens"}, "one of our brands"),
    ({"perspective": "River Cabins", "brand": [basis.US]}, "pass perspective 'Our brands'"),
])
def test_what_is_not_there_is_answered_with_what_is(con, given, says):
    with pytest.raises(fields.CannotAnswer, match=says):
        inputs.filters(con, **given)


@pytest.mark.parametrize("field, says", [
    ("nope.x=1", "orchard_hall"), ("orchard_hall.nope=1", "prominence"), ("orchard_hall.prominence", "needs a value"),
    ("orchard_hall.prominence=nope", "key")])
def test_a_wrong_field_is_answered_with_the_right_ones(con, field, says):
    with pytest.raises(fields.CannotAnswer, match=says):
        inputs.filters(con, fields=[field])


def test_the_projects_perspective_is_used_unless_another_is_asked_for(con, monkeypatch):
    worlds.opens_on(monkeypatch, "River Cabins")
    assert inputs.filters(con).perspective == inputs.no_window(con).perspective == "River Cabins"
    assert inputs.filters(con, perspective=basis.US).perspective is None
    worlds.opens_on(monkeypatch, "Nobody")
    with pytest.raises(fields.CannotAnswer, match="one of our brands"):
        inputs.filters(con)


def test_without_a_collection_only_the_view_is_known(tmp_path):
    c = db.connect(tmp_path / "empty.db")
    db.seed(c)
    with pytest.raises(fields.CannotAnswer, match="no collection has ended"):
        inputs.filters(c)
    assert inputs.no_window(c).perspective is None
    c.close()
