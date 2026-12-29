"""Database connection, schema and seeding of prompts/brands.

Postgres when DATABASE_URL is set (in .env or the environment), otherwise the SQLite file config.DB_PATH
(data/geo.db), created on first use. The code writes SQLite-style SQL (`?` placeholders); on Postgres, PgConnection
translates it, so every module runs unchanged on both. Rows support both row["name"] and row[0], as sqlite3.Row.
"""
import itertools
import re
import sqlite3
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import urlsplit

import config

SRC = Path(__file__).parent

# Tables in foreign-key order, for copy(). Not domain_types: each database gets it from the configuration it is opened
# with, nor answers_fts (SQLite only), which export.build_export() fills.
TABLES = ["prompts", "brands", "domain_labels", "settings", "annotations", "config_changes",
          "analyses", "prompt_analyses", "collections", "replies", "redo_requests", "answers", "reply_redirects",
          "scheduler_state", "pages", "page_texts", "sources", "quotes", "organic_results", "products", "offers", "ads",
          "places", "search_queries", "coverage", "light_versions", "answer_light", "question_brands", "mentions",
          "product_brands", "ad_brands", "place_brands", "answer_sites", "source_light", "text_light", "page_mentions",
          "false_matches", "quote_checks", "domains", "jobs", "logs", "llm_batches",
          "marks", "outputs", "analysis_fields"]
# Who may sign in, and the assistants they connected (docs/accounts.md): never in an export or a copy, and written
# through a role of their own.
PRIVATE = ["accounts", "sessions", "signin_failures", "pending_signins", "oauth_clients", "oauth_requests",
           "oauth_grants", "oauth_tokens"]

# The version of schema.sql and schema_pg.sql: raise it with every change to either (tests/test_schema.py). A database
# that has it is left alone at start; one with a lower version, or none, gets the schema applied (ensure_schema()).
SCHEMA_VERSION = 13
ACCOUNTS_VERSION = 13   # the one that last changed a PRIVATE table: what a service that signs people in needs at least
SCHEMA_LOCK_ID = 7_465_302   # advisory lock: one process at a time applies the schema (lock.LOCK_ID is the tick's)
# Applying it waits this long for each lock, since every other query on a table queues behind a waiting ALTER; then it
# lets go of all it has, pauses as long, and tries again. A try can meet several locks, so a query can wait for longer.
LOCK_TIMEOUT_S, LOCK_TRIES = 3, 10

_schema_done = set()   # databases whose schema this process has already checked


class SchemaBusy(RuntimeError):
    """The schema needs applying, but other sessions kept its tables locked."""


def is_postgres():
    return bool(config.DATABASE_URL)


def location():
    """Where the data lives, for logs: no password."""
    if is_postgres():
        u = urlsplit(config.DATABASE_URL)
        return f"PostgreSQL {u.hostname}{u.path}"
    return f"SQLite {config.DB_PATH}"


def valid_url(url):
    """Whether this is a Postgres URL that says what its writer meant. The driver's errors quote parts of a mistyped
    one, the password too; so would location() when a / or an @ in the password moves its end into the host or the
    database."""
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    try:
        urlsplit(url)
        parts = conninfo_to_dict(url)
    except (ValueError, psycopg.Error):
        return False
    return (url.startswith(("postgresql://", "postgres://"))
            and "@" not in str(parts.get("host", "")) + str(parts.get("dbname", ""))
            and all(p.isdigit() for p in str(parts.get("port") or 0).split(",")))


def connect(path=None):
    """A connection to the app's database; with `path`, to that SQLite file instead."""
    if path is None and is_postgres():
        return connect_postgres(config.DATABASE_URL)
    return connect_sqlite(Path(path or config.DB_PATH))


READONLY_TIMEOUT_S = 15


