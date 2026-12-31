"""The read-only MCP server: the read-only connection, JSON conversion, every tool through the server (the tables read are
all granted, the log), the descriptions, the role SQL, the start-up refusals, and a session over stdio and over HTTP. What
the tools answer: test_mcp_findings.py, test_mcp_content.py, test_mcp_setup.py; what no tool reads: test_mcp_coverage.py.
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
import test_mcp_content
import worlds
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters

import mcp_server
from accounts import roles
from conftest import mcp_reader, needs_postgres, postgres
from figures import basis
from llm import evaluate
from figures import jsonify
from mcpserver import GRANTED, descriptions, missing_grants, oauth, role_sql, server, tools
from operations import sections
from storage import config_tables, db, export, readers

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


def run(path, calls, reads=None, connections=None):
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
        async with Client(server.build({**server.CONNECTIONS, roles.READ: connect, **(connections or {})})) as c:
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

@pytest.fixture(scope="module")
def full(tmp_path_factory):
    """The world of test_mcp_content.py (analyses, cards, a page never read) with a test case, a brand's note, a failed
    analysis and a request about the past: something in every table that a tool reads."""
    p = tmp_path_factory.mktemp("full") / "t.db"
    con = metrics_db.build(p)
    test_mcp_content.fill(con)
    config_tables.put_case(con, "ann", "visits", evaluate.case("p1", {"problem": "P1", "expect": {"verdict": "good"}},
                                                               {"item_type": "answer"}, "Roses."))
    config_tables.put_brand(con, "ann", "Elm Court", "competitor", [r"\belm court\b"], note="Beside the park.")
    builders.request(con, requested_at="2026-11-10T00:00:00+00:00")
    con.execute("UPDATE jobs SET last_error = 'reply rejected', rejected = '{}' WHERE id = (SELECT MIN(id) FROM jobs)")
    con.commit()
    con.close()
    return p


ALL_OF = {"include": ["sources", "google_results", "cards", "analyses"]}
END = {"end": "2026-11-08"}
EVERY_CALL = [
    ("get_overview", {}), ("get_data_model", {}), ("get_data_model", {"item": "visits.flaws"}),
    ("get_figures", {"measures": ["visibility", "share_of_voice", "domain_citation_rate", "ai_answer_rate"], **END}),
    ("get_figures", {"measures": ["visits.verdict"], "by": ["engine", "visits.worth"], **END}),
    ("get_figures", {"measures": ["visits.verdict"], "about": "pages", "by": ["site"], **END}),
    ("get_figures", {"measures": ["visits.flaws.quote"], **END}),
    *[("get_sources", {"view": v, **END}) for v in ("sites", "pages", "mix", "gaps")],
    ("get_sources", {"view": "pages", "columns": ["visits.flaws"], **END}), ("get_actions", END),
    ("get_guide", {}), ("get_guide", {"topic": "own_pages"}),
    ("find_answers", {"words": "Rosewood Gardens", "columns": ["visits.verdict"], **END}),
    ("find_answers", {"fields": ["visits.verdict=good"], "brand": ["Orchard Hall"], "site": ["guide.example"], **END}),
    ("get_answer", {"answer": 1, **ALL_OF}), ("find_pages", {"words": "gardens", "columns": ["visits.flaws"], **END}),
    ("find_pages", {"status": "not_read", **END}),
    ("get_page", {"page": 3, "include": ["cited_by", "links", "versions", "analyses"]}),
    ("get_page", {"url": "https://wall.example/roses"}), ("get_raw", {"kind": "reply", "id": 1}),
    ("get_raw", {"kind": "page_html", "id": 5, "find": "Wall"}),
    ("get_dashboard", {}), *[("get_dashboard", {"dashboard": d, "figures": True, **END}) for d in ("overview", "sources", "actions")],
    ("get_dashboard", {"dashboard": "overview", "module": 5, **END}),
    ("get_config", {}), *[("get_config", {"section": s, "show": show}) for s in sections.VALUES for show in ("values", "to_review")],
    ("get_analysis_setup", {"analysis": "visits"}), ("get_analysis_setup", {"analysis": "visits", "compare_to": "old"}),
    ("get_analysis_setup", {"analysis": "visits", "include": ["test_cases", "schema"]}),
    ("compare_analyses", {"first": "visits", "second": "orchard_hall", **END}),
    ("compare_analyses", {"first": "visits@old", "second": "visits", "field": "verdict", "about": "pages", **END}),
    *[("get_health", {"view": v}) for v in ("status", "collection", "failures", "analyses", "quality", "costs")],
    ("get_history", {}), ("get_history", {"change": 1}),
]
SQLITE_ONLY = {"answers_fts"}   # full-text search; on Postgres answers.answer_tsv


def test_every_tool_answers_and_reads_only_granted_tables(full):
    assert {t for t, _ in EVERY_CALL} == {t for t, needs in descriptions.NEEDS.items() if needs == roles.READ}
    reads = set()
    results = run(full, EVERY_CALL, reads)
    assert [(c, text) for c, (err, text) in zip(EVERY_CALL, results) if err] == []
    tables = {t for t in reads if not t.startswith("sqlite_") and not t.startswith(tuple(SQLITE_ONLY))}
    assert tables <= set(GRANTED), f"read but not granted: {sorted(tables - set(GRANTED))}"
    assert "logs" not in tables   # granted for the web app's editors only


@needs_postgres
def test_the_mcp_role_reads_every_tool(full, monkeypatch):
    with postgres() as url:
        export.to_postgres(full)
        with mcp_reader(url) as (login_url, group), monkeypatch.context() as mp:
            mp.setattr(db.config, "DATABASE_URL", login_url)
            results = run(None, EVERY_CALL)
            assert [(c, text) for c, (err, text) in zip(EVERY_CALL, results) if err] == []
            con = db.connect_readonly()
            assert missing_grants(con) == []
            con.close()
            admin = db.connect_postgres(url)
            admin.execute(f"REVOKE SELECT ON jobs, ads FROM {group}")
            admin.commit()
            admin.close()
            con = db.connect_readonly()
            assert missing_grants(con) == ["ads", "jobs"]
            con.close()
            mp.setattr(mcp_server, "use_mcp_database", lambda: True)
            with pytest.raises(SystemExit, match="can't read ads, jobs: apply this release's schema"):
                mcp_server.check(http=True)   # names them instead of failing at the first call


def test_a_default_perspective_is_used_when_none_is_passed(path, monkeypatch):
    ask = {"measures": ["visibility"], **END}
    worlds.opens_on(monkeypatch, "River Cabins")
    out = call(path, "get_figures", **ask)
    assert out["us"] == "River Cabins" and out == call(path, "get_figures", perspective="River Cabins", **ask)
    as_one = call(path, "get_figures", perspective=basis.US, **ask)
    assert as_one["us"] == basis.US and call(path, "get_overview")["us"] == "River Cabins"
    assert call(path, "get_config", section="brands")["default_perspective"] == "River Cabins"
    # An analysis about Orchard Hall is refused under the default, readable with 'Our brands'.
    field = {"measures": ["orchard_hall.prominence"], **END}
    assert "Our brands" in error(path, "get_figures", **field)
    call(path, "get_figures", perspective=basis.US, **field)
    worlds.opens_on(monkeypatch, None)
    assert as_one == call(path, "get_figures", **ask)   # unset: as today


@pytest.mark.parametrize("name", ["Nobody", "Rosewood Gardens"])
def test_a_bad_default_perspective_is_a_tool_error(path, call_log, monkeypatch, name):
    worlds.opens_on(monkeypatch, name)
    for tool, args in (("get_figures", {"measures": ["visibility"]}), ("get_overview", {})):
        assert "it must be one of our brands" in error(path, tool, **args)
        assert json.loads(call_log.read_text().splitlines()[-1])["outcome"] == "invalid"


@pytest.mark.parametrize("tool, args, says", [
    ("get_figures", {"measures": ["nope"]}, "visibility"), ("get_figures", {"measures": ["orchard_hall.nope"]}, "prominence"),
    ("get_page", {"page": 999}, "find_pages"), ("get_history", {"since": "last week"}, "YYYY-MM-DD"),
])
def test_a_question_that_cant_be_answered_is_an_error_that_says_what_to_ask(path, call_log, tool, args, says):
    said = error(path, tool, **args)
    assert says in said and "internal error" not in said
    assert json.loads(call_log.read_text().splitlines()[-1])["outcome"] == "invalid"


@pytest.mark.parametrize("tool, args, web", [
    ("get_overview", {}, False), ("find_answers", END, True), ("get_raw", {"kind": "page_html", "id": 5}, True),
    ("get_figures", {"measures": ["visits.verdict"], **END}, False),
    ("get_figures", {"measures": ["visits.flaws.quote"], **END}, True),
    ("get_config", {"section": "sites"}, False), ("get_config", {"section": "sites", "show": "to_review"}, True),
])
def test_the_log_says_which_replies_carried_web_text(full, call_log, tool, args, web):
    assert "web_text" not in call(full, tool, **args)   # the reply itself doesn't
    assert json.loads(call_log.read_text().splitlines()[-1])["web_text"] is web


def test_calls_are_logged(path, call_log):
    call(path, "get_config", section="brands", limit=2)
    event = json.loads(call_log.read_text().splitlines()[-1])
    assert (event["tool"], event["outcome"], event["rows"]) == ("get_config", "ok", 2) and event["chars"] > 0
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
            if self.open == readers.MAX_OPEN:
                self.refused.set()
                raise ConnectionError("too many connections")
            self.open += 1
            self.peak = max(self.peak, self.open)
            if self.open == readers.MAX_OPEN:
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
    connect, calls = _Limited(), 4 * readers.MAX_OPEN
    run_tool = server.wrap(tool, roles.READ, connections={roles.READ: connect})
    with ThreadPoolExecutor(calls) as pool:
        futures = [pool.submit(run_tool) for _ in range(calls)]
    assert [f.exception() for f in futures] == [None] * calls
    assert (connect.peak, connect.open) == (readers.MAX_OPEN, 0)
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
        return server.wrap(fn, roles.READ, connections={roles.READ: connect})
    failing = wrap(works, refuse) if fails == "connect" else wrap(broken, connect)
    results = []

    def calls():
        for _ in range(readers.MAX_OPEN + 1):
            with pytest.raises(server.ToolError):
                failing()
        results.append(wrap(works, connect)())
    thread = threading.Thread(target=calls, daemon=True)   # a slot never freed would block it for good
    thread.start()
    thread.join(10)
    assert results == ["{}"]


# ---- Descriptions, role, layout ------------------------------------------------------------------------------------

def test_every_tool_is_described_and_declares_itself():
    names = [f.__name__ for f in tools.TOOLS]
    assert names == list(descriptions.TOOLS) == list(descriptions.NEEDS) == list(descriptions.WEB_TEXT)
    assert {t for t, needs in descriptions.NEEDS.items() if needs != roles.READ} == {"edit_dashboard", "apply_change", "undo_change"}
    assert set(descriptions.NEEDS.values()) == set(server.CONNECTIONS)
    assert set(descriptions.WEB_TEXT.values()) <= {descriptions.NEVER, descriptions.SOMETIMES, descriptions.ALWAYS}


def test_the_texts_name_only_tools_that_exist():
    """In the instructions, the descriptions, the inputs' descriptions and the refusals."""
    source = "".join(p.read_text() for p in (ROOT / "src").rglob("*.py") if p.parent.name in ("mcpserver", "figures", "operations"))
    named = set(re.findall(r"\b(?:get|find|list|search|compare)_(?:overview|data_model|figures|sources|actions|answers?|pages?|raw|config|"
                           r"analysis\w*|analyses|health|history|guide|metric|examples|definitions|brands|prompts)\b", source))
    assert named - set(descriptions.TOOLS) <= {"find_answers", "list_values"}, named - set(descriptions.TOOLS)


