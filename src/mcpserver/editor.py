"""The connection of the tools that change something. On Postgres it is a role of its own, which reads what the other tools
read, writes the tables of WRITES, adds to the change log and can do nothing else (docs/mcp.md, "The database roles")."""
import config
from changes import Refused
from mcpserver import GRANTED
from storage import db, service_role

GROUP = "geo_editor"         # holds the grants
LOGIN = f"{GROUP}_service"   # the hosted service's login
WRITES = ("dashboards", "prepared_changes")
READS = tuple(t for t in GRANTED if t not in WRITES)


def url():
    return config.secret("editor_database_url")


def on():
    """Whether this instance can be changed from an assistant: always on SQLite, where it is the same file, and on
    Postgres once editor_database_url is set."""
    return not db.is_postgres() or bool(url())


def connect():
    if not on():
        raise Refused("changing things from an assistant isn't set up on this instance: an admin sets editor_database_url "
                      "(docs/mcp.md, \"The database roles\")")
    return db.connect_writer(url() if db.is_postgres() else None)


def missing(con):
    """What the role of a Postgres connection lacks."""
    return service_role.missing(con, WRITES, READS)


def role_sql():
    return service_role.sql("The tools that change something: write on their tables, add to the change log, read the rest.",
                            GROUP, LOGIN, "editor_database_url", WRITES, READS)
