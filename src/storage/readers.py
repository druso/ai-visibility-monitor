"""The connections of the hosted service that only read, the MCP tools' and the pages' alike: at most MAX_OPEN at once per
process, so that three processes fit in a login's limit (mcpserver.role_sql()). The others wait their turn. No pool: a
service without visitors has no connection open and can sleep."""
import threading
from contextlib import contextmanager

from storage import db

MAX_OPEN = 3
_slots = threading.BoundedSemaphore(MAX_OPEN)


@contextmanager
def connection(connect=db.connect_readonly):
    """A connection of its own from `connect`, closed at the end."""
    with _slots:
        con = connect()
        try:
            yield con
        finally:
            con.close()
