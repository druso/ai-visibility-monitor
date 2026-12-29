"""The read-only MCP server: the read-only connection, JSON conversion, every tool on the hand-made
database of tests/metrics_db.py (the figures are the dashboard's, the tables read are all granted), bad parameters,
the descriptions, the role SQL, the start-up refusal of a writable role, and one session over stdio.
Run with: .venv/bin/pytest"""
import asyncio
import json
import re
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import builders
import metrics_db
import numpy as np
import pandas as pd
import pytest
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

import mcp_server
from accounts import roles
from conftest import mcp_reader, needs_postgres, postgres
from dashboard.queries import metrics as m
from mcpserver import GRANTED, descriptions, jsonify, oauth, role_sql, server, tools
from storage import db, export

ROOT = Path(__file__).parent.parent


@pytest.fixture(scope="module")
def path(tmp_path_factory):
    p = tmp_path_factory.mktemp("mcp") / "t.db"
    metrics_db.build(p).close()
    return p


@pytest.fixture(autouse=True)
def call_log(tmp_path, monkeypatch):
    log = tmp_path / "mcp_calls.jsonl"
    monkeypatch.setattr(server, "CALL_LOG", log)
    return log


def run(path, calls, reads=None):
    """[(is_error, text)] of the calls [(tool, args)] through an in-process client. `reads`, a set, collects the
    tables the queries read (SQLite authorizer), less those a view reads for them: on Postgres that needs no grant."""
    def connect():
        con = db.connect_readonly(path)
        if reads is not None:
            def auth(action, table, _column, _database, view):
                if action == sqlite3.SQLITE_READ and table and not view:
                    reads.add(table)
                return sqlite3.SQLITE_OK
            con.set_authorizer(auth)
        return con

    async def go():
        async with Client(server.build({roles.READ: connect})) as c:
            out = []
            for name, args in calls:
                r = await c.call_tool(name, args)
                out.append((r.is_error, r.content[0].text if r.content else ""))
            return out
    return asyncio.run(go())


def call(path, tool, **args):
    (err, text), = run(path, [(tool, args)])
    assert not err, text
    return json.loads(text)


def error(path, tool, **args):
    (err, text), = run(path, [(tool, args)])
    assert err, text
    return text


# ---- Connection and JSON -------------------------------------------------------------------------------------------

def test_readonly_sqlite_refuses_writes_and_missing_files(path, tmp_path):
    con = db.connect_readonly(path)
    assert con.execute("SELECT COUNT(*) FROM collections").fetchone()[0] == 2
    with pytest.raises(sqlite3.OperationalError):
        con.execute("DELETE FROM collections")
    con.close()
    with pytest.raises(FileNotFoundError):
        db.connect_readonly(tmp_path / "none.db")
    assert not (tmp_path / "none.db").exists()


def test_a_lost_postgres_connection_is_given_up(monkeypatch):
    import psycopg
    seen = {}
    monkeypatch.setattr(psycopg, "connect", lambda url, **options: seen.update(options))
    monkeypatch.setattr(db.config, "DATABASE_URL", "postgresql://reader@localhost/test")
    db.connect_readonly()
    assert {k: v for k, v in seen.items() if k.startswith(("keepalives", "tcp_"))} == {
        "keepalives": 1, "keepalives_idle": 10, "keepalives_interval": 5, "keepalives_count": 3,
        "tcp_user_timeout": 30_000}   # milliseconds
    assert "statement_timeout=15000" in seen["options"]


def test_jsonify_plain_values():
    df = pd.DataFrame({"i": np.array([1], dtype=np.int64), "f": [np.float64(0.123456)], "nan": [np.nan],
                       "na": pd.array([pd.NA], dtype="Int64"), "t": [pd.Timestamp("2026-11-02")],
                       "b": [np.bool_(True)], "bytes": [b"x"], "s": ["a"]})
    rows, total, truncated = jsonify.records(df, limit=5)
    assert rows == [{"i": 1, "f": 0.1235, "nan": None, "na": None, "t": "2026-11-02T00:00:00", "b": True,
                     "bytes": None, "s": "a"}]
    assert (total, truncated) == (1, False)
    json.dumps(rows)
    assert jsonify.table(pd.DataFrame({"x": range(3)}), limit=2) == {"rows": [{"x": 0}, {"x": 1}], "total": 3,
                                                                    "truncated": True}