def connect_readonly(path=None):
    """A read-only connection that never touches the schema (the MCP server): to the app's database
    (DATABASE_URL), or with `path` to that SQLite file. Postgres: every transaction
    read-only and statements cut at READONLY_TIMEOUT_S (the read-only role is the real guard); SQLite: opened in
    mode=ro, so a write raises and a missing file is an error instead of a new empty database, and with no way to
    attach another file, or this one again, which could be written.
    A Postgres connection that the network lost without closing it (a laptop's sleep, a NAT drop) fails within about
    half a minute, waiting for a reply (keepalives) or sending a query (tcp_user_timeout), instead of holding its
    call, and the MCP server's slot, for hours."""
    if path is None and is_postgres():
        return _connect_service(config.DATABASE_URL, "-c default_transaction_read_only=on ")
    con = _open_sqlite(Path(path or config.DB_PATH), "ro")
    con.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
    return con


def connect_accounts(url=None):
    """A connection for the PRIVATE tables that never touches the schema either: to Postgres at `url`, whose role may
    write only these (accounts/database.py), with the timeouts of connect_readonly(); without one, to the SQLite
    file."""
    if url:
        return _connect_service(url)
    con = _open_sqlite(Path(config.DB_PATH), "rw")
    con.execute("PRAGMA foreign_keys = ON")
    return con


def _connect_service(url, options=""):
    import psycopg
    return PgConnection(psycopg.connect(
        url, connect_timeout=30, options=f"{options}-c statement_timeout={READONLY_TIMEOUT_S * 1000}", keepalives=1,
        keepalives_idle=10, keepalives_interval=5, keepalives_count=3, tcp_user_timeout=30_000))   # the last in ms


def _open_sqlite(db_path, mode):
    if not db_path.exists():
        raise FileNotFoundError(f"no database at {db_path}")
    con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode={mode}", uri=True, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


_savepoints = itertools.count(1)


class TransactionLost(Exception):
    """An error took the whole transaction with it, not only a savepoint: the connection dropped, or SQLite rolled back
    by itself (a full disk). What wasn't committed is gone, so nothing may go on as if it were there."""


@contextmanager
def savepoint(con):
    """Run a block in a savepoint: its writes stay if it succeeds, and only they are rolled back if it raises (the
    exception is re-raised). The transaction around it is the caller's to commit. Raises TransactionLost instead when
    the savepoint is gone too. On SQLite a savepoint opened outside a transaction would become the transaction, and its
    release a commit, so one is begun first."""
    if isinstance(con, sqlite3.Connection) and not con.in_transaction:
        con.execute("BEGIN")
    name = f"sp_{next(_savepoints)}"
    con.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException as e:
        try:
            con.execute(f"ROLLBACK TO SAVEPOINT {name}")
            con.execute(f"RELEASE SAVEPOINT {name}")
        except Exception:
            raise TransactionLost(f"{type(e).__name__}: {e}") from e
        raise
    con.execute(f"RELEASE SAVEPOINT {name}")


def lock_rows(con, table, ids):
    """Hold these rows, in order of id, until the transaction ends: another lock_rows() or an update of one waits, a
    reader or a row that refers to one doesn't. SQLite has one writer at a time: the transaction becomes it."""
    if isinstance(con, PgConnection):
        ids = sorted(set(ids))
        con.execute(f"SELECT id FROM {table} WHERE id IN ({','.join('?' * len(ids)) or 'NULL'}) ORDER BY id "
                    "FOR NO KEY UPDATE", ids)
    elif not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")


def lock_table(con, table):
    """Be the only writer of this table until the transaction ends, also for the rows it doesn't have yet; readers don't
    wait. For what is read, checked and then written."""
    if isinstance(con, PgConnection):
        con.execute(f"LOCK TABLE {table} IN SHARE ROW EXCLUSIVE MODE")
    elif not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")


