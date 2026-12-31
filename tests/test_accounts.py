"""Accounts (docs/accounts.md): who is added, changed, reset and removed, what the change log says of it, the last one
who manages people, passwords, sessions, the accounts' database role, what an export leaves out, and src/people.py.
Run with: .venv/bin/pytest"""
import base64
import io
import json
import re
import sqlite3
import sys
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

import config
import mcp_server
import people as command
from accounts import database, passwords, people, roles, sessions
from conftest import DATABASES, accounts_database, mcp_reader, needs_postgres, signed_in
from mcpserver import GRANTED
from storage import db, export, service_role

HASH = "scrypt$32768$8$3$c2FsdA==$a2V5"


@pytest.fixture(params=DATABASES)
def con(request, tmp_path):
    """Any-right connection; the code under test opens its own with database.connect()."""
    with accounts_database(request.param, tmp_path) as c:
        yield c


@pytest.fixture
def acting(con):
    """The accounts' own connection, with an admin to act as."""
    people.add(con, people.CLI, "ada", roles.ADMIN, HASH)
    con.commit()
    c = database.connect()
    yield c
    c.close()


def changes(con):
    return [(r["editor"], r["key"], r["old"] and json.loads(r["old"]), r["new"] and json.loads(r["new"]))
            for r in con.execute("SELECT * FROM config_changes WHERE table_name = 'accounts' ORDER BY id")]


# ---- People --------------------------------------------------------------------------------------------------------

def test_a_person_is_added_changed_reset_and_removed_and_each_is_logged(con, acting):
    people.add(acting, "ada", " Bea.L ", "reader", HASH, " Bea@OrchardHall.example ")
    acting.commit()
    bea = people.find(acting, "bea.l")
    assert (bea["role"], bea["google_email"], people.ways(bea)) == ("reader", "bea@orchardhall.example",
                                                                    ["password", "google"])
    assert bea["password_temporary_until"] > "2026" and bea["last_signin_at"] is None
    con.execute("UPDATE accounts SET google_sub = '42' WHERE username = 'bea.l'")
    con.commit()
    people.change(acting, "ada", "bea.l", "editor", "bea@orchardhall.example")
    assert people.find(acting, "bea.l")["google_bound"]          # the same email: the Google account stays
    people.change(acting, "ada", "bea.l", "editor", "b@orchardhall.example")
    assert not people.find(acting, "bea.l")["google_bound"]
    people.change(acting, "ada", "bea.l", "editor", "b@orchardhall.example")   # nothing new: nothing logged
    people.reset(acting, "ada", "bea.l", "scrypt$other")
    people.remove(acting, "ada", "bea.l")
    acting.commit()
    assert people.find(acting, "bea.l") is None
    both = ["password", "google"]
    assert changes(con) == [
        ("cli", "ada", None, {"role": "admin", "sign_in": ["password"]}),
        ("ada", "bea.l", None, {"role": "reader", "sign_in": both}),
        ("ada", "bea.l", {"role": "reader", "sign_in": both}, {"role": "editor", "sign_in": both}),
        ("ada", "bea.l", {"role": "editor", "sign_in": both},
         {"role": "editor", "sign_in": both, "google_email": "changed"}),
        ("ada", "bea.l", {"role": "editor", "sign_in": both},
         {"role": "editor", "sign_in": both, "password": "reset"}),
        ("ada", "bea.l", {"role": "editor", "sign_in": both}, None)]
    log = str([tuple(r) for r in con.execute("SELECT * FROM config_changes")])
    assert "orchardhall.example" not in log and "scrypt" not in log