# ---- Tools ---------------------------------------------------------------------------------------------------------

EVERY_CALL = [
    ("get_overview", {}), ("list_prompts", {}), ("list_brands", {}),
    *[("get_metric", {"metric": k}) for k in m.METRICS],
    ("get_metric", {"metric": "visibility", "mode": "window", "by": ["week", "engine"]}),
    ("get_metric", {"metric": "share_of_voice", "mode": "trend", "brands": [m.US]}),
    *[("get_sources", {"view": v}) for v in ("top_domains", "top_pages", "mix", "gap_matrix")],
    ("get_page", {"page_id": 3}), ("get_page", {"page_id": 1}),
    ("get_analysis", {}), ("get_analysis", {"field": "prominence"}), ("get_analysis", {"item_type": "page"}),
    ("get_examples", {"kind": "brand", "condition": "not_named"}),
    ("get_examples", {"kind": "field", "field": "prominence", "value": "key"}),
    ("get_examples", {"kind": "citation", "citation_scope": "ours"}),
    ("search_answers", {"query": "Rosewood Gardens"}), ("get_answer", {"answer_id": 1}),
    ("get_actions", {}), ("get_definitions", {}), ("get_definitions", {"key": "visibility"}),
]
SQLITE_ONLY = {"answers_fts"}   # full-text search; on Postgres answers.answer_tsv


def test_every_tool_answers_and_reads_only_granted_tables(path):
    reads = set()
    results = run(path, [(t, {**a, "end": "2026-11-08"} if t not in NO_WINDOW else a) for t, a in EVERY_CALL], reads)
    failed = [(c, text) for c, (err, text) in zip(EVERY_CALL, results) if err]
    assert not failed
    tables = {t for t in reads if not t.startswith("sqlite_") and not t.startswith(tuple(SQLITE_ONLY))}
    assert tables <= set(GRANTED), f"read but not granted: {sorted(tables - set(GRANTED))}"


NO_WINDOW = {"get_overview", "list_prompts", "list_brands", "get_page", "get_answer", "get_definitions"}


def test_metric_is_the_dashboards(path):
    out = call(path, "get_metric", metric="visibility", mode="window", end="2026-11-08", brands=[m.US])
    con = db.connect_readonly(path)
    want = m.visibility(con, m.Filters("oxylabs", "2026-11-08", 4), brands=[m.US])
    con.close()
    assert [(r["brand"], r["k"], r["n"]) for r in out["rows"]] == \
           [(b, int(k), int(n)) for b, k, n in zip(want["brand"], want["k"], want["n"])]
    assert out["window"] == {"start": "2026-10-12", "end": "2026-11-08", "previous_start": "2026-09-14",
                             "previous_end": "2026-10-11"}
    assert out["definition"]["denominator"] and out["filters"]["us"] == m.US


def test_defaults_are_the_sidebars(path):
    out = call(path, "get_metric", metric="ai_answer_rate")
    assert out["window"]["end"] == "2026-11-15"          # the week of the latest run (2026-11-09)
    assert out["filters"]["provider"] == "oxylabs" and out["filters"]["weeks"] == 4 and out["mode"] == "compare"


def test_a_default_perspective_is_used_when_none_is_passed(path, monkeypatch):
    monkeypatch.setattr(tools.config, "PERSPECTIVE", "River Cabins")
    out = call(path, "get_metric", metric="visibility", end="2026-11-08")
    assert out["filters"]["us"] == "River Cabins"
    assert out == call(path, "get_metric", metric="visibility", end="2026-11-08", perspective="River Cabins")
    as_one = call(path, "get_metric", metric="visibility", end="2026-11-08", perspective=m.US)
    assert as_one["filters"]["us"] == m.US
    assert call(path, "get_overview")["default_perspective"] == "River Cabins"
    assert call(path, "list_brands")["default_perspective"] == "River Cabins"
    # An analysis about Orchard Hall is refused under the default, readable with 'Our brands'.
    assert "Use perspective 'Our brands'" in error(path, "get_metric", metric="headline_rate")
    call(path, "get_metric", metric="headline_rate", perspective=m.US)
    monkeypatch.setattr(tools.config, "PERSPECTIVE", None)
    assert as_one == call(path, "get_metric", metric="visibility", end="2026-11-08")   # unset: as today
    assert call(path, "get_overview")["default_perspective"] is None


