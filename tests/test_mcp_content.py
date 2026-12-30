"""The MCP tools for sources, actions and content (questions/findings.py, content.py), and the reading code under them:
words in answers and pages, columns of analysis fields, what was received."""
import gzip
import json

import builders
import metrics_db
import pytest
import test_ask
from conftest import DATABASES, database
from tool_calls import call

from common.words import BadSearch, Term, parse
from figures import actions, columns, fields, raw, sources
from questions.reply import Invalid

END = "2026-11-08"
LONG = "Roses climb the old wall. " * 2_000   # 52,000 characters


def fill(c):
    """test_ask's world (metrics_db with the analysis `visits`), and: a page never read, one with a long text and an
    earlier one, cards on A1, a reply and a page's HTML as received."""
    test_ask.fill(c)
    a1, a2 = (c.execute("SELECT id FROM answers WHERE answer_md LIKE ?", (t + "%",)).fetchone()[0]
              for t in ("Visit the", "Rosewood Gardens is"))
    gone = builders.page(c, "gone.example/x")
    c.execute("UPDATE pages SET status = 'blocked', last_error = 'HTTP 403' WHERE id = ?", (gone,))
    wall = builders.page(c, "wall.example/roses", LONG + "100% dear.")
    builders.source(c, a1, gone)
    builders.source(c, a2, wall)
    c.execute("UPDATE page_texts SET html_gz = ? WHERE page_id = ?", (gzip.compress(b"<title>Wall</title>"), wall))
    c.execute("UPDATE replies SET raw_json = ? WHERE answer_id = ?",
              (gzip.compress(json.dumps({"text": "Caf\u00e9 roses", "n": 1}).encode()), a1))
    product = c.execute("INSERT INTO products (answer_id, placement, position, name) VALUES (?, 'answer', 1, 'Rose tea') "
                        "RETURNING id", (a1,)).fetchone()[0]
    c.execute("INSERT INTO offers (product_id, position, merchant, price, currency) VALUES (?, 1, 'Tea Shed', 9.5, 'USD')",
              (product,))
    c.execute("INSERT INTO search_queries (answer_id, position, text) VALUES (?, 1, 'gardens near Ellerton')", (a1,))
    c.commit()
    return {"a1": a1, "a2": a2, "gone": gone, "wall": wall}


@pytest.fixture(scope="module", params=DATABASES)
def world(request, tmp_path_factory):
    path = tmp_path_factory.mktemp("content") / "t.db"
    with database(request.param, path) as c:
        c.close()
        c = metrics_db.build(path if request.param == "sqlite" else None)
        yield c, fill(c)
        c.close()


@pytest.fixture
def con(world):
    return world[0]


@pytest.fixture
def ids(world):
    return world[1]


def found(con, tool, **given):
    return call(con, tool, end=END, **given)


# ---- Words -----------------------------------------------------------------------------------------------------------

def test_words_are_read_alike_everywhere():
    assert parse('roses OR "old wall" tea -spa') == [Term(("roses", "old wall")), Term(("tea",)), Term(("spa",), True)]
    assert parse('-"old wall" roses') == [Term(("roses",)), Term(("old wall",), True)]


@pytest.mark.parametrize("words", ["", "  ", "-roses", "OR roses", "roses OR", "roses OR -tea", "!!!"])
def test_words_that_find_nothing_say_how_to_write_them(con, words):
    with pytest.raises(BadSearch):
        parse(words)
    if words:
        for tool in ("find_answers", "find_pages"):
            with pytest.raises(Invalid, match="words: "):
                found(con, tool, words=words)


def test_a_pages_words_are_found_as_spelled(con, ids):
    def pages(words):
        return sources.with_words(con, [r[0] for r in con.execute("SELECT id FROM page_texts")], words)
    wall = con.execute("SELECT current_text_id FROM pages WHERE id = ?", (ids["wall"],)).fetchone()[0]
    assert pages("ROSES") == pages("rose") == pages("roses -hall") == pages('"old wall" OR nothing') == {wall}
    assert pages("100%") == {wall} and pages("1%0") == pages("r_ses") == set()   # a wildcard is a character here
    assert pages("roses hall") == set() and sources.with_words(con, [], "roses") == set()


