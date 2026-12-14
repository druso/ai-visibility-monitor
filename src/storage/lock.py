"""The tick lock: one tick (or collect.py) at a time against a database. A Postgres advisory lock, held by its own
session, or a file lock next to the SQLite file."""
import fcntl
from contextlib import contextmanager

import config
from storage import db

LOCK_ID = 7_465_301   # any constant: the advisory lock's key


@contextmanager
def tick_lock():
    """Yields True if this process got the lock, False if another holds it."""
    if db.is_postgres():
        con = db.connect()
        try:
            got = con.execute("SELECT pg_try_advisory_lock(?)", (LOCK_ID,)).fetchone()[0]
            con.commit()
            yield got
        finally:
            con.close()   # ends the session, which releases the lock
    else:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(config.DATA_DIR / "tick.lock", "w") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True