@pytest.mark.parametrize("name", ["Nobody", "Rosewood Gardens"])
def test_a_bad_default_perspective_is_a_tool_error(path, call_log, monkeypatch, name):
    monkeypatch.setattr(tools.config, "PERSPECTIVE", name)
    for tool, args in (("get_metric", {"metric": "visibility"}), ("get_overview", {})):
        assert "settings.yaml sets perspective" in error(path, tool, **args)
        assert json.loads(call_log.read_text().splitlines()[-1])["outcome"] == "invalid"


def test_compare_by_engine_and_the_cap(path):
    out = call(path, "get_metric", metric="visibility", by=["engine"], end="2026-11-08", limit=1)
    assert out["truncated"] and out["total"] > 1 and len(out["rows"]) == 1
    assert {"prev_k", "change", "small", "engine", "brand"} <= set(out["rows"][0])


@pytest.fixture(scope="module")
def cut_path(tmp_path_factory):
    """metrics_db plus two third-party pages, b.example (2 answers; names Orchard Hall and Rosewood Gardens) and
    h.example (1 answer; names Rosewood Gardens), and three values of a list field of the analysis."""
    p = tmp_path_factory.mktemp("cut") / "t.db"
    con = metrics_db.build(p)
    ids = {text: con.execute("SELECT id FROM answers WHERE answer_md LIKE ?", (text + "%",)).fetchone()[0]
           for text in ("Visit the Orchard", "The Hidden Garden")}
    for url, text, cited_by in (("b.example/", "The Orchard Hall, then Rosewood Gardens.", ids.values()),
                                 ("h.example/", "Rosewood Gardens in spring.", [ids["Visit the Orchard"]])):
        page = builders.page(con, url, text)
        for r in cited_by:
            builders.source(con, r, page)
    output = con.execute("SELECT output_id FROM current_outputs WHERE answer_id = ?",
                         (ids["Visit the Orchard"],)).fetchone()[0]
    builders.fields(con, output, [("missed_brands", 0, "", i, b) for i, b in enumerate(
        ("Bramble Hollow", "Garden Zeta", "Oak Pavilion"), 1)])
    con.commit()
    con.close()
    return p


@pytest.mark.parametrize("view, total", [("top_domains", 5), ("top_pages", 5)])
def test_the_total_of_sources_is_counted_before_the_cut(cut_path, view, total):
    out = call(cut_path, "get_sources", view=view, end="2026-11-08", limit=2)
    assert (len(out["rows"]), out["total"], out["truncated"]) == (2, total, True)
    out = call(cut_path, "get_sources", view=view, end="2026-11-08", limit=5)
    assert (len(out["rows"]), out["total"], out["truncated"]) == (5, total, False)


def test_the_total_of_values_is_counted_before_the_cut(cut_path):
    args = {"field": "missed_brands", "end": "2026-11-08"}
    rates = call(cut_path, "get_analysis", limit=2, **args)["rates"]
    assert (len(rates["rows"]), rates["total"], rates["truncated"]) == (2, 3, True)
    rates = call(cut_path, "get_analysis", **args)["rates"]
    assert (len(rates["rows"]), rates["total"], rates["truncated"]) == (3, 3, False)


def test_gap_matrix_counts_pages_and_never_cuts_a_pages_brands(cut_path):
    args = {"view": "gap_matrix", "end": "2026-11-08"}
    out = call(cut_path, "get_sources", limit=2, **args)
    assert (out["total"], out["truncated"]) == (3, True)                    # pages, not rows
    assert [(r["url"], r["brand"], r["first_pos"]) for r in out["rows"]] == [
        ("https://b.example/", "Orchard Hall", 1), ("https://b.example/", "Rosewood Gardens", 2),
        ("https://guide.example/x", "Orchard Hall", 1), ("https://guide.example/x", "Rosewood Gardens", None)]
    out = call(cut_path, "get_sources", limit=3, **args)
    assert (len(out["rows"]), out["total"], out["truncated"]) == (6, 3, False)


