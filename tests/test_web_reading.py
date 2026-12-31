"""The web pages that show the data (web/reading.py): the same figures and rows as the MCP tools, every link a tool gives,
filters in the address, an empty database, and words from outside, which never become markup of ours."""
import html
import json
import re

import builders
import metrics_db
import pytest
import test_mcp_content
from conftest import DATABASES, accounts_database, signed_in
from starlette.testclient import TestClient
from tool_calls import TOOLS

import config
import mcp_server
from accounts import passwords, roles
from common import words as words_
from figures import basis, inputs
from mcpserver import descriptions
from questions import reply
from operations import sections
from storage import config_tables as ct, dashboards, db, readers
from web import address, answers, browser, configuration, reading, text

HOST = "geo.orchardhall.example"
ORIGIN = f"https://{HOST}"
END = "2026-11-08"
HOSTILE = """# Big <script>alert(1)</script>

<img src=x onerror=alert(1)> ![spy](https://spy.example/x.png) [bad](javascript:alert(1)) [here](/people)
[good](https://good.example/?a=1&b="2") **Orchard Hall** and Rosewood Gardens

| a | b |
|---|---|
| <b>1</b> | 2 |
"""


def pages(con, monkeypatch, role=roles.READER, name="ada", dashboard=None):
    """get(path) as someone signed in: the reply."""
    monkeypatch.setenv("dashboard_url", dashboard or "")
    client = TestClient(mcp_server.http_app({}, HOST), base_url=ORIGIN, follow_redirects=False)
    cookie = {"cookie": f"{browser.SESSION}={signed_in(con, name, role)}"}
    return lambda path: client.get(path, headers=cookie)


