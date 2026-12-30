"""The tools that change something, through the server: who may, what a failure leaves, and the database role they run on
(mcpserver/editor.py). The steps and the previews: test_changes.py."""
import json

import metrics_db
import pytest
import test_mcp_content
from conftest import DATABASES, accounts_database, editor_writer, needs_postgres
from tool_calls import call

import changes
import config
import mcp_server
from accounts import roles
from dashboards import boards
from mcpserver import GRANTED, changing, editor, server
from operations import setup
from storage import config_tables as ct, dashboards, db, service_role
from test_changes import NOTE, SEEN, module


@pytest.fixture(params=DATABASES)
def empty(request, tmp_path):
    with accounts_database(request.param, tmp_path) as c:
        yield c


def test_the_steps_know_no_kind_of_change(empty):
    """Another kind, made here: the steps need nothing of dashboards."""
    kind = changes.Kind("settings", lambda c, key: ct.setting(c, key), lambda c, key, state: c.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(state))), lambda *_: {"cost": "none"}, lambda *_: "/x")
    said = changes.prepare(empty, kind, "colour", {"of": "roses"}, "edna")
    assert said["cost"] == "none" and changes.apply(empty, {"settings": kind}, said["prepared"], "edna")["page"] == "/x"
    assert ct.setting(empty, "colour") == {"of": "roses"}


def test_a_dashboard_can_be_built_before_the_first_collection(empty):
    said = call(empty, "edit_dashboard", dashboard="mine", title="Mine", modules=[SEEN])
    assert "only the form was checked" in said["be_careful"][0]
    for key in dashboards.starters():
        call(empty, "edit_dashboard", dashboard=f"{key}-2", copy_from=f"starter:{key}")
    with pytest.raises(changes.Refused, match="module 1: shows is one of"):
        call(empty, "edit_dashboard", dashboard="mine", title="Mine", modules=[module("pie")])


# ---- The server and the role -------------------------------------------------------------------------------------------

def run(tool, role=roles.EDITOR, **given):
    fn = next(f for f in server.tools.TOOLS if f.__name__ == tool)
    calling = lambda: server.Caller("edna", role, "Claude")   # noqa: E731
    return json.loads(server.wrap(fn, server.descriptions.NEEDS[tool], calling=calling, site="https://geo.example")(**given))


@pytest.fixture
def served(request, empty, monkeypatch):
    """The database as the hosted service's editing tools reach it: on Postgres with the login of their role."""
    monkeypatch.setattr(server, "CALL_LOG", None)
    if not db.is_postgres():
        yield empty
        return
    with editor_writer(config.DATABASE_URL) as url:
        monkeypatch.setenv("editor_database_url", url)
        yield empty


def test_an_editor_changes_a_dashboard_through_the_server_and_a_reader_doesnt(served):
    asked = {"dashboard": "mine", "title": "Mine", "modules": [SEEN]}
    with pytest.raises(server.ToolError, match="Your role, reader"):
        run("edit_dashboard", roles.READER, **asked)
    prepared = run("edit_dashboard", **asked)["prepared"]
    done = run("apply_change", prepared=prepared)
    assert done["page"] == "https://geo.example/dashboards/mine" and boards.one(served, "mine")["title"] == "Mine"
    with pytest.raises(server.ToolError, match="applied already"):
        run("apply_change", prepared=prepared)
    assert run("undo_change", change=done["change"])["would"] == "delete"


def test_a_change_that_fails_on_its_way_leaves_nothing(served, monkeypatch):
    prepared = run("edit_dashboard", dashboard="mine", title="Mine", modules=[SEEN])["prepared"]

    def broken(*_):
        raise RuntimeError("the log is full")
    with monkeypatch.context() as m:
        m.setattr(changes.config_tables, "log", broken)
        with pytest.raises(server.ToolError, match="internal error"):
            run("apply_change", prepared=prepared)
    assert dashboards.one(served, "mine") is None
    run("apply_change", prepared=prepared)


def test_a_tool_never_shows_what_the_server_fills_in():
    import asyncio
    tools = {t.name: t for t in asyncio.run(server.build().list_tools())}
    for name in ("edit_dashboard", "apply_change", "undo_change"):
        assert not {"con", "who"} & set(tools[name].input_schema["properties"])
        assert tools[name].annotations.read_only_hint is False
        assert tools[name].annotations.destructive_hint is (name == "apply_change")
    described = tools["edit_dashboard"].input_schema["properties"]["modules"]["description"]
    assert all(f"- {k}: " in described for k in boards.modules.KINDS) and "measures*" in described


@needs_postgres
def test_the_editors_role_writes_its_tables_and_nothing_else(tmp_path, monkeypatch, capsys):
    import psycopg
    with accounts_database("postgres", tmp_path) as con:
        mcp_server.check_editor()
        assert "the tools only read" in capsys.readouterr().err
        with pytest.raises(changes.Refused, match="an admin sets editor_database_url"):
            editor.connect()
        monkeypatch.setenv("editor_database_url", config.DATABASE_URL)
        with pytest.raises(SystemExit, match="can write more than it needs"):
            mcp_server.check_editor()
        with editor_writer(config.DATABASE_URL) as url:
            monkeypatch.setenv("editor_database_url", url)
            mcp_server.check_editor()
            role = editor.connect()
            tables = {r[0] for r in con.execute("SELECT relname FROM pg_class WHERE relkind IN ('r', 'v', 'p') "
                                                "AND relnamespace = 'public'::regnamespace")}
            con.commit()
            rights = {t: {p for p in (*service_role.WRITE, "TRUNCATE") if role.execute(
                "SELECT has_table_privilege(current_user, ?, ?)", (t, p)).fetchone()[0]} for t in tables}
            assert {t: r for t, r in rights.items() if r} == {
                **{t: {"SELECT"} for t in GRANTED}, **{t: set(service_role.WRITE) for t in editor.WRITES}}
            for sql in ("UPDATE config_changes SET editor = 'x'", "DELETE FROM config_changes", "INSERT INTO prompts (text) VALUES ('x')",
                        "SELECT * FROM accounts", "CREATE TABLE x (y integer)"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    role.execute(sql)
                role.rollback()
            role.close()
            group = url.split("//")[1].split("_service:")[0]
            con.execute(f"REVOKE DELETE ON prepared_changes FROM {group}")
            con.commit()
            with pytest.raises(SystemExit, match="lacks DELETE on prepared_changes: run the SQL"):
                mcp_server.check_editor()


@needs_postgres
def test_the_editors_role_can_ask_every_question_a_module_asks(tmp_path, monkeypatch):
    """Read with its own rights, on data."""
    monkeypatch.setattr(server, "CALL_LOG", None)
    with accounts_database("postgres", tmp_path) as con:
        con.close()
        con = metrics_db.build(None)
        test_mcp_content.fill(con)
        con.commit()
        con.close()
        with editor_writer(config.DATABASE_URL) as url:
            monkeypatch.setenv("editor_database_url", url)
            for key in dashboards.starters():
                assert run("edit_dashboard", dashboard=f"{key}-2", copy_from=f"starter:{key}")["module_1"]
            said = run("edit_dashboard", dashboard="mine", title="Mine", modules=[
                module("answers", columns=["visits.flaws"]), module("distribution", measures=["visits.verdict"]), NOTE])
            assert said["module_1"]["rows"] and said["module_2"]["rows"]


def test_every_kind_of_change_is_a_section_of_the_history_and_a_table_of_the_role():
    assert set(changing.KINDS) == set(editor.WRITES) - {"prepared_changes"}
    assert {setup.section_of(t, "x") for t in changing.KINDS} == {"dashboards"}