@pytest.mark.parametrize("tool, args", [
    ("get_metric", {"metric": "visibility", "brands": ["Orchard Hall", m.US]}),
    ("get_metric", {"metric": "share_of_voice", "brands": [m.US], "mode": "trend"}),
    ("get_examples", {"kind": "brand", "brand": m.US}),
])
def test_our_brands_is_refused_under_one_brand(path, monkeypatch, tool, args):
    call(path, tool, **args)                                                  # our brands as one: it answers
    said = error(path, tool, perspective="River Cabins", **args)
    assert "River Cabins" in said and 'perspective: "Our brands"' in said and "one by one" not in said
    monkeypatch.setattr(tools.config, "PERSPECTIVE", "River Cabins")          # the instance opens on that brand
    assert error(path, tool, **args) == said
    assert call(path, tool, perspective=m.US, **args)["filters"]["us"] == m.US


@needs_postgres
def test_the_mcp_role_reads_every_tool(path, monkeypatch):
    with postgres() as url:
        export.to_postgres(path)
        with mcp_reader(url) as (login_url, _), monkeypatch.context() as mp:
            mp.setattr(db.config, "DATABASE_URL", login_url)
            results = run(None, [(t, {**a, "end": "2026-11-08"} if t not in NO_WINDOW else a) for t, a in EVERY_CALL])
            assert [(c, text) for c, (err, text) in zip(EVERY_CALL, results) if err] == []


def test_a_pages_facts_are_named(path):
    con = db.connect(path)
    fetched = con.execute("SELECT id FROM pages WHERE current_text_id IS NOT NULL").fetchone()[0]
    con.close()
    facts = call(path, "get_page", page_id=fetched)["facts"]
    assert set(facts) == {"text_id", "page_type", "words", "question_headings",
                          "tracked_brands", "names_us", "us_first"}


def test_answer_text_is_cut(path):
    out = call(path, "get_answer", answer_id=1, max_chars=100)
    assert out["answer"]["answer_length"] == len("Visit the Orchard Hall, then Rosewood Gardens.")
    assert "Orchard Hall" in out["answer"]["answer_md"]


@pytest.mark.parametrize("tool, args, says", [
    ("get_metric", {"metric": "nope"}, "visibility"),
    ("get_metric", {"metric": "visibility", "engines": ["bing"]}, "chatgpt"),
    ("get_metric", {"metric": "visibility", "brands": ["Nobody"]}, "list_brands"),
    ("get_metric", {"metric": "ai_answer_rate", "brands": ["Orchard Hall"]}, "not per brand"),
    ("get_metric", {"metric": "visibility", "mode": "trend", "by": ["engine"]}, "per week"),
    ("get_metric", {"metric": "visibility", "end": "last week"}, "ISO date"),
    ("get_metric", {"metric": "visibility", "perspective": "Rosewood Gardens"}, "our brands"),
    ("get_page", {"page_id": 999}, "no page"),
    ("get_answer", {"answer_id": 999}, "no answer"),
    ("get_analysis", {"analysis": "nope"}, "orchard_hall"),
    ("get_analysis", {"field": "nope"}, "prominence"),
    ("get_examples", {"kind": "field"}, "needs"),
    ("get_analysis", {"perspective": "River Cabins"}, "reads how content presents Orchard Hall"),
    ("get_metric", {"metric": "headline_rate", "perspective": "River Cabins"}, "Use perspective 'Our brands'"),
    ("get_examples", {"kind": "field", "field": "prominence", "value": "key", "perspective": "River Cabins"},
     "Orchard Hall"),
    ("get_definitions", {"key": "nope"}, "visibility"),
])
def test_bad_parameters_say_what_is_allowed(path, call_log, tool, args, says):
    assert says in error(path, tool, **args)
    assert json.loads(call_log.read_text().splitlines()[-1])["outcome"] == "invalid"


