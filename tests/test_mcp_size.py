"""No reply passes reply.MAX_CHARS, on a made-up world larger than a real instance: more prompts, brands, labels and pages,
an answer with more sources, a longer page. Every tool and view, asked for all its rows; what is left out is said."""
import builders
import metrics_db
import pytest
import test_mcp_content
from test_mcp import ALL_OF, END, EVERY_CALL
from tool_calls import call

from storage import config_tables

PROMPTS, BRANDS, SITES, ANSWERS = 120, 60, 300, 240
WORDS = "Which estate near Ellerton has old roses, a walled garden and a pond, and what does a day there cost? "


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    con = metrics_db.build(tmp_path_factory.mktemp("size") / "t.db")
    test_mcp_content.fill(con)
    for n in range(PROMPTS):
        config_tables.put_prompt(con, "ann", f"{WORDS * 2}({n})", "A", "Group A", analyses=("visits",))
    names = [f"The Walled Garden of Ellerton number {n}x" for n in range(BRANDS)]
    for n, name in enumerate(names):
        config_tables.put_brand(con, "ann", name, "competitor", [rf"\b{name.lower()}\b"], note=WORDS)
    pages = [builders.page(con, f"gardens-{n}.example/a-long-address/{'rose-' * 20}{n}", f"{names[n % BRANDS]}. {WORDS * 20}")
             for n in range(SITES)]
    for n in range(SITES // 2):
        config_tables.put_label(con, "ann", f"gardens-{n}.example", "editorial", note=WORDS)
    run = builders.collection(con, "2026-11-08")
    numbers = [r[0] for r in con.execute("SELECT number FROM prompts ORDER BY number DESC LIMIT ?", (PROMPTS,))]
    for n in range(ANSWERS):
        text = " ".join(names[(n + i) % BRANDS] for i in range(12)) + ". " + WORDS * (200 if n == 0 else 10)
        a = builders.answer(con, run, numbers[n % PROMPTS], ("chatgpt", "gemini")[n % 2], text)
        for i in range(60 if n == 0 else 4):
            con.execute("INSERT INTO sources (answer_id, page_id, url, role, rank) SELECT ?, id, url, 'cited', ? FROM pages "
                        "WHERE id = ?", (a, i + 1, pages[(n * 3 + i) % SITES]))   # read together, at the end
        builders.output(con, "visits", [("", 0, "verdict", 0, "mixed"),
                                        *[row for i in range(8) for row in (("flaws", i + 1, "topic", 0, "price"),
                                                                            ("flaws", i + 1, "quote", 0, WORDS * 3))]], a)
    builders.light_again(con)
    con.commit()
    yield con
    con.close()


@pytest.mark.parametrize("tool, given", EVERY_CALL, ids=[f"{i}-{t}" for i, (t, _) in enumerate(EVERY_CALL)])
def test_no_reply_is_too_long_however_much_is_asked_for(con, tool, given):
    call(con, tool, **given)   # fails over reply.MAX_CHARS
    if tool in ("get_figures", "get_sources", "get_actions", "find_answers", "find_pages", "get_health", "get_history"):
        call(con, tool, **{**given, "limit": 200})
    if tool == "get_config" and "section" in given:
        call(con, tool, **given, limit=200)


def test_the_longest_answer_and_page_come_in_parts(con):
    answer = con.execute("SELECT answer_id FROM current_answers ORDER BY LENGTH(answer_md) DESC LIMIT 1").fetchone()[0]
    page = con.execute("SELECT page_id FROM page_texts ORDER BY LENGTH(text_md) DESC LIMIT 1").fetchone()[0]
    for tool, given in (("get_answer", {"answer": answer, **ALL_OF}),
                        ("get_page", {"page": page, "include": ["cited_by", "links", "versions", "analyses"]})):
        out = call(con, tool, **given, max_chars=12_000)
        assert out["text"] and out["next_from_char"] == len(out["text"])


@pytest.mark.parametrize("tool, given", [
    ("find_answers", {"branded": "non-branded", **END}), ("get_figures", {"measures": ["visibility"], "by": ["prompt"], **END}),
    ("get_sources", {"view": "pages", **END}), ("get_config", {"section": "prompts"}), ("get_history", {})])
def test_going_on_from_next_from_gives_every_row_once(con, tool, given):
    rows, start, replies = [], 0, 0
    while start is not None:
        found = call(con, tool, **given, limit=200, from_row=start)
        assert len(rows) == start
        rows += found["rows"]
        start, replies = found.get("next_from"), replies + 1
        assert replies < 200
    assert replies > 1 and len(rows) == found["total"]