# ---- Columns ---------------------------------------------------------------------------------------------------------

def column(con, name, ids, item_type="answer"):
    return columns.column(con, fields.ask(con, name), ids, item_type)


def test_a_field_is_shown_with_its_quote(con, ids):
    a1, a2 = ids["a1"], ids["a2"]
    assert column(con, "visits.verdict", [a1, a2]) == {a1: "mixed", a2: "good"}
    assert column(con, "visits.flaws", [a1, a2]) == {a1: ['price — "dear"']}
    assert column(con, "visits.visit.roses", [a1]) == {a1: 'warm — "a joy"'}
    assert column(con, "visits.visit", [a1])[a1] == ['roses: warm — "a joy"', "pond: cold"]
    assert column(con, "visits.score", [a1, a2]) == {a1: "8", a2: fields.NOT_GIVEN}
    assert column(con, "visits.seasons=autumn", [a1, a2]) == {a2: ["autumn"]} and column(con, "visits.verdict", []) == {}


# ---- Answers ---------------------------------------------------------------------------------------------------------

def test_the_answers_behind_a_filter_with_its_field(con, ids):
    out = found(con, "find_answers", fields=["visits.flaws=price"], columns=["visits.verdict"])
    row, = out["rows"]
    assert row["answer"] == ids["a1"] and row["visits.verdict"] == "mixed" and row["visits.flaws"] == ['price — "dear"']
    assert row["names_us"] is True and row["prompt_names_us"] is False and row["prompt"].startswith("1: ")


def test_answers_are_a_list_over_every_prompt(con):
    out = found(con, "find_answers")
    assert out["prompts"] == "both" and out["total"] == 5 and sum(r["prompt_names_us"] for r in out["rows"]) == 1
    oldest = found(con, "find_answers", sort="oldest")
    assert [r["answer"] for r in oldest["rows"]] == [r["answer"] for r in out["rows"]][::-1]
    assert found(con, "find_answers", branded="branded")["total"] == 1


def test_answers_go_on_from_a_row(con):
    every = [r["answer"] for r in found(con, "find_answers")["rows"]]
    got, start = [], 0
    while start is not None:
        out = found(con, "find_answers", limit=2, from_row=start)
        got, start = got + [r["answer"] for r in out["rows"]], out.get("next_from")
    assert got == every
    with pytest.raises(Invalid, match="past the end"):
        found(con, "find_answers", from_row=99)


def test_answers_by_words_have_a_snippet(con, ids):
    row, = found(con, "find_answers", words="calmer bigger")["rows"]
    assert row["answer"] == ids["a2"] and "**" in row["snippet"]


def test_one_answer_in_full(con, ids):
    out = call(con, "get_answer", answer=ids["a1"])
    assert out["text"].startswith("Visit the Orchard Hall") and out["brands"] == ["Orchard Hall (us)", "Rosewood Gardens"]
    assert {s["url"] for s in out["sources"]["rows"]} >= {"https://gone.example/x"} and "products" not in out
    assert next(a for a in out["analyses"] if a["analysis"] == "visits")["output"]["verdict"] == "mixed"
    out = call(con, "get_answer", answer=ids["a1"], include=["cards", "google_results"], from_char=6, max_chars=100)
    assert out["text"].startswith("the Orchard") and "sources" not in out and out["google_results"]["total"] == 0
    assert out["products"]["rows"] == [{"placement": "answer", "name": "Rose tea",
                                        "offers": [{"merchant": "Tea Shed", "price": 9.5, "currency": "USD"}]}]
    assert out["searches"] == ["gardens near Ellerton"]
    with pytest.raises(Invalid, match="no answer 999"):
        call(con, "get_answer", answer=999)


# ---- Pages -----------------------------------------------------------------------------------------------------------

def test_the_pages_that_say_something(con, ids):
    out = found(con, "find_pages", words="roses wall")
    row, = out["rows"]
    assert row["page_id"] == ids["wall"] and row["cited_by"] == "1 non-branded, 0 branded" and "**Roses**" in row["snippet"]
    row, = found(con, "find_pages", fields=["visits.flaws=price"], branded="non-branded")["rows"]   # on the page itself
    assert row["url"] == "https://guide.example/x" and row["visits.flaws"] == ['price — "dear"'] and row["cited_by"] == 1