def test_calls_are_logged(path, call_log):
    call(path, "list_brands")
    event = json.loads(call_log.read_text().splitlines()[-1])
    assert event["tool"] == "list_brands" and event["outcome"] == "ok" and event["chars"] > 0
    assert (event["who"], event["via"]) == ("local", "local")


# ---- Parallel calls ------------------------------------------------------------------------------------------------

class _Limited:
    """A fake `connect` to a database that refuses a connection above MAX_OPEN. No call ends before MAX_OPEN are open
    at once, nor before a further one has had time to try."""

    def __init__(self):
        self.lock, self.open, self.peak = threading.Lock(), 0, 0
        self.full, self.refused = threading.Event(), threading.Event()

    def __call__(self):
        with self.lock:
            if self.open == server.MAX_OPEN:
                self.refused.set()
                raise ConnectionError("too many connections")
            self.open += 1
            self.peak = max(self.peak, self.open)
            if self.open == server.MAX_OPEN:
                self.full.set()
        return self

    def hold(self):
        assert self.full.wait(10), f"only {self.peak} calls ran at once"
        self.refused.wait(0.2)

    def close(self):
        with self.lock:
            self.open -= 1


def test_parallel_calls_wait_for_a_free_connection(call_log):
    def tool(con):
        con.hold()
        return {}
    connect, calls = _Limited(), 4 * server.MAX_OPEN
    run_tool = server.wrap(tool, roles.READ, {roles.READ: connect})
    with ThreadPoolExecutor(calls) as pool:
        futures = [pool.submit(run_tool) for _ in range(calls)]
    assert [f.exception() for f in futures] == [None] * calls
    assert (connect.peak, connect.open) == (server.MAX_OPEN, 0)
    assert [json.loads(line)["outcome"] for line in call_log.read_text().splitlines()] == ["ok"] * calls


@pytest.mark.parametrize("fails", ["connect", "tool"])
def test_a_call_that_raises_frees_its_slot(path, fails):
    def refuse():
        raise ConnectionError("refused")

    def broken(con):
        raise RuntimeError("broken")

    def works(con):
        return {}

    def connect():
        return db.connect_readonly(path)

    def wrap(fn, connect):
        return server.wrap(fn, roles.READ, {roles.READ: connect})
    failing = wrap(works, refuse) if fails == "connect" else wrap(broken, connect)
    results = []

    def calls():
        for _ in range(server.MAX_OPEN + 1):
            with pytest.raises(server.ToolError):
                failing()
        results.append(wrap(works, connect)())
    thread = threading.Thread(target=calls, daemon=True)   # a slot never freed would block it for good
    thread.start()
    thread.join(10)
    assert results == ["{}"]


# ---- Descriptions, role, layout ------------------------------------------------------------------------------------

def test_every_tool_and_metric_is_described():
    assert [f.__name__ for f in tools.TOOLS] == list(descriptions.TOOLS)
    assert list(descriptions.NEEDS) == list(descriptions.TOOLS)   # and declares the permission it needs
    assert set(descriptions.NEEDS.values()) == {roles.READ}
    assert all(f"- {k}:" in descriptions.TOOLS["get_metric"] for k in m.METRICS)


def test_role_sql_grants_select_only():
    sql = role_sql("colleague")
    assert "GRANT SELECT ON " + ", ".join(GRANTED) + " TO geo_mcp;" in sql
    assert "CREATE ROLE geo_mcp_colleague LOGIN" in sql and "IN ROLE geo_mcp" in sql
    assert "default_transaction_read_only = on" in sql
    assert not any(w in sql for w in ("INSERT", "UPDATE", "DELETE", "ALL PRIVILEGES"))
    assert "current_database()" in sql and "railway" not in sql   # the database it is run on, whatever its name
    with pytest.raises(ValueError):
        role_sql("x; DROP TABLE replies")


@pytest.mark.parametrize("name", ["x", "service"])
def test_every_login_has_room_for_three_servers(name):
    assert "CONNECTION LIMIT 10 " in role_sql(name)
    assert 3 * server.MAX_OPEN <= 10


class _Writable:
    def execute(self, *_):
        return self

    def fetchone(self):
        return (False, True, False)   # not superuser, but may INSERT into prompts

    def close(self):
        pass


