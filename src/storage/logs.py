"""The output of a run, saved in the database (table `logs`) so the export carries every log wherever the code ran:
on Railway stdout goes only to Railway's log stream.

    with logs.capture("tick") as log:
        ...                      # everything printed (stdout and stderr) is copied into the run's row
        log.summary = "..."      # optional one-line summary

The row is written when the run starts (status `running`), saved again while it runs (Postgres only, every FLUSH_S
seconds, so a killed tick keeps what it printed; on SQLite a second writer would wait for the pipeline's own write
lock, so only at the end), and finished with status `ok` or `error` (with the traceback). The copy uses its own
connection, so it never commits the pipeline's transaction; a failure to save a log never stops the run.
"""
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timezone

from storage import db

MAX_CHARS = 2_000_000    # per run; the rest is dropped with a note
FLUSH_S = 20


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Run:
    def __init__(self, source):
        self.source, self.summary = source, None
        self.parts, self.size, self.cut = [], 0, False
        self.lock = threading.Lock()
        self.thread = threading.get_ident()
        self.periodic = db.is_postgres()
        self.last = time.time()
        self.con = db.connect()
        self.id = self.con.execute("INSERT INTO logs (source, started_at, status) VALUES (?, ?, 'running') "
                                   "RETURNING id", (source, now())).fetchone()[0]
        self.con.commit()

    def add(self, text):
        with self.lock:
            if self.size < MAX_CHARS:
                self.parts.append(text[:MAX_CHARS - self.size])
                self.size += len(self.parts[-1])
            elif not self.cut:
                self.cut = True
                self.parts.append(f"\n[log cut at {MAX_CHARS:,} characters]\n")
        if self.periodic and threading.get_ident() == self.thread and time.time() - self.last > FLUSH_S:
            self.save("running")

    def text(self):
        with self.lock:
            return "".join(self.parts)

    def save(self, status, finished=False):
        self.last = time.time()
        try:
            self.con.execute("UPDATE logs SET status = ?, summary = ?, text = ?, finished_at = ? WHERE id = ?",
                             (status, self.summary, self.text(), now() if finished else None, self.id))
            self.con.commit()
        except Exception as e:   # a log must never stop the run
            try:
                self.con.rollback()
            except Exception:
                pass
            sys.__stderr__.write(f"(log {self.id} not saved: {e})\n")


class Tee:
    """A text stream writing to the original stream and to the run's log."""
    def __init__(self, stream, run):
        self.stream, self.run = stream, run

    def write(self, text):
        self.stream.write(text)
        self.run.add(text)
        return len(text)

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):   # isatty, encoding, fileno, …
        return getattr(self.stream, name)


@contextmanager
def capture(source):
    """Copy everything printed in the block into a new `logs` row (module docstring)."""
    run = Run(source)
    old = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = Tee(old[0], run), Tee(old[1], run)
    status = "ok"
    try:
        yield run
    except SystemExit as e:
        if e.code not in (0, None):
            status = "error"
            run.add(f"\nExit: {e.code}\n")
        raise
    except BaseException:
        status = "error"
        run.add("\n" + traceback.format_exc())
        raise
    finally:
        sys.stdout, sys.stderr = old
        run.save(status, finished=True)
        run.con.close()
