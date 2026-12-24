"""Database connection, schema and seeding of prompts/brands.

Postgres when DATABASE_URL is set (in .env or the environment), otherwise the SQLite file config.DB_PATH
(data/geo.db), created on first use. The code writes SQLite-style SQL (`?` placeholders); on Postgres, PgConnection
translates it, so every module runs unchanged on both. Rows support both row["name"] and row[0], as sqlite3.Row.
"""
import hashlib
import itertools
import sqlite3
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import urlsplit

import config

SRC = Path(__file__).parent

# Tables in foreign-key order, for copy(). answers_fts (SQLite only) is rebuilt by extraction instead.
TABLES = ["prompts", "brands", "domain_labels", "settings", "annotations", "analysis_backfills", "config_changes", "analyses", "prompt_analyses", "runs", "responses", "scheduler_state", "pages", "page_versions", "page_mentions",
          "sources", "source_urls", "quotes", "quote_checks", "organic_results", "source_redirects", "mentions", "domains", "page_facts", "answer_facts", "source_facts", "jobs",
          "ticks", "logs", "llm_batches", "analysis_results", "analysis_fields", "confirmed_false_matches"]

_schema_done = set()   # databases whose schema this process has already applied


def is_postgres():
    return bool(config.DATABASE_URL)


def location():
    """Where the data lives, for logs: no password."""
    if is_postgres():
        u = urlsplit(config.DATABASE_URL)
        return f"PostgreSQL {u.hostname}{u.path}"
    return f"SQLite {config.DB_PATH}"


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
    mode=ro, so a write raises and a missing file is an error instead of a new empty database.
    A Postgres connection that the network lost without closing it (a laptop's sleep, a NAT drop) fails within about
    half a minute, waiting for a reply (keepalives) or sending a query (tcp_user_timeout), instead of holding its
    call, and the MCP server's slot, for hours."""
    if path is None and is_postgres():
        import psycopg
        opts = f"-c default_transaction_read_only=on -c statement_timeout={READONLY_TIMEOUT_S * 1000}"
        return PgConnection(psycopg.connect(
            config.DATABASE_URL, connect_timeout=30, options=opts, keepalives=1, keepalives_idle=10,
            keepalives_interval=5, keepalives_count=3, tcp_user_timeout=30_000))   # tcp_user_timeout in ms
    db_path = Path(path or config.DB_PATH)
    if not db_path.exists():
        raise FileNotFoundError(f"no database at {db_path}")
    con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.create_function("md5", 1, md5, deterministic=True)
    return con


_savepoints = itertools.count(1)


@contextmanager
def savepoint(con):
    """Run a block in a savepoint: its writes stay if it succeeds, and only they are rolled back if it raises (the
    exception is re-raised). The transaction around it is the caller's to commit. On SQLite a savepoint opened outside
    a transaction would become the transaction, and its release a commit, so one is begun first."""
    if isinstance(con, sqlite3.Connection) and not con.in_transaction:
        con.execute("BEGIN")
    name = f"sp_{next(_savepoints)}"
    con.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException:
        con.execute(f"ROLLBACK TO SAVEPOINT {name}")
        con.execute(f"RELEASE SAVEPOINT {name}")
        raise
    con.execute(f"RELEASE SAVEPOINT {name}")


def md5(text):
    """Postgres's md5(text): the hex MD5 of the text's UTF-8 bytes (NULL stays NULL)."""
    return None if text is None else hashlib.md5(text.encode()).hexdigest()


def connect_sqlite(db_path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=30)
    con.row_factory = sqlite3.Row
    con.create_function("md5", 1, md5, deterministic=True)   # Postgres has md5() built in
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")
    if str(db_path.resolve()) not in _schema_done:
        if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'citations'").fetchone():
            raise SystemExit(OLD_SCHEMA.format(where=db_path))
        _add_columns(con)
        con.executescript((SRC / "schema.sql").read_text())
        _schema_done.add(str(db_path.resolve()))
    return con


# Columns added after a table was first created: (table, column, SQLite definition). SQLite has no ADD COLUMN IF NOT
# EXISTS, so they are added here when missing; schema_pg.sql uses ALTER TABLE ... ADD COLUMN IF NOT EXISTS.
ADDED_COLUMNS = [("prompts", "intent", "TEXT"), ("prompts", "weight", "REAL NOT NULL DEFAULT 1"),
                 ("responses", "cost", "REAL"), ("responses", "cost_unit", "TEXT"),
                 ("page_versions", "extractor_version", "TEXT")]


def _add_columns(con):
    for table, column, definition in ADDED_COLUMNS:
        cols = [r[1] for r in con.execute(f"PRAGMA table_info({table})")]
        if cols and column not in cols:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


# Any `citations` table is old: the table is called `sources` since.
OLD_SCHEMA = ("{where} has an old schema (a `citations` table, renamed `sources` since). This code starts from an "
              "empty database: move the old one aside. To use its answers with this code, load its export into an "
              "empty database with `python src/export.py replay <zip>`.")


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
        if con.execute("SELECT to_regclass('citations')").fetchone()[0]:
            raise SystemExit(OLD_SCHEMA.format(where=location()))
        con.raw.execute((SRC / "schema_pg.sql").read_text())
        con.commit()
        _schema_done.add(url)
    return con


def script(con, sql):
    """Run several SQL statements (e.g. an analysis's views.sql)."""
    if isinstance(con, PgConnection):
        con.raw.execute(sql)
    else:
        con.executescript(sql)


def pipeline(con):
    """Context manager that batches many writes into few round trips on Postgres (no-op on SQLite)."""
    return con.raw.pipeline() if isinstance(con, PgConnection) else nullcontext()


def copy(src, dst, tables=None, convert=None):
    """Copy tables (default: every table) from one database to another, keeping ids and the columns both have.
    Every table of dst must be empty. `convert` maps (table, column) to a function applied to that column's values.
    Returns {table: rows}."""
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