def test_a_page_that_could_not_be_read_says_why(con, ids):
    rows = {r["page_id"]: r for r in found(con, "find_pages", status="not_read")["rows"]}
    assert (rows[ids["gone"]]["state"], rows[ids["gone"]]["error"]) == ("blocked", "HTTP 403")
    everything = found(con, "find_pages", status="any")["total"]
    assert everything == len(rows) + found(con, "find_pages")["total"]
    with pytest.raises(Invalid, match="take status read"):
        found(con, "find_pages", status="any", words="roses")
    out = call(con, "get_page", page=ids["gone"])
    assert out["state"] == "blocked" and "no text" in out["note"]


def test_only_pages_of_a_site(con, ids):
    assert [r["page_id"] for r in found(con, "find_pages", site=["wall.example"])["rows"]] == [ids["wall"]]
    assert [r["page_id"] for r in found(con, "find_pages", page=[ids["wall"]])["rows"]] == [ids["wall"]]


def test_a_long_page_is_read_to_its_end(con, ids):
    text, at = "", 0
    while at is not None:
        out = call(con, "get_page", url="http://www.wall.example/roses/", from_char=at, max_chars=12_000)
        text, at = text + out["text"], out.get("next_from_char")
    assert text == LONG + "100% dear." and out["page"] == ids["wall"]


def test_a_page_with_all_there_is_to_it(con):
    out = call(con, "get_page", page=3, include=["cited_by", "links", "versions", "analyses"])
    assert out["names_us"] is True and out["cited_by"]["rows"][0]["engine"] == "gemini"
    version, = [v["version"] for v in out["versions"]["rows"]]
    assert call(con, "get_page", page=3, version=version)["text"] == out["text"]
    assert out["analyses"][0]["output"]["verdict"] == "mixed"


@pytest.mark.parametrize("given, says", [({}, "one of the two"), ({"page": 3, "url": "guide.example/x"}, "one of the two"),
                                         ({"page": 999}, "no page 999"), ({"url": "https://nowhere.test/"}, "find_pages"),
                                         ({"page": 3, "version": 999}, "no version 999")])
def test_a_page_that_is_not_there(con, given, says):
    with pytest.raises(Invalid, match=says):
        call(con, "get_page", **given)


# ---- As received -----------------------------------------------------------------------------------------------------

def test_what_was_received_is_unpacked(con, ids):
    answered = call(con, "get_answer", answer=ids["a1"])["reply"]
    assert call(con, "get_raw", kind="reply", id=answered)["text"] == '{"text": "Café roses", "n": 1}'
    out = call(con, "get_raw", kind="reply", id=answered, find="ROSES")
    assert [p["at"] for p in out["places"]] == [15] and "Café roses" in out["places"][0]["text"]
    assert call(con, "get_raw", kind="page_html", id=ids["wall"])["text"] == "<title>Wall</title>"
    with pytest.raises(Invalid, match="nothing was received for page"):
        call(con, "get_raw", kind="page_html", id=ids["gone"])


def test_every_place_is_found_once(con, ids, monkeypatch):
    monkeypatch.setattr(raw, "page_html", lambda con, page: ("rose " + "x" * 500) * 40)
    got, at = [], 0
    while at is not None:
        out = call(con, "get_raw", kind="page_html", id=1, find="rose", from_char=at)
        got, at = got + [p["at"] for p in out["places"]], out.get("next_from_char")
    assert got == [i * 505 for i in range(40)]


# ---- Sources and actions ---------------------------------------------------------------------------------------------