@pytest.fixture(scope="module", params=DATABASES)
def world(request, tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(passwords, "N", 2 ** 4)
        folder = tmp_path_factory.mktemp("web")
        with accounts_database(request.param, folder) as c:
            c.close()
            c = metrics_db.build(folder / "t.db" if request.param == "sqlite" else None)
            ids = test_mcp_content.fill(c)
            run = builders.collection(c, "2026-11-05")
            ids["bad"] = builders.answer(c, run, 2, "gemini", HOSTILE)
            bad = builders.page(c, "bad.example/x", "<script>alert(2)</script> <b>Orchard Hall</b>")
            c.execute("UPDATE page_texts SET title = '<i>Bad</i>' WHERE page_id = ?", (bad,))
            builders.source(c, ids["bad"], bad)
            c.execute("UPDATE sources SET title = '<u>x</u>' WHERE answer_id = ?", (ids["bad"],))
            ct.put_label(c, "ben", "bad.example", "official", "Rosewood Gardens", "<script>alert(3)</script>")
            ct.put_annotation(c, "ben", "2026-11-03", "The gate was <b>repainted</b>.")
            ct.put_setting(c, "ann", "actions", {"min_answers": 3})
            for i in range(3):
                c.execute("INSERT INTO logs (source, started_at, finished_at, status, summary, text) VALUES ('tick', ?, ?, 'ok', "
                          "'2 pages read', ?)", (f"2026-11-0{i + 1}T10:00:00", f"2026-11-0{i + 1}T10:05:00",
                                                 f"run {i}: <script>alert(4)</script>" + "." * 60_000))
            c.commit()
            ids["bad_page"] = bad
            get = pages(c, mp)
            c.commit()
            yield c, ids, get
            c.close()


@pytest.fixture
def con(world):
    return world[0]


@pytest.fixture
def ids(world):
    return world[1]


@pytest.fixture
def get(world):
    return world[2]


def tool(con, name, **given):
    """What a tool replies in the hosted service, its rows as they are."""
    out = json.loads(reply.render(TOOLS[name](con, **given), ORIGIN)[0])
    con.commit()
    return out


def words(page):
    """The page's text, its spaces evened out."""
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", page.split("<main", 1)[1])).split())


# ---- The same as the tools ---------------------------------------------------------------------------------------------

def _about(con, ids, page):
    out = tool(con, "get_overview")
    assert out["link"] == f"{ORIGIN}/about"
    for part in (f"{out['tracked']['prompts']} questions", f"{out['tracked']['non_branded']} don't name us",
                 f"{out['collected']['collections']}, from {out['collected']['first_collected']} to "
                 f"{out['collected']['last_collected']}", f"Answers {out['collected']['answers']}"):
        assert part in words(page), part


def _prompts(con, ids, page):
    given = {"measures": ["visibility"], "end": END}
    both, whole = tool(con, "get_figures", by=["prompt", "engine"], **given), tool(con, "get_figures", by=["prompt"], **given)
    said = re.findall(r'<a href="(/answers\?[^"]*)"><span class="count">(\d+)/(\d+)', page)
    assert len(said) == len(both["rows"]) + len(whole["rows"]) > 3
    figures = sorted((r["prompt"].split(":")[0], r.get("engine"), r["k"], r["n"]) for r in both["rows"]) \
        + sorted((r["prompt"].split(":")[0], r["k"], r["n"]) for r in whole["rows"])
    found = [(re.search(r"prompts=(\d+)", a)[1], (re.search(r"engines=(\w+)", a) or [0, None])[1], int(k), int(n))
             for a, k, n in said]
    assert sorted(x for x in found if x[1]) + sorted((x[0], *x[2:]) for x in found if not x[1]) == figures


def _answers(con, ids, page):
    out = tool(con, "find_answers", end=END, words="Orchard Hall", limit=50)
    assert [int(i) for i in re.findall(r'href="/answers/(\d+)"', page)] == [r["answer"] for r in out["rows"]]
    assert f"{out['total']} answers" in words(page) and out["total"] > 2


def _answer(con, ids, page):
    out = tool(con, "get_answer", answer=ids["a1"], include=["sources", "cards", "analyses"])
    said = words(page)
    for r in out["sources"]["rows"]:
        assert f'/pages/{r["page_id"]}"' in page and f'href="{r["url"]}"' in page
    assert all(b.split(" (")[0] in said for b in out["brands"]) and out["searches"][0] in said
    assert out["text"] in html.unescape(re.sub(r"<[^>]*>", "", page))
    assert out["products"]["rows"][0]["name"] in said and "Tea Shed" in said
    for a in out["analyses"]:
        assert a["analysis"] in said and all(str(v) in said for v in a["output"].values() if isinstance(v, str))
    heads = re.findall(r"<h2>(.*?)</h2>", page)   # what was found comes before where it came from
    assert heads.index("What the analyses found") < next(i for i, h in enumerate(heads) if h.startswith("Cited"))


def test_the_main_fields_of_an_analysis_are_those_its_report_names():
    report = {"headline": {"field": "mention", "value": "main"}, "risks": {"field": "points", "enum": "point"},
              "stances": {"field": "traits"}}
    output = {"mention": "main", "points": [{"point": "price", "about": "us", "quote": "dear"}], "extra": 1,
              "traits": {"long_life": {"rating": "weak", "quote": "wears out"}}}
    assert answers.main_fields(report, output) == [
        ("mention", [(None, "main", None, None)]), ("points", [(None, "price", "us", "dear")]),
        ("traits", [("long life", "weak", None, "wears out")])]
    assert answers.main_fields(report, {"points": []}) == [("points", [(None, "none", None, None)])]
    assert answers.main_fields({}, output) == []


def _pages(con, ids, page):
    out, said = tool(con, "find_pages", end=END, limit=50), words(page)
    assert [int(i) for i in re.findall(r'href="/pages/(\d+)"', page)] == [r["page_id"] for r in out["rows"]] and out["rows"]
    _same_rows(page, [{k: v for k, v in r.items() if k in ("url", "cited_by")} for r in out["rows"]])
    assert f"{out['total']} pages, most cited first" in said


def _page(con, ids, page):
    out = tool(con, "get_page", page=ids["wall"])
    said = words(page)
    assert out["url"] in page and f"{out['words']} words" in said and out["site_type"] in said
    assert f'<pre class="read">{out["text"]}</pre>' in page and f"1 to 5000 of {out['length']}" in said
    assert all(f'/answers/{r["answer"]}"' in page for r in out["cited_by"]["rows"]) and out["cited_by"]["rows"]


def test_a_cited_pages_uses_are_grouped_by_prompt_none_left_out(get, con, ids):
    cited_by = tool(con, "get_page", page=ids["wall"])["cited_by"]["rows"]
    page = get(f"/pages/{ids['wall']}").text
    folds = re.findall(r"<summary>\d+: .*? <small>(\d+)</small></summary>(.*?)</details>", page, re.S)
    counts = [int(n) for n, _ in folds]
    assert counts == sorted(counts, reverse=True) and sum(counts) == len(cited_by)
    assert all(len(re.findall(r'href="/answers/\d+', body)) == int(n) for n, body in folds)


def test_health_tables_name_engines_and_whose_a_site_is_in_words(get):
    for view in configuration.VIEWS:
        cells = re.findall(r"<td[^>]*>([^<]*)</td>", get(f"/configuration/health?view={view}").text)
        assert not {"chatgpt", "gemini", "google_ai_mode", "google_ai_overview", "third_party"} & set(cells), view


def _same_rows(page, rows):
    """Every value of the tool's rows is in the page, written as text."""
    said = words(page)
    for r in rows:
        for v in r.values():
            assert not isinstance(v, (str, int)) or isinstance(v, bool) or " ".join(str(text.when(v)).split()) in said, v


def _configuration(con, ids, page):
    out, said = tool(con, "get_config")["sections"], words(page)
    assert all(f'href="/configuration/{name}"' in page for name in out) and len(out) == len(sections.VALUES)
    assert all(line in said for lines in out.values() for line in lines if line != "Nothing needs attention here.")


def _section(con, ids, page):
    out = tool(con, "get_config", section="sites", limit=500)
    _same_rows(page, out["rows"])
    assert out["rows"] and all(k.replace("_", " ") in words(page) for k in out["page_words"])


def _health(con, ids, page):
    out = tool(con, "get_health")
    _same_rows(page, out["rows"])
    said = words(page)
    latest = out["latest_collection"]["rows"]
    assert latest and said.index("Latest collection, of") < said.index("The service")
    assert all(f"{r['answers']} of {r['asked']} answers received" in said and f"sources {r['sources']}" in said
               for r in latest)
    assert out["rows"] and all(line in words(page) for line in out["not_ok"]) and db.location() not in page


def _history(con, ids, page):
    out = tool(con, "get_history", limit=50)
    assert [int(i) for i in re.findall(r"change=(\d+)", page)] == [r["change"] for r in out["rows"]] and out["rows"]
    assert all(" ".join(line.split()) in words(page) for r in out["rows"] for line in r["changed"])


def _dashboards(con, ids, page):
    out = tool(con, "get_dashboard")["dashboards"]
    assert out and all(f'href="/dashboards/{d["key"]}"' in page and d["title"] in words(page) for d in out)


def _dashboard(con, ids, page):
    """Every figure of every module is on the page, as many times as its tool gives it."""
    out = tool(con, "get_dashboard", dashboard="overview", figures=True, end=END)
    said = words(re.sub(r"</?a\b[^>]*>", "", page))   # each count is a link of its own
    for i, module in enumerate(out["modules"], 1):
        rows = out[f"module_{i}"]["rows"]
        assert module["title"] in said and rows
        if module["shows"] != "trend":
            of = " of " if module["shows"] == "figure" else "/"
            assert all(f"{r['k']}{of}{r['n']}" in said and f"{r['rate'] * 100:.0f}%" in said for r in rows if r["n"])
        else:
            assert page.count('class="dot"') == sum(r["n"] > 0 for r in rows)


SAME = {"/": (f"/?end={END}", _dashboard), "/dashboards": ("/dashboards", _dashboards),
        "/dashboards/{dashboard}": (f"/dashboards/overview?end={END}", _dashboard), "/about": ("/about", _about),
        "/prompts": (f"/prompts?end={END}", _prompts),
        "/answers": (f"/answers?end={END}&words=Orchard+Hall", _answers), "/answers/{answer}": ("/answers/{a1}", _answer),
        "/pages": (f"/pages?end={END}", _pages), "/pages/{page}": ("/pages/{wall}", _page),
        "/configuration": ("/configuration", _configuration),
        "/configuration/{section}": ("/configuration/sites", _section),
        "/configuration/health": ("/configuration/health", _health),
        "/configuration/history": ("/configuration/history", _history)}


@pytest.mark.parametrize("path", SAME)
def test_a_page_shows_what_its_tool_says(con, ids, get, path):
    asked, same = SAME[path]
    page = get(asked.format(**ids))
    assert page.status_code == 200, page.text
    same(con, ids, page.text)


def test_every_page_of_the_data_is_held_to_its_tool():
    from web import app
    others = {"/connect"}
    assert {p.path for p in app.ROUTES if p.needs == roles.READ} - others == set(SAME)


# Every tool that reads, and the page of the web app that says the same; None: none does (docs/mcp.md says why).
TOOL_PAGES = {
    "get_overview": "/about", "get_figures": "/prompts", "find_answers": "/answers", "get_answer": "/answers/{answer}",
    "find_pages": "/pages", "get_page": "/pages/{page}", "get_dashboard": "/dashboards/{dashboard}",
    "get_sources": "/dashboards/{dashboard}", "get_actions": "/dashboards/{dashboard}", "get_config": "/configuration",
    "get_health": "/configuration/health", "get_history": "/configuration/history",
    "get_analysis_setup": None,   # a gap, closed when analyses can be edited from the pages' side
    "compare_analyses": None,     # checking an analysis
    "get_raw": None,              # the data as it was received
    "get_data_model": None,       # how to ask
    "get_guide": None,            # how an assistant works with the data
}


def test_every_tool_that_reads_has_its_page_or_a_reason():
    from web import app
    assert set(TOOL_PAGES) == {name for name, need in descriptions.NEEDS.items() if need == roles.READ}
    assert {p for p in TOOL_PAGES.values() if p} <= {p.path for p in app.ROUTES}


CALLS = [
    ("get_figures", {"measures": ["visibility"], "by": ["prompt"], "engines": ["chatgpt"], "weeks": 8, "end": END}),
    ("get_figures", {"measures": ["visibility"], "by": ["engine", "prompt"], "branded": "branded", "end": END}),
    ("find_answers", {"words": '"Rosewood Gardens" OR roses', "engines": ["chatgpt", "gemini"], "prompts": [1], "end": END}),
    ("find_answers", {"brand": ["Orchard Hall"], "site": ["guide.example"], "fields": ["visits.verdict=good"], "end": END}),
    ("find_answers", {"branded": "branded", "sort": "oldest", "perspective": "Orchard Hall", "end": END}),
    ("find_pages", {"words": "roses wall", "end": END}),
    ("find_pages", {"status": "not_read", "sort": "name", "branded": "non-branded", "end": END}),
    ("find_pages", {"columns": ["visits.flaws"], "fields": ["visits.flaws=price"], "branded": "non-branded", "end": END}),
]


@pytest.mark.parametrize("name, given", CALLS)
def test_a_tools_link_opens_the_same(con, get, name, given):
    out = tool(con, name, **given)
    assert out["link"].startswith(ORIGIN)
    page = get(out["link"].removeprefix(ORIGIN))
    assert page.status_code == 200 and out["rows"], page.text
    if name == "find_answers":
        assert [int(i) for i in re.findall(r'href="/answers/(\d+)', page.text)] == [r["answer"] for r in out["rows"]]
    elif name == "find_pages":
        assert [int(i) for i in re.findall(r'href="/pages/(\d+)', page.text)] == [r["page_id"] for r in out["rows"]]
        for r in out["rows"]:
            assert all(r[k] in words(page.text) for k in ("state", "error") if k in r), r
            assert all(v.replace('"', "") in words(page.text).replace('"', "") for v in r.get("visits.flaws", [])), r
    else:
        assert all(f"{r['k']}/{r['n']}" in words(page.text) for r in out["rows"])


SETUP_CALLS = [("get_config", {}), *[("get_config", {"section": s, "show": show}) for s in sections.VALUES
                                     for show in ("values", "to_review")],
               ("get_config", {"section": "sites", "item": "bad.example"}), ("get_config", {"section": "prompts", "item": "1"}),
               *[("get_health", {"view": v}) for v in configuration.VIEWS],
               ("get_health", {"view": "collection", "collection": 1, "compare_to": 2}),
               ("get_health", {"view": "costs", "since": "2026-11-01"}), ("get_health", {"since": "2026-11-03"}),
               ("get_history", {"section": "sites", "item": "bad.example", "editor": "ben", "since": "2020-01-01"}),
               ("get_history", {"change": 1})]


@pytest.mark.parametrize("name, given", SETUP_CALLS)
def test_a_link_about_the_set_up_opens_the_same(con, get, name, given):
    out = tool(con, name, **given)
    page = get(out["link"].removeprefix(ORIGIN))
    assert page.status_code == 200, page.text
    if name != "get_history":
        _same_rows(page.text, out.get("rows", []))
    for line in (*out.get("not_ok", ()), *out.get("notes", ()), *(x for x in out.get("to_review", ()) if "Nothing" not in x)):
        assert line in words(page.text)
    assert not re.search(r"\bget_[a-z]+|\bNaN\b|<script", page.text.split("<main", 1)[1])


def test_a_figure_with_no_page_of_its_own_has_no_link(con):
    for given in ({"measures": ["visibility"]}, {"measures": ["visibility"], "by": ["prompt", "brand"]},
                  {"measures": ["ai_answer_rate"], "by": ["prompt"]},
                  {"measures": ["visibility"], "by": ["prompt"], "site": ["guide.example"]}):
        assert "link" not in tool(con, "get_figures", end=END, **given)
    assert "link" not in json.loads(reply.render(TOOLS["get_overview"](con))[0])   # a service without pages


def test_a_cell_opens_the_answers_it_counts(get):
    page = get(f"/prompts?end={END}").text
    found = re.findall(r'<a href="(/answers\?[^"]*)"><span class="count">\d+/(\d+)', page)
    assert found
    for link, n in found:
        listed = get(html.unescape(link)).text
        assert len(re.findall(r'href="/answers/\d+"', listed)) == int(n), link


def test_a_value_an_answers_card_lacks_is_left_out(get, con, ids):
    answer = get(f"/answers/{ids['a1']}").text
    assert "Rose tea" in words(answer) and not re.search(r"\b(nan|NaN)\b", words(answer))


def test_a_page_never_read_says_why(get, ids):
    said = words(get(f"/pages/{ids['gone']}").text)
    assert "We have no text of this page: blocked, HTTP 403" in said


# ---- The address -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path, says", [
    ("/answers?engine=chatgpt", "no filter 'engine'"), ("/answers?engines=bing", "unknown engine 'bing'"),
    ("/answers?weeks=x", "whole number from 1 to 12"), ("/answers?weeks=99", "from 1 to 12"), ("/answers?weeks=0", "from 1"),
    ("/answers?prompts=999", "no prompt 999"), ("/answers?brand=<b>x</b>", "unknown brand"),
    ("/answers?fields=nope.x=1", "unknown analysis"), ("/answers?words=OR", "words: "), ("/answers?from_row=900", "past the end"),
    ("/answers?words=a%00b", "no text has"), ("/answers?branded=maybe", "branded is one of"),
    ("/prompts?branded=both", "branded is one of"), ("/prompts?sort=rate", "sort is one of"),
    ("/answers?end=yesterday", "YYYY-MM-DD"), ("/answers?page=99999999999999", "whole number"), ("/?x=1", "no filter 'x'"),
    ("/configuration/brands?item=Oak", "no brand 'Oak'"), ("/configuration/actions?item=x", "has no items"),
    ("/configuration/sites?show=to_review&item=x", "leave item out"), ("/configuration/sites?from_row=900", "past the end"),
    ("/configuration/health?view=x", "view is one of"), ("/configuration/health?since=2026-11-01&view=quality", "since goes with"),
    ("/configuration/health?collection=1", "go with view collection"),
    ("/configuration/health?view=collection&collection=999", "no collection 999"),
    ("/configuration/history?since=x", "YYYY-MM-DD"), ("/configuration/history?section=x", "section is one of")])