@pytest.mark.parametrize("given, says", [
    ({"username": "x"}, "2 to 32"), ({"username": "1st"}, "2 to 32"), ({"username": "a b"}, "2 to 32"),
    ({"username": "a\x00b"}, "2 to 32"), ({"username": "bea\n1"}, "2 to 32"),
    ({"username": "local"}, "something else"), ({"username": "cli"}, "something else"),
    ({"username": "kiosk"}, "something else"), ({"username": "ADA"}, "already a person"),
    ({"role": "owner"}, "Choose a role"), ({"role": None}, "Choose a role"),
    ({"password_hash": None}, "no way to sign in"),
    ({"google_email": "not an email"}, "not an email"), ({"google_email": "a@b.example\x00"}, "not an email"),
    ({"google_email": "ADA@orchardhall.example"}, "Another person"),
])
def test_what_an_account_may_not_be(con, acting, given, says):
    people.change(acting, "ada", "ada", roles.ADMIN, "ada@orchardhall.example")
    acting.commit()
    with pytest.raises(people.Refused, match=says):
        people.add(acting, "ada", **{"username": "bea", "role": "reader", "password_hash": HASH, "reserved": ["kiosk"],
                                     **given})
    acting.rollback()
    assert [p["username"] for p in people.everyone(con)] == ["ada"]


def test_a_change_never_takes_the_last_way_to_sign_in(acting):
    people.add(acting, "ada", "bea", "reader", google_email="bea@orchardhall.example")
    with pytest.raises(people.Refused, match="no way to sign in"):
        people.change(acting, "ada", "bea", "reader", "")
    with pytest.raises(people.Refused, match="Another person"):
        people.change(acting, "ada", "ada", roles.ADMIN, "bea@orchardhall.example")
    people.change(acting, "ada", "ada", roles.ADMIN, None)


def test_the_database_too_keeps_names_and_emails_unique(con, acting):
    from psycopg.errors import UniqueViolation
    error = UniqueViolation if db.is_postgres() else sqlite3.IntegrityError
    for column in ("username", "google_email", "google_sub"):
        with pytest.raises(error):
            for i in range(2):
                values = {"username": f"p{i}", "google_email": f"p{i}@x.example", "google_sub": str(i), column: "same"}
                con.execute("INSERT INTO accounts (username, google_email, google_sub, role, created_at) "
                            "VALUES (?,?,?,'reader','2026')", tuple(values.values()))
        con.rollback()


def test_the_last_one_who_manages_people_stays(con, acting):
    people.add(acting, "ada", "bea", "editor", HASH)
    acting.commit()
    signed_in(con, "odd", "a role of tomorrow")
    for attempt in (lambda: people.remove(acting, "ada", "ada"),
                    lambda: people.change(acting, "ada", "ada", "reader", "")):
        with pytest.raises(people.Refused, match="last one"):
            attempt()
        acting.rollback()
    people.change(acting, "ada", "bea", roles.ADMIN, "")
    people.change(acting, "ada", "ada", "reader", "")
    with pytest.raises(people.Refused, match="any more"):   # no longer an admin, so not even this
        people.remove(acting, "ada", "odd")


def test_two_admins_who_remove_each_other_at_once(con, acting):
    people.add(acting, "ada", "bea", roles.ADMIN, HASH)
    acting.commit()
    ready = threading.Barrier(2)

    def removes(by, whom):
        c = database.connect()
        try:
            ready.wait(10)
            people.remove(c, by, whom)
            c.commit()
            return "removed"
        except people.Refused as e:
            return str(e)
        finally:
            c.close()
    with ThreadPoolExecutor(2) as pool:
        done = list(pool.map(removes, ("ada", "bea"), ("bea", "ada")))
    assert done.count("removed") == 1 and "any more" in "".join(done)
    assert len(people.everyone(con)) == 1


# ---- Roles, passwords, sessions ------------------------------------------------------------------------------------

def test_what_each_role_allows():
    allowed = {role: {p for p in roles.PERMISSIONS if roles.allows(role, p)} for role in (*roles.ROLES, "owner", None)}
    assert allowed == {"reader": {"read"}, "editor": {"read", "configure"}, "admin": {"read", "configure", "people"},
                       "owner": set(), None: set()}
    assert not roles.allows(roles.ADMIN, "anything else")


def test_a_password_is_hashed_with_its_parameters():
    password = passwords.temporary()
    stored = passwords.hashed(password)
    assert stored.startswith("scrypt$32768$8$3$") and password not in stored
    assert passwords.matches(password, stored) and not passwords.matches(password + "x", stored)
    assert stored != passwords.hashed(password) and password != passwords.temporary()
    weaker = "$".join(["scrypt", "1024", "8", "1", "c2FsdA==",
                       base64.b64encode(passwords._key("orchard", b"salt", 1024, 8, 1)).decode()])
    assert passwords.matches("orchard", weaker)   # made with other parameters


