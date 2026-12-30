"""A new instance's first screens: every dashboard page and every MCP tool on a database with its configuration
(prompts, brands, labels) and a collection run whose jobs are all still queued, but no answers, no pages and no
analysis. Each must show an empty state, never an exception.
Run with: .venv/bin/pytest"""
import asyncio

import builders
import pytest
import streamlit as st
from mcp.client.client import Client

from accounts import roles
from figures import basis, metrics, windows
from mcpserver import server
from operations import sections
from storage import db

END = "2026-11-08"
VIEWS = ["home", "overview", "compare", "explorer", "sources", "seo", "perception", "actions", "prompts", "examples",
         "search", "quality", "pipeline", "configuration", "methodology"]
PERSPECTIVES = [None, "Orchard Hall"]


@pytest.fixture(scope="module", params=["no analysis", "analysis"])
def path(tmp_path_factory, request):
    """Seeded configuration, one collection whose questions all failed, nothing else; with the
    test analysis loaded or none."""
    p = tmp_path_factory.mktemp("empty") / "empty.db"
    con = db.connect(p)
    db.seed(con)
    if request.param == "no analysis":
        for table in ("analyses", "eval_cases"):
            con.execute(f"DELETE FROM {table}")
    run = builders.collection(con)
    for (number,) in con.execute("SELECT number FROM prompts").fetchall():
        builders.reply(con, run, number, status="failed", attempts=5)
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
        "from storage import db\nfrom figures import basis, metrics, windows\n"
        f"from dashboard.views import {view}\n"
        f"f = basis.Filters('oxylabs', {END!r}, 4)\n"
        f"con = db.connect_readonly(); f = basis.with_perspective(con, f, {perspective!r}); con.close()\n"
        f"{view}.render(f)\n")
    st.cache_data.clear()   # the pages' cache is per process: neither read another test's database nor leave this one's
    try:
        at = AppTest.from_file(str(script), default_timeout=60).run()
    finally:
        st.cache_data.clear()
    assert not at.exception, [e.value for e in at.exception]


def calls():
    out = [("get_overview", {}), ("get_data_model", {}), ("get_raw", {"kind": "reply", "id": 1}), ("get_page", {"page": 1}),
           ("get_answer", {"answer": 1}), ("get_analysis_setup", {}), ("compare_analyses", {"first": "a", "second": "b"}),
           ("get_history", {}), ("get_config", {})]
    out += [("get_config", {"section": s, "show": show}) for s in sections.VALUES for show in ("values", "to_review")]
    out += [("get_health", {"view": v}) for v in ("status", "collection", "failures", "analyses", "quality", "costs")]
    for p in PERSPECTIVES:
        extra = {"perspective": p} if p else {}
        out += [("get_figures", {"measures": [k], **extra, **({"by": ["site"]} if m.unit and m.unit[0] == "site" else {})})
                for k, m in metrics.METRICS.items() if k not in ("headline_rate", "page_citation_rate")]
        out += [("get_sources", {"view": v, **extra}) for v in ("sites", "pages", "mix", "gaps")]
        out += [("get_actions", extra), ("find_answers", extra), ("find_pages", {"words": "Orchard Hall", **extra})]
    return out


def run(path, calls_):
    async def go():
        async with Client(server.build({**server.CONNECTIONS, roles.READ: lambda: db.connect_readonly(path)})) as c:
            return [await c.call_tool(name, args) for name, args in calls_]
    return [(r.is_error, r.content[0].text if r.content else "") for r in asyncio.run(go())]


def test_every_mcp_tool_answers_or_says_why_not(path, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "CALL_LOG", tmp_path / "calls.jsonl")
    cs = calls()
    refused = [(c[0], text) for c, (err, text) in zip(cs, run(path, cs)) if err]
    assert not [x for x in refused if "internal error" in x[1]]
    said_why = dict(refused)
    con = db.connect_readonly(path)
    collected = con.execute("SELECT COUNT(*) FROM collections WHERE ended_at IS NOT NULL").fetchone()[0]
    analyses = con.execute("SELECT COUNT(*) FROM analyses").fetchone()[0]
    con.close()
    always = {"get_overview", "get_data_model", "get_config", "get_history"}
    assert not always & set(said_why)
    assert ("no LLM analysis yet" in said_why.get("get_analysis_setup", "")) == (not analyses)
    windowed = {"get_figures", "get_sources", "get_actions", "find_answers", "find_pages"}
    if collected:
        assert not windowed & set(said_why)
    else:
        assert all("no collection has ended" in said_why[t] for t in windowed)


def test_overview_trend_and_gap_matrix_are_empty_frames(path):
    from figures import sources
    con = db.connect_readonly(path)
    f = basis.Filters("oxylabs", END, 4)
    t = windows.trend(metrics.visibility, con, f)
    assert t.empty and {"brand", "week", "k", "n", "rate", "lo", "hi"} <= set(t.columns)
    g = sources.gap_matrix(con, f)
    assert g.empty and list(g.columns) == ["page_id", "url", "answers", "brand", "kind", "first_pos"]
    con.close()