def test_the_sources_in_each_view(con, ids):
    sites = found(con, "get_sources")
    assert sites["answers_citing_a_source"] == 2 and {r["site"] for r in sites["rows"]} >= {"guide.example", "wall.example"}
    pages = found(con, "get_sources", view="pages", columns=["visits.verdict"], sort="name")
    urls = [r["url"] for r in pages["rows"]]
    assert urls == sorted(urls) and next(r for r in pages["rows"] if r["page_id"] == 3)["visits.verdict"] == "mixed"
    gap = {r["url"]: r for r in found(con, "get_sources", view="gaps")["rows"]}
    assert gap["https://guide.example/x"]["brands"] == ["Orchard Hall"] and gap["https://guide.example/x"]["names_us"]
    assert gap["https://wall.example/roses"]["names_us"] is False
    assert sum(r["share"] for r in found(con, "get_sources", view="mix")["rows"] if r["engine"] == "gemini") == 1
    assert found(con, "get_sources", fields=["visits.verdict=good"])["total"] == 2   # A2's only


def test_rows_of_sources_go_on(con):
    every = found(con, "get_sources")["rows"]
    assert [found(con, "get_sources", limit=1, from_row=i)["rows"][0] for i in range(len(every))] == every
    for given, says in (({"branded": "both"}, "one, then the other"), ({"columns": ["visits.verdict"]}, "view pages"),
                        ({"from_row": 99}, "past the end")):
        with pytest.raises(Invalid, match=says):
            found(con, "get_sources", **given)


def test_actions_say_what_is_switched_off(con, monkeypatch):
    real = actions.config_tables.actions_settings

    def one_off(c):
        s = real(c)
        return {**s, "min_answers": 1, "levers": {**s["levers"], "seo_gap": 0}}
    monkeypatch.setattr(actions.config_tables, "actions_settings", one_off)
    out = found(con, "get_actions", limit=50)
    off = " ".join(out["not_in_this_list"])
    assert "seo_gap (" in off and "switched off by an editor" in off and "Configuration" not in off and "`" not in off
    assert out["total"] == sum(out["actions_per_rule"].values()) > 0
    first = out["rows"][0]
    assert first["step"] and first["why"] and len(first["answer_ids"]) == first["answers"]
    of_rule = found(con, "get_actions", rule=first["rule"], limit=50)
    assert of_rule["total"] == out["actions_per_rule"][first["rule"]] and {r["rule"] for r in of_rule["rows"]} == {first["rule"]}
    for given, says in (({"type": "nope"}, "earned"), ({"rule": "nope"}, "get_onto_page")):
        with pytest.raises(Invalid, match=says):
            found(con, "get_actions", **given)


# ---- What an answer to the question needs besides the rows --------------------------------------------------------------

def test_what_an_analysis_hasnt_read_is_told_from_what_it_hasnt_found(con, ids):
    read = {r[0] for r in con.execute("SELECT text_id FROM current_outputs WHERE analysis = 'visits' AND text_id IS NOT NULL")}
    texts = {r[0] for r in con.execute("SELECT p.current_text_id FROM sources s JOIN pages p ON p.id = s.page_id "
                                       "WHERE s.role = 'cited' AND p.current_text_id IS NOT NULL")}
    left = len(texts - read)
    assert left and columns.read_by(con, "visits", texts, "page") == texts & read
    out = found(con, "find_pages", fields=["visits.flaws=price"])
    assert f"visits hasn't read {left} of the {len(texts)} pages" in " ".join(out["notes"])
    rows = found(con, "find_pages", columns=["visits.flaws"])["rows"]
    assert [r["page_id"] for r in rows if r.get("visits.flaws") == "(not analysed)"] == [
        r["page_id"] for r in rows if con.execute("SELECT current_text_id FROM pages WHERE id = ?", (r["page_id"],)).fetchone()[0]
        not in read]


def test_the_lists_of_answers_say_it_too(con):
    answers = [r["answer"] for r in found(con, "find_answers")["rows"]]
    left = len(answers) - len(columns.read_by(con, "visits", answers))
    said = f"visits hasn't read {left} of the {len(answers)} answers"
    assert left and said in found(con, "find_answers", fields=["visits.verdict=good"])["notes"][0]
    assert "visits hasn't read" in found(con, "get_sources", fields=["visits.verdict=good"])["notes"][0]


def test_a_search_by_words_says_where_the_share_is(con):
    assert "get_figures" in " ".join(found(con, "find_answers", words="roses")["notes"])
    assert "notes" not in found(con, "find_answers")