def test_a_session_ends_with_its_time_and_its_account(con, acting):
    value = signed_in(con, "bea", "reader")
    found = sessions.find(acting, value)
    assert (found.username, found.role) == ("bea", "reader") and found.csrf
    assert value not in str([tuple(r) for r in con.execute("SELECT * FROM sessions")])
    assert sessions.find(acting, value + "x") is None and sessions.find(acting, found.id_hash) is None
    acting.commit()
    con.execute("UPDATE sessions SET expires_at = '2026-01-01T00:00:00+00:00'")
    con.commit()
    assert sessions.find(acting, value) is None
    people.remove(acting, "ada", "bea")
    acting.commit()
    assert con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0


# ---- The database role ---------------------------------------------------------------------------------------------

@needs_postgres
def test_the_accounts_role_writes_its_tables_and_nothing_else(tmp_path):
    import psycopg
    with accounts_database("postgres", tmp_path) as con, mcp_reader(config.DATABASE_URL) as (reader_url, _):
        role = db.connect_writer(database.url())
        reader = db.connect_writer(reader_url)
        try:
            database.check(role)
            assert not mcp_server.writable(role) and mcp_server.writable(con)
            for sql in ("INSERT INTO accounts (username, role, created_at) VALUES ('bea', 'reader', '2026')",
                        "UPDATE accounts SET role = 'editor'", "DELETE FROM accounts",
                        "INSERT INTO config_changes (at, editor, table_name, key) VALUES ('2026', 'a', 'b', 'c')",
                        "SELECT version FROM schema_version"):
                role.execute(sql)
            role.commit()
            tables = {r[0] for r in con.execute("SELECT relname FROM pg_class WHERE relkind IN ('r', 'v', 'p') "
                                                "AND relnamespace = 'public'::regnamespace")}
            con.commit()
            assert tables > {*db.TABLES, *db.PRIVATE}
            rights = {t: {p for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
                          if role.execute("SELECT has_table_privilege(current_user, ?, ?)", (t, p)).fetchone()[0]}
                      for t in tables}
            everything = {"SELECT", "INSERT", "UPDATE", "DELETE"}
            assert {t: r for t, r in rights.items() if r} == {
                **{t: everything for t in db.PRIVATE}, "schema_version": {"SELECT"}}
            columns = role.execute("SELECT attrelid::regclass::text, attname, p FROM pg_attribute, "
                                   "unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) p "
                                   "WHERE attrelid IN (SELECT oid FROM pg_class "
                                   "WHERE relnamespace = 'public'::regnamespace) "
                                   "AND attacl IS NOT NULL AND has_column_privilege(attrelid, attnum, p)").fetchall()
            assert {tuple(r) for r in columns} == {("config_changes", c, "INSERT") for c in service_role.LOG_COLUMNS}
            for sql in ("INSERT INTO config_changes (id, at, editor, table_name, key) VALUES (9, '1', 'a', 'b', 'c')",
                        "CREATE TABLE x (y integer)", "SELECT * FROM config_changes", "SELECT * FROM prompts"):
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    role.execute(sql)
                role.rollback()
            for table in db.PRIVATE:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    reader.execute(f"SELECT * FROM {table}")
                reader.rollback()
        finally:
            role.close()
            reader.close()
    assert not set(db.PRIVATE) & set(GRANTED)


@needs_postgres
def test_the_role_sql_can_be_run_again(tmp_path, monkeypatch):
    with accounts_database("postgres", tmp_path) as con:
        login = database.url().split("//")[1].split(":")[0]
        monkeypatch.setattr(database, "GROUP", login.removesuffix("_service"))
        monkeypatch.setattr(database, "LOGIN", login)
        con.raw.execute(database.role_sql())
        con.commit()
        c = database.connect()   # the login kept its password
        database.check(c)
        c.close()