def test_a_writable_production_role_is_refused(monkeypatch):
    monkeypatch.delenv("mcp_database_url", raising=False)   # set in the shell, even empty, it wins over the secret
    monkeypatch.setattr(mcp_server.config, "secret", lambda name: "postgresql://admin@x/railway"
                        if name == "mcp_database_url" else None)
    monkeypatch.setattr(mcp_server.config, "DATABASE_URL", None)
    monkeypatch.setattr(mcp_server.db, "connect_readonly", lambda: _Writable())
    monkeypatch.setattr(mcp_server, "behind_main", lambda: 0)
    with pytest.raises(SystemExit, match="read-only"):
        mcp_server.check()


def test_mcpserver_reads_the_dashboard_only_through_its_queries():
    import ast
    allowed = ("dashboard.queries", "dashboard.definitions", "dashboard.stats")
    bad = []
    for p in (ROOT / "src" / "mcpserver").glob("*.py"):
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("dashboard"):
                names = [node.module] if node.module != "dashboard" else [f"dashboard.{a.name}" for a in node.names]
                bad += [f"{p.name}: {n}" for n in names if not n.startswith(allowed)]
    assert not bad


# ---- Over stdio ----------------------------------------------------------------------------------------------------

def test_a_session_over_stdio(path, tmp_path):
    params = StdioServerParameters(command=sys.executable, args=["src/mcp_server.py"], cwd=str(ROOT),
                                   env={"DATABASE_URL": "", "mcp_database_url": "", "GEO_DB": str(path),
                                        "GEO_DATA_DIR": str(tmp_path)})

    async def go():
        async with Client(params) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            r = await c.call_tool("get_metric", {"metric": "visibility", "end": "2026-11-08"})
            return names, r
    names, r = asyncio.run(go())
    assert names == list(descriptions.TOOLS) and not r.is_error
    assert json.loads(r.content[0].text)["window"]["end"] == "2026-11-08"
    assert (tmp_path / "mcp_calls.jsonl").exists()


# ---- Over HTTP (the hosted service) --------------------------------------------------------------------------------

TOKENS = {"alice": "d" * 40, "colleague": "c" * 40}


def test_tokens_are_named_long_and_unique():
    assert server.parse_tokens(f"alice:{'d' * 40}, colleague:{'c' * 40}") == TOKENS
    assert server.parse_tokens("") == {} and server.parse_tokens(None) == {}
    for bad in ("alice", f"Alice:{'d' * 40}", "alice:short", f"a:{'x' * 40},a:{'y' * 40}",
                f"a:{'x' * 40},b:{'x' * 40}"):
        with pytest.raises(ValueError):
            server.parse_tokens(bad)


def test_a_named_token_is_known():
    assert oauth.named("c" * 40, TOKENS) == oauth.named(f" {'c' * 40} ", TOKENS) == "colleague"
    for token in ("", "c" * 39, "c" * 41, "colleague", "\xe9" * 40):
        assert oauth.named(token, TOKENS) is None


@pytest.fixture(scope="module")
def http_url(path):
    """The hosted app on a free local port, reading the fixture database."""
    import socket
    import uvicorn
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    app = server.http_app(oauth.NamedTokens(TOKENS), ["127.0.0.1"], {roles.READ: lambda: db.connect_readonly(path)})
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(5)


def _get(url, headers=None, method="GET", body=None):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_health_needs_no_token_and_mcp_needs_one(http_url):
    assert _get(f"{http_url}/health") == (200, b"ok")
    ping = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()
    for headers in ({}, {"Authorization": f"Bearer {'x' * 40}"}, {"Authorization": "Bearer"},
                    {"Authorization": f"Basic {'c' * 40}"}):
        status, body = _get(f"{http_url}/mcp", {**headers, "Content-Type": "application/json"}, "POST", ping)
        assert (status, json.loads(body)["error"]) == (401, "invalid_token"), headers


