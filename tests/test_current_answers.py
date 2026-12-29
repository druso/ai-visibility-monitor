"""Which answers the figures count: one per reply (the last one read from it), of ended collections, whatever became of
their prompt since. On SQLite, and on Postgres with TEST_DATABASE_URL. Run with:  .venv/bin/pytest"""

from dataclasses import replace

import builders
import pandas as pd
import pytest
from chatgpt_reply import Cite, reply

from analysis import light
from collection import reading
from conftest import DATABASES, database
from extraction import parsers
from figures import answers, basis, evidence, metrics, seo, sources, windows
from operations import quality
from storage import db, health
from test_collection import SERP
from test_extract import BASE, gemini

F = basis.Filters("oxylabs", "2026-11-15", 2)
GUIDE = "https://guide.example/orchard"
CHATGPT = reply([["The Orchard Hall is lovely.", Cite(GUIDE)]], [(GUIDE, "text")])


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    """Three weekly collections of prompts 1 to 3, read from raw replies; the figures read the last two."""
    with database(request.param, tmp_path / "t.db") as c:
        db.seed(c)
        for date in ("2026-10-28", "2026-11-04", "2026-11-11"):
            collect(c, date)
        builders.light_again(c)
        yield c


def collect(con, date, **more):
    collection = builders.collection(con, date, **more)
    for prompt in (1, 2, 3):
        for engine, raw in (("gemini", gemini(BASE)), ("chatgpt", CHATGPT), ("google_ai_overview", SERP)):
            builders.received(con, collection, raw, prompt, engine)
    con.commit()
    assert reading.read_received(con) == {"read": 9}
    return collection


def figures(con):
    """What every page with figures reads, but the answers' ids, which a replay changes."""
    out = {f"{key} by {by}": fn(con, F, by=by) for key, fn in metrics.METRICS.items() if key != "headline_rate"
           for by in ((), ("engine",), ("week",))}
    out |= {f"{key} trend": windows.trend(fn, con, F) for key, fn in metrics.METRICS.items() if key != "headline_rate"}
    out |= {f"{key} compared": windows.compare(fn, con, F) for key, fn in metrics.METRICS.items() if key != "headline_rate"}
    out |= {"sources": sources.top_domains(con, F), "pages": sources.top_pages(con, F), "mix": sources.mix(con, F),
            "gaps": sources.gap_matrix(con, F), "searches": seo.searches(con, F),
            "engines": quality.answers_by_engine(con, F), "grid": answers.prompt_grid(con, F),
            "found": answers.search(con, F, "Orchard Hall"), "answers": basis.answers(con, replace(F, branded=None)),
            "examples": evidence.brand_answers(con, F, "Orchard Hall"),
            "week": windows.latest_week(con, "oxylabs"), "health": pd.DataFrame(health.history(con))}
    return {k: _comparable(v) for k, v in out.items()}


def _comparable(v):
    if not isinstance(v, pd.DataFrame):
        return v
    v = v.drop(columns=[c for c in v.columns if c in ("answer_id", "source_id")])
    return sorted(map(str, v.to_dict("records")))


def test_the_figures_count_what_was_collected(con):
    rate = metrics.visibility(con, F, brands=["Orchard Hall"]).iloc[0]
    assert (rate["k"], rate["n"]) == (12, 12)   # 2 collections x 3 prompts x 2 engines that answered
    f = figures(con)
    assert len(f["found"]) == 12 and len(f["answers"]) == 12
    # No AI Overview was shown, and nothing else is empty but these.
    assert [k for k, v in f.items() if not len(v) and not k.startswith("cited_when_")
            and k not in ("gaps", "candidates", "searches", "naming us")] == []


def test_a_replay_moves_no_figure(con):
    before, old = figures(con), {t: con.execute(f"SELECT * FROM {t} ORDER BY id").fetchall()
                                 for t in ("answers", "sources", "organic_results", "quotes")}
    counts = {t: len(rows) for t, rows in old.items()}
    assert builders.read_again(con) == {"read": 27}
    builders.light_again(con)
    assert figures(con) == before
    for t, rows in old.items():
        now = [tuple(r) for r in con.execute(f"SELECT * FROM {t} ORDER BY id")]
        assert now[:counts[t]] == [tuple(r) for r in rows] and len(now) == 2 * counts[t]
    assert con.execute("SELECT COUNT(*), COUNT(DISTINCT reply_id), MIN(answer_id) FROM current_answers"
                       ).fetchone()[:] == (27, 27, 28)
    # The replaced one still opens by its id, and names the one that counts.
    one = answers.answer(con, F, 1)["answer"]
    assert one["answer_md"] and one["replaced_by"] == con.execute("SELECT answer_id FROM replies WHERE id = 1"
                                                                  ).fetchone()[0]


def test_a_reply_that_becomes_readable_or_no_longer_is(con, monkeypatch):
    """The first joins the figures, the second keeps its earlier answer."""
    lost = con.execute("SELECT id FROM replies WHERE engine = 'chatgpt' ORDER BY id DESC").fetchone()[0]
    collection = con.execute("SELECT MAX(id) FROM collections").fetchone()[0]
    odd = builders.received(con, collection, {"odd": True}, 1, "gemini")
    assert reading.read_received(con) == {"unreadable": 1}
    before = figures(con)
    real = parsers.parse

    def newer(provider, engine, raw):
        if engine == "chatgpt":
            raise KeyError("a parser bug")
        return real(provider, engine, gemini(BASE) if raw == {"odd": True} else raw)
    monkeypatch.setattr(parsers, "parse", newer)
    kept = con.execute("SELECT answer_id FROM replies WHERE id = ?", (lost,)).fetchone()[0]
    assert builders.read_again(con, everything=False) == {"read": 1}   # only what today's parser hasn't read
    assert builders.read_again(con) == {"read": 19, "kept their answer (not readable any more)": 9}
    assert tuple(con.execute("SELECT status, answer_id FROM replies WHERE id = ?", (lost,)).fetchone()) == ("read", kept)
    assert con.execute("SELECT status FROM replies WHERE id = ?", (odd,)).fetchone()[0] == "read"
    after = figures(con)
    assert len(after["answers"]) == len(before["answers"]) + 1
    assert metrics.visibility(con, F, brands=["Orchard Hall"]).iloc[0]["n"] == 13


def test_a_collection_under_way_moves_no_figure_until_it_ends(con):
    before = figures(con)
    late = collect(con, "2026-11-12", ended_at=None)
    builders.reply(con, late, 1, "google_ai_mode")
    builders.reply(con, late, 1, "google_ai_mode", "pending")
    con.commit()
    assert figures(con) == before
    assert health.under_way_line(con) == ("The collection of 12 November is under way: 9 of 11 replies are in. The "
                                          "figures don't count it yet.")
    con.execute("UPDATE replies SET status = 'failed' WHERE engine = 'google_ai_mode'")
    con.execute("UPDATE collections SET ended_at = '2026-11-12T03:00:00+00:00' WHERE id = ?", (late,))
    assert len(figures(con)["answers"]) == len(before["answers"]) + 6 and health.under_way_line(con) is None


def test_a_prompt_switched_off_keeps_its_answers(con):
    before = figures(con)
    con.execute("UPDATE prompts SET active = 0 WHERE number = 2")
    con.commit()
    builders.light_again(con)
    assert figures(con) == before
