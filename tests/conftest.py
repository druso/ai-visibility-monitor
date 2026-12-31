import atexit
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
# The tests run on their own configuration folder (fictional brands, prompts and a test analysis), never an
# instance's: docs/testing.md.
os.environ["GEO_CONFIG_DIR"] = str(Path(__file__).parent / "config")
# ... and their own data folder, a temporary one, so no test writes into tests/data/ (tests/config's instance data
# folder) or the core's data/.
os.environ["GEO_DATA_DIR"] = tempfile.mkdtemp(prefix="geo-tests-")
atexit.register(shutil.rmtree, os.environ["GEO_DATA_DIR"], ignore_errors=True)
# ... and without a secret, from the shell or from the checkout's .env: a test that isn't faked can't reach a provider.
_example = (Path(__file__).parent.parent / ".env.example").read_text(encoding="utf-8")
for _name in re.findall(r"^(\w+)=", _example, re.M):
    os.environ.pop(_name, None)
    os.environ.pop(_name.upper(), None)
os.environ["DATABASE_URL"] = ""   # before config reads it: SQLite

import config  # noqa: E402

config.ENV_FILES = []
from storage import db  # noqa: E402

# Tests run on SQLite. With TEST_DATABASE_URL set, the fixtures parametrised with DATABASES (and tests/test_postgres.py)
# also run on Postgres: each test run creates its own database <name>_<pid> on that server, replaces it before each test
# and drops it at the end, so parallel runs (several worktrees) don't clash. The URL must be local and its database
# name must contain "test" (docs/testing.md).
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip() or None
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres"}   # "postgres": a container reached by its service name (CI uses localhost)

needs_postgres = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set")
DATABASES = ["sqlite", pytest.param("postgres", marks=needs_postgres)]


# An empty database with its schema is built once per process and copied for each test (docs/testing.md).
_build_sqlite = db._apply_sqlite
_ready_sqlite = None


def _copy_sqlite(con):
    """In place of db._apply_sqlite: an empty file gets a copy of the one built once; any other goes through the real
    thing."""
    global _ready_sqlite
    if con.execute("SELECT 1 FROM sqlite_master").fetchone():
        return _build_sqlite(con)
    if _ready_sqlite is None:
        _ready_sqlite = sqlite3.connect(":memory:", check_same_thread=False)
        _ready_sqlite.row_factory = sqlite3.Row
        _build_sqlite(_ready_sqlite)
    _ready_sqlite.backup(con)


db._apply_sqlite = _copy_sqlite


def _checked_url():
    u = urlsplit(TEST_DATABASE_URL)
    if u.hostname not in LOCAL_HOSTS or "test" not in u.path.lower():
        raise pytest.UsageError(f"TEST_DATABASE_URL must point at a local database whose name contains 'test' "
                                f"(got host {u.hostname}, database {u.path.lstrip('/')}): the tests wipe it.")
    return TEST_DATABASE_URL


_run_url = None   # this run's own database, created on first use
_ready_postgres = None   # the name of the one its tests get a copy of


def _run_database():
    """This run's database (created once, next to TEST_DATABASE_URL's), plus the databases of runs that died without
    dropping theirs removed. Returns its URL."""
    global _run_url
    if _run_url is None:
        import psycopg
        u = urlsplit(_checked_url())
        base = u.path.lstrip("/")
        name = f"{base}_{os.getpid()}"
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as raw:
            for (old,) in raw.execute("SELECT datname FROM pg_database WHERE datname LIKE %s", (base + r"\_%",)):
                pid = old[len(base) + 1:].removesuffix("_ready")
                if pid.isdigit() and not _alive(int(pid)):
                    raw.execute(f'DROP DATABASE IF EXISTS "{old}" WITH (FORCE)')
            raw.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            raw.execute(f'CREATE DATABASE "{name}"')
        _run_url = urlunsplit(u._replace(path="/" + name))
    return _run_url


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def pytest_sessionfinish(session):
    if _run_url:
        import psycopg
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as raw:
            name = urlsplit(_run_url).path.lstrip("/")
            raw.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
            raw.execute(f'DROP DATABASE IF EXISTS "{name}_ready" WITH (FORCE)')


def _copy_postgres():
    """This run's database replaced by a copy of the one with its schema, which is built the first time."""
    global _ready_postgres
    import psycopg
    name = urlsplit(_run_database()).path.lstrip("/")
    if _ready_postgres is None:
        with postgres():
            db.connect().close()
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as raw:
            raw.execute(f'DROP DATABASE IF EXISTS "{name}_ready" WITH (FORCE)')
            raw.execute(f'ALTER DATABASE "{name}" RENAME TO "{name}_ready"')
        _ready_postgres = f"{name}_ready"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as raw:
        raw.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        raw.execute(f'CREATE DATABASE "{name}" TEMPLATE "{_ready_postgres}"')


@contextmanager
def postgres(schema=False):
    """This run's test Postgres database, with config.DATABASE_URL pointing at it, so db.connect() and db.is_postgres()
    follow: emptied (schema public dropped), so that the first db.connect() applies the schema, or a copy that has it.
    Yields its URL."""
    import psycopg
    url = _run_database()
    if schema:
        _copy_postgres()
    else:
        with psycopg.connect(url, autocommit=True) as raw:
            raw.execute("DROP SCHEMA public CASCADE")
            raw.execute("CREATE SCHEMA public")
    db._schema_done.discard(url)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "DATABASE_URL", url)
        yield url


