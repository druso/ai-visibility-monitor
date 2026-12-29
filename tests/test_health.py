"""Source health per engine (storage/health.py): a collection whose answers lose their sources against the engine's own
earlier ones, or whose replies can't be read, on the Pipeline page, in the tick's summary, on the Overview and Sources pages and in the MCP
server's get_overview."""
import json

import builders
import pytest

import config
import tick
from conftest import DATABASES, database, mcp_reader, needs_postgres, postgres
from mcpserver import tools
from operations import status as ops
from storage import db, health
from tasks import fetch_page

DATES = ["2026-10-05", "2026-10-12", "2026-10-19", "2026-10-26", "2026-11-02", "2026-11-09", "2026-11-16"]


@pytest.fixture(params=DATABASES)
def con(request, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL", None)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "geo.db")
    with database(request.param, tmp_path / "geo.db") as c:
        db.seed(c)
        yield c


def cite(con, answer, pages):
    """The answer cites this many pages of one site, the same ones as every other answer."""
    for n in range(pages):
        builders.source(con, answer, fetch_page.page_for(con, f"https://gardens.example/visit/{n}")["id"])


def add_run(con, date, engines, provider="oxylabs", **more):
    """A collection of `date` with, per engine, (answers, of them with sources, sources each) and what became of more
    questions after them ("no_answer", or a reply's state), e.g. {"chatgpt": (20, 18, 3, "failed")}. Returns its id."""
    run = builders.collection(con, date, provider=provider, **more)
    numbers = [r[0] for r in con.execute("SELECT number FROM prompts ORDER BY id")]
    for engine, (answers, cited, each, *others) in engines.items():
        for i, came in enumerate(["answer"] * answers + list(others)):
            prompt = numbers[i % len(numbers)]
            if came not in ("answer", "no_answer"):
                builders.reply(con, run, prompt, engine, came)
                continue
            r = builders.answer(con, run, prompt, engine, has_answer=int(came == "answer"))
            if i < cited:
                cite(con, r, each)
    con.commit()
    return run


def states(con, engine="chatgpt"):
    return [r["state"] for r in health.history(con) if r["engine"] == engine]


def test_a_steady_engine_is_ok_and_noise_is_not_flagged(con):
    for date, (cited, each) in zip(DATES, [(18, 3), (19, 3), (17, 3), (18, 3), (15, 3), (18, 3)]):
        add_run(con, date, {"chatgpt": (20, cited, each)})
    # 15 of 20 with sources vs a usual 18 (0.83 of it), 2.25 per answer vs 2.7: a bad week, not a loss
    assert states(con) == ["not enough history", "not enough history", "ok", "ok", "ok", "ok"]
    assert health.alerts(con) == []


def test_a_gradual_fall_is_caught_at_the_first_run_under_the_threshold(con):
    for date, cited in zip(DATES, [18, 19, 18, 17, 10, 0]):
        add_run(con, date, {"google_ai_mode": (20, cited, 2)})
    assert states(con, "google_ai_mode") == ["not enough history", "not enough history", "ok", "ok",
                                             "sources fell", "no sources"]
    (alert,) = health.alerts(con)
    assert (alert["engine"], alert["state"], alert["collected_on"], alert["with_sources"]) == \
        ("google_ai_mode", "no sources", DATES[5], 0)
    assert alert["base_share"] == pytest.approx(0.9)   # the flagged run of 2 Nov is not in the baseline
    assert "no sources" in health.describe(alert) and "0 of 20" in health.describe(alert)


def test_fewer_sources_per_answer_alone_is_a_fall(con):
    for date, each in zip(DATES, [4, 4, 4, 2]):
        add_run(con, date, {"gemini": (20, 20, each)})
    assert states(con, "gemini")[-1] == "sources fell"


def test_a_loss_that_lasts_stays_flagged_until_repaired(con):
    for date, cited in zip(DATES, [18, 18, 18, 0, 0, 0, 0]):
        add_run(con, date, {"chatgpt": (20, cited, 2)})
    assert states(con)[3:] == ["no sources"] * 4
    # Re-extraction restores the sources of every lost run: the flags go by themselves.
    for (rid,) in con.execute("SELECT answer_id FROM current_answers WHERE collected_on >= ?",
                              (DATES[3],)).fetchall():
        cite(con, rid, 2)
    con.commit()
    assert health.alerts(con) == []


def test_too_little_to_judge(con):
    add_run(con, DATES[0], {"chatgpt": (20, 18, 2), "gemini": (5, 5, 2)})
    add_run(con, DATES[1], {"chatgpt": (20, 0, 0), "gemini": (5, 0, 0)})
    # one earlier run is enough to see that sources vanished, not to judge a fall
    assert states(con) == ["not enough history", "no sources"]
    assert states(con, "gemini") == ["too few answers", "too few answers"]
    add_run(con, DATES[2], {"chatgpt": (20, 9, 2)})
    assert states(con)[-1] == "not enough history"   # only one unflagged run in the baseline


def forget_roles(con, run, engine, n, skip=0):
    """n of the run's answers no longer tell which pages they cite, after leaving `skip` alone."""
    for (rid,) in con.execute("SELECT answer_id FROM replies WHERE collection_id = ? AND engine = ? ORDER BY id LIMIT ? OFFSET ?",
                              (run, engine, n, skip)).fetchall():
        con.execute("UPDATE sources SET role = NULL WHERE answer_id = ?", (rid,))
        con.execute("UPDATE answers SET not_told = ? WHERE id = ?", ('["cited", "listed"]', rid))
    con.commit()


def test_one_answer_with_unknown_roles_flags_the_run(con):
    """Even in a run too small to judge, and it stays out of the baseline of the next ones."""
    runs = [add_run(con, date, {"chatgpt": (20, 18, 3), "gemini": (3, 3, 2)}) for date in DATES[:4]]
    for engine in ("chatgpt", "gemini"):
        forget_roles(con, runs[3], engine, 1)
    con.execute("UPDATE answers SET not_told = ? WHERE reply_id IN (SELECT id FROM replies WHERE collection_id = ?)",
                ('["listed"]', runs[2]))   # no citation lost
    con.commit()
    assert states(con)[2:] == ["ok", "roles unknown"]
    assert states(con, "gemini")[2:] == ["too few answers", "roles unknown"]
    alert = next(a for a in health.alerts(con) if a["engine"] == "chatgpt")
    assert health.describe(alert).startswith(
        f"chatgpt: roles unknown in collection {runs[3]} ({DATES[3]} 00:00, oxylabs): 1 of 20 answers")
    add_run(con, DATES[4], {"chatgpt": (20, 18, 3)})
    last = [r for r in health.history(con) if r["engine"] == "chatgpt"][-1]
    assert last["state"] == "ok" and last["base_runs"] == 3


def test_unknown_roles_hide_no_worse_state(con):
    """The state is judged over the answers that tell their cited pages; the line says how many don't."""
    # Of the 14 answers left: none cites, too few cite, nearly all do (18 of 20 cite, the unknown ones among them).
    for engine, cited, state, share in (("chatgpt", 6, "no sources", "0 of 14"),
                                        ("gemini", 11, "sources fell", "5 of 14"),
                                        ("google_ai_mode", 19, "roles unknown", "6 of 20")):
        for date in DATES[:3]:
            add_run(con, date, {engine: (20, 18, 3)})
        forget_roles(con, add_run(con, DATES[3], {engine: (20, cited, 3)}), engine, 6)
        row = [r for r in health.history(con) if r["engine"] == engine][-1]
        assert (row["state"], row["told"], row["roles_unknown"]) == (state, 14, 6)
        line = health.describe(row)
        assert f": {share} answers" in line and ("6 more don't tell which pages they cite" in line
                                                 or state == "roles unknown")


def test_a_run_whose_answers_all_hide_their_roles(con):
    for date in DATES[:3]:
        add_run(con, date, {"chatgpt": (20, 18, 3)})
    forget_roles(con, add_run(con, DATES[3], {"chatgpt": (20, 18, 3)}), "chatgpt", 20)
    (alert,) = health.alerts(con)
    assert alert["state"] == "roles unknown" and "20 of 20 answers don't tell" in health.describe(alert)


def test_an_engine_that_rarely_cites_never_alerts(con):
    for date, cited in zip(DATES, [2, 1, 2, 0]):
        add_run(con, date, {"chatgpt": (20, cited, 1)})
    assert states(con)[-1] == "ok"   # 2 of 20 → 0 is noise, not a loss


def test_answers_without_an_ai_answer_and_a_collection_under_way_are_left_out(con):
    for date in DATES[:3]:
        add_run(con, date, {"google_ai_overview": (20, 18, 2, "no_answer", "no_answer", "failed")})
    add_run(con, DATES[3], {"google_ai_overview": (10, 0, 0, "pending")}, ended_at=None)
    rows = health.history(con)
    assert [r["state"] for r in rows] == ["not enough history", "not enough history", "ok"]
    assert (rows[0]["answers"], rows[0]["no_answer"], rows[0]["failed"], rows[0]["share"]) == (20, 2, 1, 0.9)


def test_providers_are_judged_apart(con):
    for date in DATES[:3]:
        add_run(con, date, {"chatgpt": (20, 18, 2)})
    add_run(con, DATES[3], {"chatgpt": (20, 0, 0)}, provider="brightdata")
    assert [r["state"] for r in health.history(con) if r["provider"] == "brightdata"] == ["not enough history"]


def test_the_pipeline_page_the_window_notes_and_the_tick(con, monkeypatch):
    for date, cited in zip(DATES, [18, 18, 18, 0]):
        add_run(con, date, {"chatgpt": (20, 18, 2), "google_ai_mode": (20, cited, 2)})
    check = next(x for x in ops.checks(con) if x["check"] == "Every engine's latest collection has its usual sources")
    assert not check["ok"] and not check["required"] and "google_ai_mode: no sources" in check["detail"]
    (a,) = ops.source_health_alerts(con)
    assert a["state"] == "no sources" and "redirects" not in a["line"]
    table = ops.source_health(con, last=2)
    assert len(table) == 4 and table.iloc[0]["due_at"] == f"{DATES[3]} 00:00"
    assert [r["engine"] for r in health.flagged(con, "oxylabs", DATES[2], DATES[3])] == ["google_ai_mode"]
    assert health.flagged(con, "oxylabs", DATES[2], DATES[3], engines=("chatgpt",)) == []
    assert health.flagged(con, "oxylabs", DATES[0], DATES[2]) == []

    monkeypatch.setattr(tick.replies, "authorize", lambda provider: False)
    monkeypatch.setattr(tick.jobqueue, "TASKS", {})
    monkeypatch.setattr(tick.redirects, "resolve", lambda c, seconds: {})
    run = con.execute("SELECT MAX(id) FROM collections").fetchone()[0]
    assert f"source health: google_ai_mode no sources (oxylabs collection {run})" in tick.tick(con, False)


def redirect(con, run, engine, status, error=None):
    reply = con.execute("SELECT id FROM replies WHERE collection_id = ? AND engine = ? LIMIT 1", (run, engine)).fetchone()[0]
    n = con.execute("SELECT COUNT(*) FROM reply_redirects").fetchone()[0]
    con.execute("INSERT INTO reply_redirects (reply_id, url, status, error) VALUES (?, ?, ?, ?)",
                (reply, f"https://www.google.com/goto?url=t{n}", status, error))
    con.commit()


@pytest.mark.parametrize("status, said", [("failed", "2 redirects failed"), ("given_up", "2 redirects never looked up")])
def test_unresolved_redirects_are_a_loss_and_named(con, status, said):
    runs = [add_run(con, date, {"google_ai_mode": (20, cited, 2)}) for date, cited in zip(DATES, [18, 18, 18, 4])]
    for _ in range(2):
        redirect(con, runs[3], "google_ai_mode", status, "not looked up before the next collection")
    redirect(con, runs[3], "google_ai_mode", "resolved")
    assert states(con, "google_ai_mode")[-1] == "sources fell"
    assert ops.source_health_alerts(con)[0]["line"].endswith(f"; {said}")


def test_redirects_the_settings_forbid_are_shown_and_not_flagged(con):
    """An instance that obeys robots.txt would otherwise be alerted for good; such a collection is no baseline either."""
    for date, cited in zip(DATES, [18, 18, 18, 0, 0]):
        run = add_run(con, date, {"google_ai_mode": (20, cited, 2)})
        if not cited:
            redirect(con, run, "google_ai_mode", "given_up", health.FORBIDDEN)
            forget_roles(con, run, "google_ai_mode", 20)
    add_run(con, DATES[5], {"google_ai_mode": (20, 18, 2)})
    assert states(con, "google_ai_mode")[3:] == ["not looked up", "not looked up", "ok"]
    assert health.history(con)[-1]["base_runs"] == 3
    assert health.flagged(con, "oxylabs", DATES[0], DATES[5]) == []


def test_replies_that_cannot_be_read_flag_the_collection(con):
    """More than a third of at least min_answers replies; what is left is judged as usual otherwise."""
    least = config.SOURCE_HEALTH["min_answers"]
    for date in DATES[:3]:
        add_run(con, date, {"chatgpt": (20, 18, 2), "gemini": (20, 18, 2), "google_ai_mode": (20, 18, 2)})
    add_run(con, DATES[3], {"chatgpt": (13, 12, 2, *["unreadable"] * 7), "gemini": (14, 13, 2, *["unreadable"] * 6),
                            "google_ai_mode": (0, 0, 0, *["unreadable"] * (least - 1), "failed")})
    assert [states(con, e)[-1] for e in ("chatgpt", "gemini", "google_ai_mode")] == [
        "unreadable", "ok", "too few answers"]
    (alert,) = health.alerts(con)
    assert (alert["unreadable"], alert["received"]) == (7, 20)
    assert "chatgpt: unreadable in collection" in health.describe(alert) and "7 of 20 replies" in health.describe(alert)


def test_a_repaired_parser_takes_the_flag_away(con):
    run = add_run(con, DATES[0], {"gemini": (1, 1, 2, *["unreadable"] * 11)})
    assert states(con, "gemini") == ["unreadable"]
    for (reply,) in con.execute("SELECT id FROM replies WHERE status = 'unreadable' AND collection_id = ?", (run,)).fetchall():
        cite(con, builders.read(con, reply), 2)
    con.commit()
    assert health.alerts(con) == [] and states(con, "gemini") == ["not enough history"]


@pytest.mark.parametrize("view", ["pipeline", "overview", "sources"])
def test_the_pages_show_a_flagged_engine(view, tmp_path, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    path = tmp_path / "geo.db"
    c = db.connect(path)
    db.seed(c)
    for date, cited in zip(DATES, [18, 18, 18, 0]):
        add_run(c, date, {"chatgpt": (20, 18, 2), "google_ai_mode": (20, cited, 2)})
    c.close()
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.setattr(config, "DATABASE_URL", None)
    script = tmp_path / "page.py"
    script.write_text("from figures import basis, metrics, windows\n"
                      f"from dashboard.views import {view}\n"
                      f"{view}.render(basis.Filters('oxylabs', {DATES[3]!r}, 4))\n")
    st.cache_data.clear()
    try:
        at = AppTest.from_file(str(script), default_timeout=60).run()
    finally:
        st.cache_data.clear()
    assert not at.exception, [e.value for e in at.exception]
    shown = " ".join(x.value for x in [*at.error, *at.warning, *at.caption, *at.markdown])
    assert "google_ai_mode" in shown and "no sources" in shown and "chatgpt: no sources" not in shown


# ---- The MCP server's get_overview ----------------------------------------------------------------------------------

def overview(con):
    return json.loads(json.dumps(tools.get_overview(con)))


def brief(rows):
    return [(r["provider"], r["engine"], r["due_at"][:10], r["state"]) for r in rows]


def test_the_overview_tool_gives_each_engines_state_and_the_flagged_runs_of_the_window(con):
    lost_on = {"google_ai_mode": DATES[6], "chatgpt": DATES[3], "google_ai_overview": DATES[2]}
    runs = {date: add_run(con, date, {e: (20, 0 if lost_on.get(e) == date else 18, 2) for e in config.ENGINES})
            for date in DATES}
    out = overview(con)
    assert out["default_scope"]["window"]["start"] == DATES[3]
    got = out["source_health"]
    assert brief(got["latest"]) == [("oxylabs", e, DATES[6], "no sources" if e == "google_ai_mode" else "ok")
                                    for e in sorted(config.ENGINES)]
    # chatgpt's loss on the window's first day still lowers its figures; google_ai_overview's, a week before, doesn't.
    assert brief(got["flagged"]) == [("oxylabs", "chatgpt", DATES[3], "no sources"),
                                     ("oxylabs", "google_ai_mode", DATES[6], "no sources")]
    assert got["flagged"][1] == {
        "engine": "google_ai_mode", "provider": "oxylabs", "collection_id": runs[DATES[6]],
        "due_at": f"{DATES[6]}T00:00:00+00:00",
        "state": "no sources", "detail": f"google_ai_mode: no sources in collection {runs[DATES[6]]} ({DATES[6]} 00:00, "
                                         "oxylabs): "
                                         "0 of 20 answers cite a source (0%), 0.0 per answer; usually 90%, 1.8"}


def test_the_overview_tool_flags_a_latest_run_older_than_the_window(con):
    for date, cited in zip(DATES, [18, 18, 0]):
        add_run(con, date, {"chatgpt": (20, cited, 2)}, provider="brightdata")
    add_run(con, DATES[6], {"chatgpt": (20, 18, 2)})
    got = overview(con)["source_health"]
    assert brief(got["latest"]) == [("brightdata", "chatgpt", DATES[2], "no sources"),
                                    ("oxylabs", "chatgpt", DATES[6], "not enough history")]
    assert brief(got["flagged"]) == [("brightdata", "chatgpt", DATES[2], "no sources")]


def test_the_overview_tool_counts_each_providers_own_default_window(con):
    """A provider no longer collected: its default window ends with its own latest run, not the current provider's."""
    for date, cited in zip(DATES, [18, 18, 0, 18]):
        add_run(con, date, {"chatgpt": (20, cited, 2)}, provider="brightdata")
    add_run(con, "2026-12-14", {"chatgpt": (20, 18, 2)})
    out = overview(con)
    assert out["default_scope"]["window"]["start"] > DATES[3]
    assert brief(out["source_health"]["latest"])[0] == ("brightdata", "chatgpt", DATES[3], "ok")
    assert brief(out["source_health"]["flagged"]) == [("brightdata", "chatgpt", DATES[2], "no sources")]


NOT_READABLE = {"error": "not readable: the database role lacks SELECT on reply_redirects (re-run --role-sql)"}


def test_the_overview_tool_without_the_grant_gives_the_rest(con, monkeypatch):
    add_run(con, DATES[0], {"chatgpt": (20, 18, 2)})
    whole = overview(con)
    monkeypatch.setattr(tools, "_reads_redirects", lambda c: False)
    assert overview(con) == {**whole, "source_health": NOT_READABLE}


@needs_postgres
def test_the_mcp_role_reads_source_health_once_granted():
    """Through a login made by role_sql(), then with SELECT on reply_redirects taken away."""
    with postgres() as url:
        admin = db.connect()
        db.seed(admin)
        for date, cited in zip(DATES, [18, 18, 0]):
            add_run(admin, date, {"chatgpt": (20, cited, 2)})
        admin.commit()
        with mcp_reader(url) as (login_url, group):
            def as_login():
                with pytest.MonkeyPatch.context() as mp:   # undone here, before postgres() restores its own value
                    mp.setattr(config, "DATABASE_URL", login_url)
                    con = db.connect_readonly()
                try:
                    assert con.execute("SELECT current_user").fetchone()[0].startswith(group)
                    return overview(con)
                finally:
                    con.close()
            granted = as_login()
            assert brief(granted["source_health"]["flagged"]) == [("oxylabs", "chatgpt", DATES[2], "no sources")]
            admin.execute(f"REVOKE SELECT ON reply_redirects FROM {group}")
            admin.commit()
            assert as_login() == {**granted, "source_health": NOT_READABLE}
        admin.close()