def test_a_wrong_address_says_what_is_right(get, capsys, path, says):
    page = get(path)
    assert page.status_code == 400 and says in words(page.text) and "<b>x" not in page.text
    assert "Open this page without filters" in page.text
    assert capsys.readouterr().out == ""   # what was typed isn't logged


def test_what_is_not_there(get, ids):
    for path in ("/answers/999", "/answers/x", "/answers/99999999999999999999", "/pages/999", "/pages/-1", "/configuration/x",
                 "/configuration/history?change=99999"):
        assert get(path).status_code == 404, path
    assert get(f"/pages/{ids['wall']}?version=999").status_code == 400
    assert get(f"/pages/{ids['wall']}?from_char=900000").status_code == 400


def test_an_address_holds_only_what_was_asked():
    asked = address.Asked("/answers", {"weeks": 8, "engines": ["chatgpt", "gemini"], "words": "a&b", "from_row": 50})
    assert asked.link(from_row=0) == "/answers?weeks=8&engines=chatgpt&engines=gemini&words=a%26b"
    assert asked.link("/prompts", address.VIEW) == "/prompts?weeks=8&engines=chatgpt&engines=gemini"
    assert inputs.address("/answers", weeks=4, engines=None, words="") == "/answers"


def test_the_filters_stay_chosen_in_the_form(get):
    page = get(f"/answers?end={END}&engines=gemini&weeks=8&site=guide.example&fields=visits.verdict%3Dgood").text
    for chosen in ('name="engines" value="gemini" checked', '<option value="8" selected>', 'value="guide.example" checked',
                   'value="visits.verdict=good" checked', f'value="{END}"'):
        assert chosen in page, chosen