def test_the_start_says_what_the_accounts_lack(con, monkeypatch, capsys):
    mcp_server.check_accounts()
    con.execute("UPDATE schema_version SET version = ?", (db.SCHEMA_VERSION + 5,))   # a later release's: fine
    con.commit()
    mcp_server.check_accounts()
    con.execute("UPDATE schema_version SET version = ?", (db.ACCOUNTS_VERSION - 1,))
    con.commit()
    with pytest.raises(SystemExit, match="start the settings app"):
        mcp_server.check_accounts()
    if not db.is_postgres():
        with monkeypatch.context() as m:   # undone before `con` ends, which puts back what was there before it
            m.setattr(config, "DB_PATH", config.DB_PATH.parent / "none.db")
            with pytest.raises(SystemExit, match="no database"):
                mcp_server.check_accounts()
            assert not config.DB_PATH.exists()
        return
    con.execute("UPDATE schema_version SET version = ?", (db.SCHEMA_VERSION,))
    con.commit()
    group = database.url().split("//")[1].split("_service:")[0]
    con.execute(f"REVOKE INSERT (old) ON config_changes FROM {group}")
    con.commit()
    with pytest.raises(SystemExit, match=r"lacks INSERT on config_changes \(old\): run the SQL .*--role-sql accounts"):
        mcp_server.check_accounts()
    with monkeypatch.context() as m:
        m.setenv("accounts_database_url", config.DATABASE_URL)
        with pytest.raises(SystemExit, match="can write more"):
            mcp_server.check_accounts()
        m.setenv("accounts_database_url", "postgresql://nobody:hidden-word@localhost:1/none")
        with pytest.raises(SystemExit, match="can't use the accounts' database") as e:
            mcp_server.check_accounts()
        assert "hidden-word" not in str(e.value)
        m.delenv("accounts_database_url")
        mcp_server.check_accounts()
        assert "named tokens only" in capsys.readouterr().err


BAD_URLS = ["postgresq://svc:Hidden-1@localhost:1/db", "postgresql://svc:Hidden%zz1@localhost:1/db",
            "postgresql://svc:Hidden/1@localhost:1/db", "postgresql://svc:1/Hidden@localhost:1/db",
            "postgresql://svc:x@Hidden@localhost:1/db", "svc:Hidden@localhost:1/db",
            "postgresql://svc:Hidden[@localhost/db"]


@pytest.mark.parametrize("url", BAD_URLS)
@pytest.mark.parametrize("setting", ["mcp_database_url", "accounts_database_url"])
def test_a_mistyped_database_url_is_never_quoted(monkeypatch, capsys, setting, url):
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql://geo_mcp_service@localhost:1/db")
    monkeypatch.setenv(setting, url)
    with pytest.raises(SystemExit, match=f"{setting} isn't a valid database URL") as e:
        (mcp_server.check if setting == "mcp_database_url" else mcp_server.check_accounts)()
    out = capsys.readouterr()
    assert "Hidden" not in f"{e.value}{out.out}{out.err}"


@pytest.mark.parametrize("url", ["postgresql://u:p%40%2F%23@h.internal:5432/railway", "postgres://u:p@h/db",
                                 "postgresql://u:p@[::1]:5432/db?sslmode=require", "postgresql://u:p#x@h/db"])
def test_a_database_url_as_used_is_valid(url):
    assert db.valid_url(url)


def test_a_token_named_like_a_person_is_said_at_the_start(con, monkeypatch, capsys):
    people.add(con, people.CLI, "ada", roles.ADMIN, HASH)
    con.commit()
    monkeypatch.setenv("mcp_tokens", f"kiosk:{'k' * 40}")
    mcp_server.check_accounts()
    assert capsys.readouterr().err == ""
    monkeypatch.setenv("mcp_tokens", f"ada:{'t' * 40},kiosk:{'k' * 40}")
    mcp_server.check_accounts()
    said = capsys.readouterr().err
    assert "warning: ada: a token and a person have the same name" in said and "ttt" not in said


def test_the_accounts_role_is_written_only_when_asked_for(monkeypatch, capsys):
    def role_sql(*args):
        monkeypatch.setattr(sys, "argv", ["mcp_server.py", "--role-sql", *args])
        mcp_server.main()
        return capsys.readouterr().out
    for sql in (role_sql(), role_sql("service")):
        assert "GRANT SELECT ON prompts" in sql and "geo_accounts" not in sql
        assert not any(re.search(rf"\b{table}\b", sql) for table in db.PRIVATE)
    sql = role_sql("accounts")
    assert "CREATE ROLE geo_accounts_service LOGIN" in sql and "geo_mcp" not in sql