def connect_sqlite(db_path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    if str(db_path.resolve()) not in _schema_done:
        ensure_schema(con, db_path)
        _schema_done.add(str(db_path.resolve()))
    return con


# Nothing changes the tables of a database with rows: it is refused, and its export loaded into an empty one.
OLD_SCHEMA = ("{where} was made by an earlier release, whose tables this one can't use. This code starts from an "
              "empty database: move the old one aside. To use its answers with this code, export it with the release "
              "that made it (`python src/export.py export <zip>`), then load that into an empty database with "
              "`python scripts/load_export.py <zip>` of release v0.12.0.")


EARLIER_TABLES = ("responses", "confirmed_false_matches", "analysis_backfills")   # an earlier release had one of them,
SINCE = (("page_texts", "replaced_by"), ("pages", "checked_at"))   # or one of these tables without this column


class OldDatabase(SystemExit):
    """An earlier release made this database. It ends a command with its message; the dashboard shows it (app.py)."""


def made_by_an_earlier_release(con):
    """By its shape: a table that only earlier releases had, or one that lacks a column. Not by its version, which may
    have been deleted to apply the schema again (docs/deployment.md)."""
    return any(has_table(con, t) for t in EARLIER_TABLES) or any(
        has_table(con, table) and column not in [
            c[0] for c in con.execute(f"SELECT * FROM {table} LIMIT 0").description] for table, column in SINCE)


def has_table(con, name):
    if isinstance(con, PgConnection):   # not to_regclass(): it can miss a table made while this transaction waited
        return con.execute("SELECT 1 FROM pg_class WHERE relname = ? AND relnamespace = current_schema()::regnamespace",
                           (name,)).fetchone() is not None
    return con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone() is not None


def schema_version(con):
    """The schema version the database has; 0 for an empty database, or one whose version was deleted."""
    row = con.execute("SELECT version FROM schema_version").fetchone() if has_table(con, "schema_version") else None
    return row[0] if row else 0


def ensure_schema(con, where):
    """Apply the schema if the database's version is lower than the code's. A current database is only read, so a
    start takes no lock on a table. A database with a higher version (an older image started after a newer one) is left
    as it is; one an earlier release made is refused, unchanged."""
    found = schema_version(con)
    con.commit()
    if found == SCHEMA_VERSION:
        return
    if found > SCHEMA_VERSION:
        print(f"{where} has schema version {found}, newer than this code's {SCHEMA_VERSION}: left as it is.")
        return
    if made_by_an_earlier_release(con):
        raise OldDatabase(OLD_SCHEMA.format(where=where))
    (_apply_postgres if isinstance(con, PgConnection) else _apply_sqlite)(con)


def _apply_sqlite(con):
    """Not one transaction (executescript commits as it goes): every step can run again, the version comes last."""
    con.executescript((SRC / "schema.sql").read_text())
    _declare_types(con)
    _record_version(con)
    con.commit()


def _apply_postgres(con):
    """The whole schema and its version in one transaction, waiting LOCK_TIMEOUT_S at most for each lock.
    Raises SchemaBusy."""
    from psycopg import errors
    refused = None
    for attempt in range(LOCK_TRIES):
        if attempt:
            time.sleep(LOCK_TIMEOUT_S)
        try:
            con.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT_S}s'")
            con.execute("SELECT pg_advisory_xact_lock(?)", (SCHEMA_LOCK_ID,))
            if schema_version(con) < SCHEMA_VERSION:   # another process may just have applied it
                con.raw.execute((SRC / "schema_pg.sql").read_text())
                _declare_types(con)
                _record_version(con)
            con.commit()
            return
        except (errors.LockNotAvailable, errors.DeadlockDetected) as e:
            con.rollback()
            refused = e
    raise SchemaBusy(f"The schema of {location()} needs an update to version {SCHEMA_VERSION}, but another session "
                     f"kept it locked (a running tick, or a process applying the schema). Nothing was changed: start "
                     f"again once it has finished.") from refused


def _declare_types(con):
    """The declared domain types, with the schema: its view gives no owner without them."""
    from storage import config_tables
    config_tables.sync_domain_types(con)


def _record_version(con):
    con.execute("DELETE FROM schema_version")
    con.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))


# ---- Postgres ----------------------------------------------------------------------------------------------------