def test_the_list_goes_on_page_by_page(get, monkeypatch):
    from web import answers
    monkeypatch.setattr(answers, "ROWS", 2)
    path, seen = f"/answers?end={END}", []
    while path:
        page = get(path).text
        seen += re.findall(r'href="/answers/(\d+)"', page)
        onward = re.search(r'<a href="([^"]*)">Next</a>', page)
        path = onward and html.unescape(onward[1])
    assert len(seen) == len(set(seen)) > 4


def test_prompts_are_sorted_as_asked(con, get):
    def order(sort):
        return re.findall(r'data-label="Number">(\d+)</td>', get(f"/prompts?end={END}&sort={sort}").text)
    assert order("number") == sorted(order("number"), key=int) != []
    assert sorted(order("share")) == sorted(order("difference")) == sorted(order("number"))


# ---- Up and down -------------------------------------------------------------------------------------------------------

def test_up_and_down_only_where_the_test_finds_a_change(tmp_path, monkeypatch):
    """Prompt 1 falls from 32 of 32 to 0 of 32, prompt 2 from 8 of 8 to 0 of 8, which the test can't tell."""
    monkeypatch.setattr(config, "DATABASE_URL", None)   # the shared Postgres fixture may be open
    with accounts_database("sqlite", tmp_path) as c:
        db.seed(c)
        for date, says in (("2026-10-08", "Orchard Hall."), ("2026-11-05", "The Hidden Garden.")):
            run = builders.collection(c, date)
            for prompt, times in ((1, 32), (2, 8)):
                for _ in range(times):
                    builders.answer(c, run, prompt, "chatgpt", says)
        c.commit()
        page = pages(c, monkeypatch)("/prompts?end=2026-11-05").text
    first, second = (words("<main" + row) for row in page.split("<tbody>")[1].split("</tr>")[:2])
    assert "0/32 before 32/32 down" in first and "0/8 before 8/8" in second and "down" not in second
    assert "1 of the 2 prompts could be tested here" in words(page)