@contextmanager
def database(kind, sqlite_path):
    """An empty database of either kind with its schema, as the app connects to it: SQLite at sqlite_path, or the
    test Postgres. Yields an open connection."""
    if kind == "sqlite":
        con = db.connect(sqlite_path)
        try:
            yield con
        finally:
            con.close()
        return
    with postgres(schema=True):
        con = db.connect()
        try:
            yield con
        finally:
            con.close()


@contextmanager
def mcp_reader(url):
    """The URL of a login of the MCP server's role, made by role_sql() on the test Postgres at url. Roles belong to the
    whole server: names of their own, so test processes sharing it don't meet, dropped whatever happens. The caller has
    no transaction open. Yields (the login's URL, the group role)."""
    import mcpserver
    group = f"geo_mcp_test_{secrets.token_hex(6)}"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(mcpserver, "GROUP", group)
        sql = mcpserver.role_sql("reader")
    with _login(url, sql, f"{group}_reader", group) as login_url:
        yield login_url, group


@contextmanager
def accounts_writer(url):
    """The same for the accounts' role, made by accounts.database.role_sql(): yields its login's URL."""
    from accounts import database
    group = f"geo_accounts_test_{secrets.token_hex(6)}"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(database, "GROUP", group)
        mp.setattr(database, "LOGIN", f"{group}_service")
        sql = database.role_sql()
    with _login(url, sql, f"{group}_service", group) as login_url:
        yield login_url


@contextmanager
def editor_writer(url):
    """The same for the role of the tools that change something, made by mcpserver.editor.role_sql()."""
    from mcpserver import editor
    group = f"geo_editor_test_{secrets.token_hex(6)}"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(editor, "GROUP", group)
        mp.setattr(editor, "LOGIN", f"{group}_service")
        sql = editor.role_sql()
    with _login(url, sql, f"{group}_service", group) as login_url:
        yield login_url


@contextmanager
def _login(url, sql, login, group):
    admin = db.connect_postgres(url)
    try:
        admin.raw.execute(sql)
        admin.commit()
        password = re.search(r"PASSWORD '([^']+)'", sql)[1]
        u = urlsplit(url)
        yield urlunsplit(u._replace(netloc=f"{login}:{password}@{u.hostname}:{u.port or 5432}"))
    finally:
        admin.rollback()
        for role in (login, group):
            if admin.execute("SELECT 1 FROM pg_roles WHERE rolname = ?", (role,)).fetchone():
                admin.execute(f"GRANT {role} TO CURRENT_USER")   # only a superuser may do the next without it
                admin.execute(f"DROP OWNED BY {role}")   # its grants, which would keep the role
                admin.execute(f"DROP ROLE {role}")
        admin.commit()
        admin.close()


@contextmanager
def accounts_database(kind, tmp_path):
    """An empty database whose accounts the code reaches as the hosted service does: on Postgres with a login of the
    accounts' role, on SQLite in the same file. Yields a connection that may do anything."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(config, "DB_PATH", tmp_path / "t.db")
        with database(kind, tmp_path / "t.db") as con:
            if kind == "sqlite":
                yield con
                return
            with accounts_writer(config.DATABASE_URL) as login_url:
                mp.setenv("accounts_database_url", login_url)
                yield con


def signed_in(con, username, role):
    """A new person with this role, whatever it is, and a session of theirs: the cookie's value."""
    from accounts import sessions
    con.execute("INSERT INTO accounts (username, role, google_email, created_at) VALUES (?,?,?,?)",
                (username, role, f"{username}@orchardhall.example", "2026-11-02T08:00:00+00:00"))
    value = sessions.start(con, con.execute("SELECT id FROM accounts WHERE username = ?", (username,)).fetchone()[0])
    con.commit()
    return value


# ---- No transaction while waiting (docs/development.md, "Database code") -------------------------------------------

_connections = []   # every connection db.connect() gave in this test
_waits = []         # the waits that found one of them in a transaction


def external(what):
    """A fake calls this where the real thing would wait on something outside the database."""
    for con in list(_connections):
        try:
            waiting = con.in_transaction
        except sqlite3.ProgrammingError:   # closed
            continue
        if waiting:
            _waits.append(what)


def _guarded(fn, what):
    def run(*args, **kwargs):
        external(what)
        return fn(*args, **kwargs)
    return run


@pytest.fixture(autouse=True)
def no_transaction_while_waiting(monkeypatch):
    """Fails a test whose code waits on a provider, a page, an LLM or a pool of calls with a transaction open: on
    Postgres it would keep its locks meanwhile. The calls on the way to most tests' fakes are wrapped here; a fake of
    anything else calls external() itself."""
    import jobqueue
    from collection import brightdata, oxylabs, redirects
    _connections.clear()
    _waits.clear()
    connect = db.connect

    def tracked(path=None):
        con = connect(path)
        _connections.append(con)
        return con
    monkeypatch.setattr(db, "connect", tracked)
    for owner, name in ((oxylabs, "submit"), (oxylabs, "fetch"), (brightdata, "submit"), (brightdata, "fetch"),
                        (redirects.Resolver, "lookup"), (jobqueue, "wait_futures")):
        what = f"{getattr(owner, '__name__', owner)}.{name}"
        monkeypatch.setattr(owner, name, _guarded(getattr(owner, name), what))
    yield
    for con in _connections:   # one a failed test left open would block the next wipe of the Postgres database
        with suppress(sqlite3.ProgrammingError):   # opened by another thread
            con.close()
    assert not _waits, f"waited with a transaction open: {', '.join(sorted(set(_waits)))}"