class Row(tuple):
    """A result row readable by position or by column name, like sqlite3.Row."""
    def __new__(cls, values, names):
        row = super().__new__(cls, values)
        row._names = names
        return row

    def __getitem__(self, key):
        return super().__getitem__(self._names.index(key) if isinstance(key, str) else key)

    def keys(self):
        return list(self._names)


def _row_factory(cursor):
    names = [c.name for c in cursor.description or []]
    return lambda values: Row(values, names)


def _pg_sql(sql):
    return sql.replace("%", "%%").replace("?", "%s")


class PgConnection:
    """The subset of the sqlite3.Connection API the app uses, on a psycopg connection."""
    def __init__(self, con):
        self.raw = con

    def execute(self, sql, params=None):
        cur = self.raw.cursor(row_factory=_row_factory)
        cur.execute(_pg_sql(sql) if params else sql, params or None)
        return cur

    def executemany(self, sql, seq):
        cur = self.raw.cursor(row_factory=_row_factory)
        cur.executemany(_pg_sql(sql), list(seq))
        return cur

    @property
    def in_transaction(self):
        """Whether a transaction is open, as sqlite3.Connection says it. On Postgres a SELECT opens one too."""
        from psycopg.pq import TransactionStatus as T
        return self.raw.info.transaction_status in (T.ACTIVE, T.INTRANS, T.INERROR)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


def connect_postgres(url):
    import psycopg
    # Keepalives so a connection held through a long poll isn't dropped silently by the network.
    con = PgConnection(psycopg.connect(url, connect_timeout=30, keepalives=1, keepalives_idle=60))
    if url not in _schema_done:
        try:
            ensure_schema(con, location())
        except BaseException:
            con.close()
            raise
        _schema_done.add(url)
    return con


def script(con, sql):
    """Run several SQL statements (e.g. an analysis's views.sql) in the caller's transaction."""
    if isinstance(con, PgConnection):
        con.raw.execute(sql)
        return
    statement = ""   # one by one: executescript() would commit what the caller has written so far
    for part in re.split("(?<=;)", sql):
        statement += part
        if sqlite3.complete_statement(statement):
            con.execute(statement)
            statement = ""
    con.execute(statement)   # the last one may lack its `;`


def pipeline(con):
    """Context manager that batches many writes into few round trips on Postgres (no-op on SQLite)."""
    return con.raw.pipeline() if isinstance(con, PgConnection) else nullcontext()


def copy(src, dst, tables=None, convert=None):
    """Copy tables (default: every one of TABLES, so none of PRIVATE) from one database to another, keeping ids and the
    columns both have. Every table of dst must be empty. `convert` maps (table, column) to a function applied to
    that column's values. Returns {table: rows}."""
    counts, convert = {}, convert or {}
    for table in TABLES:
        if dst.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]:
            raise SystemExit(f"The target database already has rows in {table}; copy only into an empty database.")
    for table in tables or TABLES:
        dst_cols = [c[0] for c in dst.execute(f"SELECT * FROM {table} LIMIT 0").description]
        cols = [c[0] for c in src.execute(f"SELECT * FROM {table} LIMIT 0").description
                if c[0] in dst_cols and c[0] != "answer_tsv"]   # answer_tsv: generated by Postgres
        fns = [convert.get((table, c)) for c in cols]
        insert = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
        cur = src.execute(f"SELECT {', '.join(cols)} FROM {table}")
        counts[table] = 0
        while rows := cur.fetchmany(500):
            dst.executemany(insert, [tuple(f(v) if f else v for f, v in zip(fns, r)) for r in rows])
            counts[table] += len(rows)
        if isinstance(dst, PgConnection) and "id" in cols:
            # Ids were copied as they were, so move the identity sequence past them.
            dst.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), COALESCE(MAX(id), 0) + 1, false) "
                        f"FROM {table}")
    dst.commit()
    return counts


# ---- Seeding -----------------------------------------------------------------------------------------------------

def seed(con):
    """Fill the empty configuration tables from the seed files (storage/config_tables.py); tables with rows are the
    source of truth and are left alone. Returns the number of prompts added."""
    from storage import config_tables
    return config_tables.seed(con)