# ---- Words from outside ------------------------------------------------------------------------------------------------

def test_what_others_wrote_is_never_markup_of_ours(get, ids):
    answer, page = get(f"/answers/{ids['bad']}").text, get(f"/pages/{ids['bad_page']}").text
    listed = get(f"/answers?end={END}&words=spy").text
    for said in (answer, page, listed):
        body = said.split("<main", 1)[1]
        assert not re.search(r"<(script|img|iframe|b|i|u)\b|javascript:[^)]*\"|\son\w+=\"", body)
    assert "&lt;script&gt;alert(1)" in answer and "&lt;script&gt;alert(2)" in page and "&lt;i&gt;Bad" in page
    assert 'href="/people"' not in answer.split("<article>")[1].split("</article>")[0]


def test_an_answer_is_shown_formatted_with_its_brands_marked(get, ids):
    article = get(f"/answers/{ids['bad']}").text.split("<article>")[1].split("</article>")[0]
    assert "<h3>Big" in article and "<table>" in article
    assert '<strong><mark class="us" title="Orchard Hall">Orchard Hall</mark></strong>' in article
    assert '<mark class="other" title="Rosewood Gardens">' in article
    assert re.search(r'<a href="https://good.example/[^"]*" rel="noreferrer noopener nofollow">good</a>', article)


