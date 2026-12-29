"""The accounts' own connection. On Postgres it is a second role, which writes the account tables and adds to the
change log and can do nothing else: the MCP tools keep theirs, which only reads (docs/mcp.md, "The database roles")."""
import secrets

import anyio
import anyio.to_thread

import config
from storage import db

GROUP = "geo_accounts"       # holds the grants
LOGIN = f"{GROUP}_service"   # the hosted service's login
# Connections open at once per process, apart from the MCP tools' own. A request that waits for one holds no thread.
MAX_OPEN = 3
# What a change log line is made of: all that the role may write there, so not the id, which the database gives.
LOG_COLUMNS = ("at", "editor", "table_name", "key", "old", "new")
_slots = anyio.CapacityLimiter(MAX_OPEN)


class Unusable(RuntimeError):
    """The accounts can't be used as set up: the message says what to do."""


def url():
    return config.secret("accounts_database_url")


def on():
    """Whether this instance has accounts: always on SQLite, where they are in the same file, and on Postgres once
    accounts_database_url is set."""
    return not db.is_postgres() or bool(url())


def connect():
    """A connection that never touches the schema. On SQLite the setting isn't read, so that a run on a local database
    never writes a hosted one's accounts."""
    return db.connect_accounts(url() if db.is_postgres() else None)


async def run(fn, *args):
    """fn(con, *args) in a worker thread, on a connection of its own; what it wrote is committed unless it raises. At
    most MAX_OPEN at once. No pool, so a service without visitors has no connection open and can sleep."""
    def work():
        con = connect()
        try:
            result = fn(con, *args)
            con.commit()
            return result
        finally:
            con.close()
    return await anyio.to_thread.run_sync(work, limiter=_slots)


def check(con):
    """Raise Unusable unless the account tables are there, as this code needs them, and the role may use them."""
    if db.schema_version(con) < db.ACCOUNTS_VERSION:
        raise Unusable("the database has no account tables yet: start the dashboard of this release first, which "
                       "applies the schema (on a local database, `python src/people.py list` does too)")
    if db.is_postgres():
        needed = [(t, p) for t in db.PRIVATE for p in ("SELECT", "INSERT", "UPDATE", "DELETE")]
        missing = [f"{p} on {t}" for t, p in needed
                   if not con.execute("SELECT has_table_privilege(current_user, ?, ?)", (t, p)).fetchone()[0]]
        missing += [f"INSERT on config_changes ({c})" for c in LOG_COLUMNS if not con.execute(
            "SELECT has_column_privilege(current_user, 'config_changes', ?, 'INSERT')", (c,)).fetchone()[0]]
        if missing:
            raise Unusable(f"the role of accounts_database_url lacks {', '.join(missing)}: run the SQL of "
                           "`python src/mcp_server.py --role-sql accounts` with the admin URL")


def role_sql():
    """The SQL creating the group and its grants on the database it is run on, and the hosted service's login unless
    there is one. Run with the admin URL, once the schema has the account tables (docs/mcp.md, "The database roles")."""
    password = secrets.token_urlsafe(24)
    return "\n".join([
        "-- The accounts: read and write on their tables, add to the change log. Run with the admin URL.",
        "DO $$ BEGIN",
        f"  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{GROUP}') THEN CREATE ROLE {GROUP} NOLOGIN; END IF;",
        "END $$;",
        "DO $$ BEGIN",
        f"  EXECUTE format('GRANT CONNECT ON DATABASE %I TO {GROUP}', current_database());",
        "END $$;",
        f"GRANT USAGE ON SCHEMA public TO {GROUP};",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {', '.join(db.PRIVATE)} TO {GROUP};",
        f"GRANT INSERT ({', '.join(LOG_COLUMNS)}) ON config_changes TO {GROUP};",
        f"GRANT SELECT ON schema_version TO {GROUP};",
        "DO $$ BEGIN",
        f"  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{LOGIN}') THEN",
        f"    CREATE ROLE {LOGIN} LOGIN PASSWORD '{password}' CONNECTION LIMIT 10 IN ROLE {GROUP};",
        "  END IF;",
        "END $$;",
        f"ALTER ROLE {LOGIN} SET statement_timeout = '15s';",
        f"ALTER ROLE {LOGIN} SET idle_in_transaction_session_timeout = '60s';",
        f"-- The service's accounts_database_url: postgresql://{LOGIN}:{password}@<private host>:<port>/<database>",
        "-- If the login was there before, it keeps the password it had and the one above is nobody's.",
    ]) + "\n"