def test_a_local_database_never_uses_the_hosted_accounts(tmp_path, monkeypatch):
    with accounts_database("sqlite", tmp_path):
        monkeypatch.setenv("accounts_database_url", "postgresql://nobody@localhost:1/none")
        c = database.connect()
        assert isinstance(c, sqlite3.Connection)
        c.close()


# ---- Exports -------------------------------------------------------------------------------------------------------

def test_an_export_holds_no_account(con, tmp_path):
    for i in range(50):   # more than a page of them
        people.add(con, people.CLI, f"person{i}", roles.ADMIN, f"scrypt$known-hash-{i}", f"p{i}@orchardhall.example")
    value = signed_in(con, "bea", "reader")
    secret = [b"known-hash", b"orchardhall.example", sessions.hash_of(value).encode()]
    if not db.is_postgres():
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert all(s in (tmp_path / "t.db").read_bytes() for s in secret)
    with zipfile.ZipFile(io.BytesIO(export.build_export())) as z:
        data = z.read("geo.db")
        z.extract("geo.db", tmp_path / "out")
    assert not [s for s in secret if s in data]
    snapshot = sqlite3.connect(tmp_path / "out" / "geo.db")
    assert [snapshot.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in db.PRIVATE] == [0] * len(db.PRIVATE)
    assert snapshot.execute("SELECT COUNT(*) FROM config_changes").fetchone()[0] == 50
    snapshot.close()
    assert len(people.everyone(con)) == 51   # still in the database itself


def test_the_database_a_restore_puts_aside_holds_no_account(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    with accounts_database("sqlite", tmp_path) as con:
        people.add(con, people.CLI, "ada", roles.ADMIN, "scrypt$known-hash")
        con.commit()
        (tmp_path / "e.zip").write_bytes(export.build_export())
        export.restore_file(tmp_path / "e.zip")
        (kept,) = (tmp_path / "data" / "archive").iterdir()
        assert b"known-hash" not in kept.read_bytes()
        assert people.everyone(con) == []


def test_a_restore_that_fails_leaves_no_account_in_the_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    with accounts_database("sqlite", tmp_path) as con:
        people.add(con, people.CLI, "ada", roles.ADMIN, "scrypt$known-hash")
        con.commit()
        (tmp_path / "e.zip").write_bytes(export.build_export())

        def fails(con):
            raise OSError("disk full")
        monkeypatch.setattr(export, "_drop_private", fails)
        with pytest.raises(OSError):
            export.restore_file(tmp_path / "e.zip")
        assert list((tmp_path / "data" / "archive").iterdir()) == []
        assert [p["username"] for p in people.everyone(con)] == ["ada"]   # and the database is as it was


# ---- src/people.py -------------------------------------------------------------------------------------------------

def test_the_command_makes_the_first_admin_and_resets(con, monkeypatch, capsys):
    def run(*args):
        monkeypatch.setattr(sys, "argv", ["people.py", *args])
        command.main()
        return capsys.readouterr().out
    monkeypatch.setenv("mcp_tokens", f"kiosk:{'k' * 40}")
    first = run("add-admin", "Ada").split()[-1]
    stored = con.execute("SELECT password_hash FROM accounts").fetchone()[0]
    con.commit()
    assert passwords.matches(first, stored)
    second = run("reset", "ada").split()[-1]
    stored = con.execute("SELECT password_hash FROM accounts").fetchone()[0]
    con.commit()
    assert passwords.matches(second, stored) and not passwords.matches(first, stored)
    run("add-admin", "bea")
    assert run("list") == "ada  admin  password\nbea  admin  password\n"
    for args, says in ((("add-admin", "ada"), "already"), (("add-admin", "kiosk"), "something else"),
                       (("reset", "nobody"), "no person")):
        with pytest.raises(SystemExit, match=says):
            run(*args)
    assert [c[:2] for c in changes(con)] == [("cli", "ada"), ("cli", "ada"), ("cli", "bea")]