def test_a_time_is_said_to_the_minute():
    assert text.when("2026-11-02T08:01:59+00:00") == "2026-11-02 08:01" and text.when("at 2026-11-02T08:01") == "at 2026-11-02T08:01"
    assert text.when(3) == 3


def test_a_snippets_words_are_strong():
    assert text.snippet("old **roses** <b> **") == "old <strong>roses</strong> &lt;b&gt; **"
    assert text.snippet(None) == ""


# ---- The line above, an empty database, connections ----------------------------------------------------------------------

def test_the_line_says_what_is_wrong(con, get, monkeypatch):
    assert "Latest collection: 2026-11-09." in words(get("/prompts").text)
    monkeypatch.setattr(reading.health, "alerts", lambda con: [{"engine": "gemini", "state": "no sources"}])
    monkeypatch.setattr(reading.retries, "failed", lambda con: [{}, {}])
    said = words(get("/answers").text)
    assert "Sources lost in it: Gemini: no sources." in said and "2 pieces of work failed for good" in said


CONFIGURATION = ("/configuration", "/configuration/history", *[f"/configuration/{s}{q}" for s in sections.VALUES
                                                                 for q in ("", "?show=to_review")],
                 *[f"/configuration/health?view={v}" for v in configuration.VIEWS])


BOARDS = ("/dashboards/overview", "/dashboards/sources", "/dashboards/actions")


