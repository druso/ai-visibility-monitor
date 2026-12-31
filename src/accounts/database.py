"""The accounts' own connection. On Postgres it is a second role, which writes the account tables and adds to the
change log and can do nothing else: the MCP tools keep theirs, which only reads (docs/mcp.md, "The database roles")."""
import anyio
import anyio.to_thread

import config
from storage import db, service_role

GROUP = "geo_accounts"       # holds the grants
LOGIN = f"{GROUP}_service"   # the hosted service's login
# Connections open at once per process, apart from the MCP tools' own. A request that waits for one holds no thread.
MAX_OPEN = 3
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
    return db.connect_writer(url() if db.is_postgres() else None)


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
        raise Unusable("the database has no account tables yet: start the settings app of this release first, which "
                       "applies the schema (on a local database, `python src/people.py list` does too)")
    if db.is_postgres():
        missing = service_role.missing(con, db.PRIVATE)
        if missing:
            raise Unusable(f"the role of accounts_database_url lacks {', '.join(missing)}: run the SQL of "
                           "`python src/mcp_server.py --role-sql accounts` with the admin URL")


def role_sql():
    return service_role.sql("The accounts: read and write on their tables, add to the change log.", GROUP, LOGIN,
                            "accounts_database_url", db.PRIVATE, ["schema_version"])