def test_the_role_never_reads_people_or_batches():
    assert not {*db.PRIVATE, "llm_batches"} & set(GRANTED)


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
    assert 3 * readers.MAX_OPEN <= 10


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


# ---- Over stdio ----------------------------------------------------------------------------------------------------

def test_a_session_over_stdio(path, tmp_path):
    params = StdioServerParameters(command=sys.executable, args=["src/mcp_server.py"], cwd=str(ROOT),
                                   env={"DATABASE_URL": "", "mcp_database_url": "", "GEO_DB": str(path),
                                        "GEO_DATA_DIR": str(tmp_path)})

    async def go():
        async with Client(params) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            r = await c.call_tool("get_figures", {"measures": ["visibility"], "end": "2026-11-08"})
            return names, r
    names, r = asyncio.run(go())
    assert names == list(descriptions.TOOLS) and not r.is_error
    assert json.loads(r.content[0].text)["window"] == "2026-10-12 to 2026-11-08"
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
    app = server.http_app(oauth.NamedTokens(TOKENS), ["127.0.0.1"],
                          {**server.CONNECTIONS, roles.READ: lambda: db.connect_readonly(path)})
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
            return names, await c.call_tool("get_figures", {"measures": ["visibility"], "end": "2026-11-08"})
    names, r = asyncio.run(go())
    assert names == list(descriptions.TOOLS) and not r.is_error
    assert json.loads(r.content[0].text)["window"] == "2026-10-12 to 2026-11-08"
    assert [(e["who"], e["via"], e["tool"], e["outcome"]) for e in lines] == [
        ("colleague", "token", "get_figures", "ok")]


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
    again = sql[sql.index("-- Dropping a view drops its grants"):]
    assert "'geo_mcp', 'geo_editor'" in again and "CREATE VIEW" not in again
    granted = set(re.findall(r"\w+", again[again.index("GRANT SELECT ON"):]))
    assert set(re.findall(r"CREATE VIEW (\w+)", sql)) & set(GRANTED) <= granted