@pytest.mark.parametrize("seeded", [False, True])
def test_an_empty_database_opens(tmp_path, monkeypatch, seeded):
    monkeypatch.setattr(config, "DATABASE_URL", None)   # the shared Postgres fixture may be open
    with accounts_database("sqlite", tmp_path) as c:
        if seeded:
            db.seed(c)
            run = builders.collection(c, ended_at=None)
            builders.reply(c, run)
        get = pages(c, monkeypatch)
        for path in ("/", "/about", "/dashboards", *BOARDS, "/prompts", "/answers", *CONFIGURATION):
            page = get(path)
            assert page.status_code == 200 and "No collection has ended yet." in page.text, page.text
            assert ("is under way" in page.text) == seeded
        assert get("/answers/1").status_code == get("/pages/1").status_code == 404


def test_an_ended_collection_without_answers_opens(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)   # the shared Postgres fixture may be open
    with accounts_database("sqlite", tmp_path) as c:
        db.seed(c)
        builders.reply(c, builders.collection(c), status="failed", attempts=5)
        get = pages(c, monkeypatch)
        for path in ("/", "/about", "/dashboards", *BOARDS, "/prompts", "/answers", *CONFIGURATION):
            assert get(path).status_code == 200, path


def test_the_way_to_the_content_comes_first_in_the_tab_order(get):
    for path in ("/", "/answers", f"/dashboards/overview?end={END}"):
        page = get(path).text
        first = re.search(r"<(a|button|input|select|textarea|summary)\b[^>]*>", page.split("<body", 1)[1])
        assert first[0] == '<a class="skip" href="#main">' and '<main id="main"' in page, path


def test_why_a_module_cant_be_shown_is_for_those_who_configure(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)   # the shared Postgres fixture may be open
    with accounts_database("sqlite", tmp_path) as c:
        db.seed(c)
        builders.answer(c, builders.collection(c, "2026-11-05"), 1, "gemini", "Orchard Hall is open.")
        module = {"shows": "figure", "title": "Broken", "measures": ["nope.x"]}
        dashboards.put(c, "broken", {"title": "Broken", "description": "", "weeks": 4, "pinned": False, "position": 9,
                                     "modules": [module]})
        c.commit()
        reader, editor = pages(c, monkeypatch), pages(c, monkeypatch, roles.EDITOR, "linnet")
        c.commit()
        for get, told in ((reader, False), (editor, True)):
            said = words(get("/dashboards/broken").text)
            assert "This module can't be shown." in said and ("unknown analysis" in said) == told


def test_names_stand_in_words_in_sentences_and_headings():
    assert text.in_sentence(basis.US) == "our brands" and text.in_sentence("Orchard Hall") == "Orchard Hall"
    assert text.field_labels(["visits.verdict", "visits.risks.quote"]) == {"visits.verdict": "verdict",
                                                                         "visits.risks.quote": "risks quote"}
    assert text.field_labels(["visits.verdict", "other.verdict"]) == {"visits.verdict": "visits: verdict",
                                                                     "other.verdict": "other: verdict"}


def test_an_excerpt_is_plain_text_with_the_found_words_marked():
    found = "## " + words_.FOUND[0] + "Roses" + words_.FOUND[1] + "\n\n- **open** [all year](https://a.example/b_c)"
    assert words_.excerpt(found) == "**Roses** open all year"


def test_ask_your_assistant_leads_to_how_to_connect_one(con, monkeypatch):
    get = pages(con, monkeypatch, roles.EDITOR, "linnet")
    for path in (f"/dashboards/overview?end={END}", "/about", "/configuration/dashboards"):
        assert 'href="/account#assistant"' in get(path).text, path
    assert 'id="assistant"' in get("/account").text


