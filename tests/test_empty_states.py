"""A new instance's first screens: every dashboard page and every MCP tool on a database with its configuration
(prompts, brands, labels) and a collection run whose jobs are all still queued, but no answers, no pages and no
analysis. Each must show an empty state, never an exception.
Run with: DATABASE_URL= .venv/bin/pytest"""
import asyncio

import pytest
import streamlit as st
from mcp.client.client import Client

from dashboard.queries import metrics as m
from mcpserver import server
from storage import db
from tasks import analyse

END = "2026-11-08"
VIEWS = ["home", "overview", "compare", "explorer", "sources", "seo", "perception", "actions", "prompts", "examples",
         "search", "quality", "pipeline", "configuration", "methodology"]
PERSPECTIVES = [None, "Orchard Hall"]


@pytest.fixture(scope="module", params=["no analysis", "analysis"])
def path(tmp_path_factory, request):
    """Seeded configuration, one run of queued jobs (a provider that refused every submit), nothing else; with the
    test analysis loaded or none."""
    p = tmp_path_factory.mktemp("empty") / "empty.db"
    con = db.connect(p)
    db.seed(con)
    if request.param == "analysis":
        analyse.sync_definitions(con)
    run = con.execute("INSERT INTO runs (run_date, provider, started_at, status) "
                      "VALUES ('2026-11-02', 'oxylabs', '2026-11-02', 'partial') RETURNING id").fetchone()[0]
    for (pid,) in con.execute("SELECT id FROM prompts").fetchall():
        con.execute("INSERT INTO responses (run_id, prompt_id, engine, location, sample_no) "
                    "VALUES (?, ?, 'chatgpt', 'US', 1)", (run, pid))
    con.commit()
    assert bool(con.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]) == (request.param == "analysis")
    con.close()
    return p


@pytest.mark.parametrize("perspective", PERSPECTIVES)
@pytest.mark.parametrize("view", VIEWS)
def test_every_page_renders(path, view, perspective, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    import config
    monkeypatch.setattr(config, "DB_PATH", str(path))
    monkeypatch.setattr(config, "DATABASE_URL", None)
    script = tmp_path / "page.py"
    script.write_text(
        "from storage import db\nfrom dashboard.queries import metrics as m\n"
        f"from dashboard.views import {view}\n"
        f"f = m.Filters('oxylabs', {END!r}, 4)\n"
        f"con = db.connect_readonly(); f = m.with_perspective(con, f, {perspective!r}); con.close()\n"
        f"{view}.render(f)\n")
    st.cache_data.clear()   # the pages' cache is per process: neither read another test's database nor leave this one's
    try:
        at = AppTest.from_file(str(script), default_timeout=60).run()
    finally:
        st.cache_data.clear()
    assert not at.exception, [e.value for e in at.exception]


def calls():
    out = [("get_overview", {}), ("list_prompts", {}), ("list_brands", {}), ("get_definitions", {}),
           ("get_analysis", {}), ("search_answers", {"query": "Orchard Hall"}), ("get_page", {"page_id": 1}),
           ("get_answer", {"response_id": 1})]
    for p in PERSPECTIVES:
        extra = {"perspective": p} if p else {}
        out += [("get_metric", {"metric": k, "mode": mode, **extra}) for k in m.METRICS for mode in ("window", "trend")]
        out += [("get_sources", {"view": v, **extra}) for v in ("top_domains", "top_pages", "mix", "gap_matrix")]
        out += [("get_actions", extra), ("get_examples", {"kind": "brand", **extra}),
                ("get_examples", {"kind": "citation", **extra})]
    return out


def run(path, calls_):
    async def go():
        async with Client(server.build(lambda: db.connect_readonly(path))) as c:
            return [await c.call_tool(name, args) for name, args in calls_]
    return [(r.is_error, r.content[0].text if r.content else "") for r in asyncio.run(go())]


def test_every_mcp_tool_answers(path, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "CALL_LOG", tmp_path / "calls.jsonl")
    cs = calls()
    results = run(path, cs)
    # A page or answer that doesn't exist is a clear "not found"; the analysis figures say there is no analysis;
    # everything else answers.
    failed = [(c, text[:200]) for c, (err, text) in zip(cs, results)
              if err and c[0] not in ("get_page", "get_answer") and "no analysis is configured" not in text]
    assert not failed
    said = {c[0] if c[0] != "get_metric" else c[1]["metric"]: text for c, (err, text) in zip(cs, results) if err}
    con = db.connect_readonly(path)
    no_analysis = not con.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]
    con.close()
    assert ("get_analysis" in said) == no_analysis
    if no_analysis:
        assert "no analysis is configured" in said["get_analysis"] and "no analysis is configured" in said["headline_rate"]


def test_overview_trend_and_gap_matrix_are_empty_frames(path):
    from dashboard.queries import sources
    con = db.connect_readonly(path)
    f = m.Filters("oxylabs", END, 4)
    t = m.trend(m.visibility, con, f)
    assert t.empty and {"brand", "week", "k", "n", "rate", "lo", "hi"} <= set(t.columns)
    g = sources.gap_matrix(con, f)
    assert g.empty and list(g.columns) == ["page_id", "url", "answers", "brand", "kind", "first_pos"]
    con.close()
