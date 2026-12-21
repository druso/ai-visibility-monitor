import atexit
import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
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

import config  # noqa: E402
from storage import db  # noqa: E402

# Tests run on SQLite. With TEST_DATABASE_URL set, the fixtures parametrised with DATABASES (and tests/test_postgres.py)
# also run on Postgres: each test run creates its own database <name>_<pid> on that server, wipes it before each test
# and drops it at the end, so parallel runs (several worktrees) don't clash. The URL must be local and its database
# name must contain "test" (docs/testing.md).
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip() or None
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "postgres"}   # "postgres": a container reached by its service name (CI uses localhost)

needs_postgres = pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set")
DATABASES = ["sqlite", pytest.param("postgres", marks=needs_postgres)]


def _checked_url():
    u = urlsplit(TEST_DATABASE_URL)
    if u.hostname not in LOCAL_HOSTS or "test" not in u.path.lower():
        raise pytest.UsageError(f"TEST_DATABASE_URL must point at a local database whose name contains 'test' "
                                f"(got host {u.hostname}, database {u.path.lstrip('/')}): the tests wipe it.")
    return TEST_DATABASE_URL


_run_url = None   # this run's own database, created on first use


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
                pid = old[len(base) + 1:]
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
            raw.execute(f'DROP DATABASE IF EXISTS "{urlsplit(_run_url).path.lstrip("/")}" WITH (FORCE)')


@contextmanager
def postgres():
    """This run's test Postgres database, emptied (schema public dropped), with config.DATABASE_URL pointing at it,
    so db.connect() and db.is_postgres() follow. Yields its URL."""
    import psycopg
    url = _run_database()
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
    with postgres():
        con = db.connect()
        try:
            yield con
        finally:
            con.close()