def test_the_pages_and_the_tools_share_the_connections(world, monkeypatch):
    con, _, get = world
    taken = [readers.connection() for _ in range(readers.MAX_OPEN)]
    for t in taken:
        t.__enter__()
    try:
        assert not readers._slots.acquire(blocking=False)
    finally:
        for t in taken:
            t.__exit__(None, None, None)
    assert get("/prompts").status_code == 200 and readers._slots._value == readers.MAX_OPEN


def test_a_perspective_is_kept_from_page_to_page(get):
    page = get(f"/answers?end={END}&perspective=Orchard+Hall").text
    assert "seen as Orchard Hall" in words(page) and re.search(r'href="/answers/\d+\?perspective=Orchard\+Hall"', page)


# ---- Configuration -----------------------------------------------------------------------------------------------------

def test_the_run_logs_are_for_those_who_configure(world, monkeypatch):
    con, _, get = world
    assert "Run logs" not in get("/configuration").text
    first = con.execute("SELECT MIN(id) FROM logs").fetchone()[0]
    for path in ("/configuration/logs", f"/configuration/logs/{first}"):
        assert get(path).status_code == 403
    for name, role in (("eve", roles.EDITOR), ("adam", roles.ADMIN)):
        see = pages(con, monkeypatch, role, name)
        con.commit()
        listed = see("/configuration/logs").text
        assert "Run logs" in listed and [int(i) for i in re.findall(r'href="/configuration/logs/(\d+)"', listed)] == [
            first + 2, first + 1, first]
        one = see(f"/configuration/logs/{first}").text
        assert "run 0: &lt;script&gt;alert(4)" in one and "Characters 1 to 50000 of" in one and "2 pages read" in one
        assert see(f"/configuration/logs/{first}?from_char=50000").status_code == 200
        assert see(f"/configuration/logs/{first}?from_char=900000").status_code == 400
        assert see("/configuration/logs/999").status_code == see("/configuration/logs/x").status_code == 404


def test_the_runs_go_on_page_by_page(world, monkeypatch):
    con, _, _ = world
    monkeypatch.setattr(configuration, "ROWS", 2)
    see = pages(con, monkeypatch, roles.EDITOR, "eli")
    con.commit()
    assert "Next" in see("/configuration/logs").text
    last = see("/configuration/logs?from_row=2").text
    assert len(re.findall(r'href="/configuration/logs/\d+"', last)) == 1 and "Previous" in last and "Next" not in last
    assert see("/configuration/logs?from_row=3").status_code == 400


def test_who_may_configure_is_told_where(world, monkeypatch):
    con, _, get = world
    assert "Changes are made in" not in get("/configuration").text
    see = pages(con, monkeypatch, roles.EDITOR, "edna", "https://dashboard.orchardhall.example")
    con.commit()
    assert '<a href="https://dashboard.orchardhall.example">the settings app</a>' in see("/configuration/brands").text
    history = "/configuration/history?section=dashboards&amp;item=overview"
    assert history in see("/dashboards/overview").text and history not in get("/dashboards/overview").text
    assert see(html.unescape(history)).status_code == 200


def test_a_changed_dashboard_says_only_what_differs(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)   # the shared Postgres fixture may be open
    with accounts_database("sqlite", tmp_path) as c:
        db.seed(c)
        before = {"title": "Board", "description": None, "modules": [{"title": "Kept", "shows": "figure"},
                                                                    {"title": "Gone", "shows": "text"}]}
        after = {"title": "Board", "description": "", "modules": [{"title": "Kept", "shows": "trend"}]}
        ct.log(c, "ann", "dashboards", "board", before, after)
        c.commit()
        get = pages(c, monkeypatch)
        [change] = tool(c, "get_history", section="dashboards")["rows"]
        page = get(f"/configuration/history?change={change['change']}").text
        said, whole = words(page).split("The whole stored value")
        assert all(" ".join(line.split()) in said for line in change["changed"])
        assert "removed “Gone”" in said and "Board" not in said.split("What changed")[1]
        assert "not given" not in words(page) and "Board" in whole and "Gone" in whole


def test_one_change_is_given_before_and_after(con, get):
    change = tool(con, "get_history", section="sites", item="bad.example")["rows"][0]["change"]
    page = get(f"/configuration/history?change={change}").text
    assert "It wasn't there." in page and "&lt;script&gt;alert(3)" in page and "by ben" not in page and "ben" in words(page)