def test_a_session_over_http_names_the_caller(http_url, monkeypatch):
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    lines = []
    monkeypatch.setattr(server, "log", lambda event, caller: lines.append({"who": caller.who, "via": caller.via, **event}))

    async def go():
        http = create_mcp_http_client(headers={"Authorization": f"Bearer {TOKENS['colleague']}"})
        async with http, Client(streamable_http_client(f"{http_url}/mcp", http_client=http)) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            return names, await c.call_tool("get_metric", {"metric": "visibility", "end": "2026-11-08"})
    names, r = asyncio.run(go())
    assert names == list(descriptions.TOOLS) and not r.is_error
    assert json.loads(r.content[0].text)["window"]["end"] == "2026-11-08"
    assert [(e["who"], e["via"], e["tool"], e["outcome"]) for e in lines] == [
        ("colleague", "token", "get_metric", "ok")]


def test_http_refuses_to_start_without_tokens_or_host(monkeypatch):
    values = {}
    monkeypatch.setattr(mcp_server.config, "secret", lambda name: values.get(name))
    monkeypatch.setattr(mcp_server.config, "DATABASE_URL", "postgresql://geo_mcp_service@localhost/test")
    with pytest.raises(SystemExit, match="mcp_tokens"):
        mcp_server.http_settings()
    values.update(accounts_database_url="postgresql://geo_accounts_service@localhost/test", mcp_public_host="x.example")
    assert mcp_server.http_settings() == ({}, "x.example", None)   # with accounts, tokens are optional
    values.clear()
    monkeypatch.setattr(mcp_server.config, "DATABASE_URL", None)   # SQLite has accounts, in the same file
    with pytest.raises(SystemExit, match="mcp_public_host"):
        mcp_server.http_settings()
    values["mcp_tokens"] = f"alice:{'d' * 40}"
    with pytest.raises(SystemExit, match="mcp_public_host"):
        mcp_server.http_settings()
    values["mcp_public_host"] = "https://geo-mcp.up.railway.app/"
    assert mcp_server.http_settings() == ({"alice": "d" * 40}, "geo-mcp.up.railway.app", None)
    values["mcp_tokens"] = "alice:short"
    with pytest.raises(SystemExit, match="at least"):
        mcp_server.http_settings()


@pytest.mark.parametrize("given, host", [
    ("geo-mcp.up.railway.app", "geo-mcp.up.railway.app"), (" https://Geo-MCP.Example/ ", "geo-mcp.example"),
    ("HTTPS://geo.example", "geo.example"), ("geo.example:8443", "geo.example:8443"),
    ("127.0.0.1", "127.0.0.1"), ("127.0.0.1:8000", "127.0.0.1:8000"), ("[::1]:8000", "[::1]:8000")])
def test_the_public_host_as_browsers_write_it(given, host):
    assert mcp_server.public_host(given) == host


@pytest.mark.parametrize("given, says", [
    ("http://geo.example", "domain alone"), ("geo.example/mcp", "domain alone"), ("me@geo.example", "domain alone"),
    ("geo.example:", "domain alone"), ("geo.example:0", "domain alone"), ("geo.example:65536", "domain alone"),
    ("geo.example:x", "domain alone"), ("geo.example, b.example", "domain alone"), ("geo.example:443", "port 443"),
    ("https://geo.example:443/", "port 443"), ("localhost:80", "port 80"), ("https://", "needs mcp_public_host")])
def test_a_public_host_that_no_browser_would_send_is_refused(given, says):
    with pytest.raises(SystemExit, match=says):
        mcp_server.public_host(given)


def test_http_refuses_any_role_that_can_write(monkeypatch):
    monkeypatch.setattr(mcp_server, "use_mcp_database", lambda: False)   # the app's own DATABASE_URL
    monkeypatch.setattr(mcp_server.db, "is_postgres", lambda: True)
    monkeypatch.setattr(mcp_server.db, "connect_readonly", lambda: _Writable())
    with pytest.raises(SystemExit, match="read-only"):
        mcp_server.check(http=True)


def test_every_granted_view_is_granted_again_after_the_schema_recreates_it():
    sql = (ROOT / "src" / "storage" / "schema_pg.sql").read_text()
    for view in re.findall(r"CREATE VIEW (\w+)", sql):
        if view in GRANTED:
            assert re.search(rf"CREATE VIEW {view}\b.*?GRANT SELECT ON {view} TO geo_mcp", sql, re.S), view
