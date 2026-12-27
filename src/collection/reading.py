"""From a stored reply to an answer: extraction (extraction/store.py), then its light analysis (analysis/light.py), in
one transaction. A reply waits as `received` until it is read; one the parser can't read becomes `unreadable`, with the
reason, and is never bought again. Any other error (a lock, a bug) says nothing about the reply: it
stays `received`, with the reason, and is read again at the next tick, until the provider's next collection opens. Calls
nothing outside the database."""
import traceback
from collections import Counter
from datetime import datetime, timezone

from analysis import light
from common import urls
from extraction import Unreadable, parser_version, store
from storage import db

# A redirect still to be looked up (collection/redirects.py): the reply's answer waits for it.
WAITING = "EXISTS (SELECT 1 FROM reply_redirects x WHERE x.reply_id = r.id AND x.status = 'pending')"


def read(con, reply, setup, last=False, request=None):
    """Read one stored reply ({id, engine, provider}; setup: light.load()). Returns "read", "waiting" (for its
    redirects), "unreadable", or "not read" after an error that isn't the reply's: it is read again later, or, when
    this is the `last` try, is unreadable too. One that had been read before keeps its earlier answer. request: the one
    it is read again for (redo_requests.id), or for the first time after it couldn't be read; without one, its answer is
    a new record, which the LLM analyses read (storage/marks.py). The caller commits. Raises db.TransactionLost, with
    nothing marked."""
    reply_id = reply["id"]
    try:
        with db.savepoint(con):
            answer_id = store.extract(con, reply_id, reply["engine"], reply["provider"], store.raw_reply(con, reply_id),
                                      request)
            if answer_id is None:
                con.execute("UPDATE replies SET error = NULL WHERE id = ? AND status = 'received'", (reply_id,))
                return "waiting"
            light.answers(con, [answer_id], setup, new=request is None, request=request)
        return "read"
    except db.TransactionLost:
        raise
    except Unreadable as e:
        if e.__cause__:   # the parser failed: where
            traceback.print_exc()
        state, why, unread = "unreadable", str(e), "answer_id IS NULL"
    except Exception as e:
        traceback.print_exc()
        state, why = "unreadable" if last else "not read", f"{type(e).__name__}: {e}"[:2000]
        unread = "status = 'received'"
    print(f"[{reply['provider']}] Reply {reply_id} {'not read yet' if state == 'not read' else 'can not be read'}: "
          f"{why[:200]}. It is kept.")
    con.execute(f"UPDATE replies SET status = ?, error = ? WHERE id = ? AND {unread}",
                ("received" if state == "not read" else state, why, reply_id))
    return state


def _stored(con, collection_ids=None):
    """The replies stored and not read yet, but those whose redirects are still to be looked up."""
    where = "" if collection_ids is None else f"AND r.collection_id IN ({','.join('?' * len(collection_ids))}) "
    return con.execute("SELECT r.id, r.engine, c.provider FROM replies r JOIN collections c ON c.id = r.collection_id "
                       f"WHERE r.status = 'received' AND NOT {WAITING} {where}ORDER BY r.id",
                       collection_ids or []).fetchall()


def read_last(con, collection_ids):
    """The last try for what these collections have stored and not read. The caller commits."""
    rows = _stored(con, collection_ids)
    setup = light.load(con) if rows else None
    for r in rows:
        read(con, r, setup, last=True)


def not_read(con):
    """How many stored replies the last try to read met an error on (read())."""
    return con.execute("SELECT COUNT(*) FROM replies WHERE status = 'received' AND error IS NOT NULL").fetchone()[0]


def read_received(con):
    """Read every reply that is stored and not read, except those whose redirects are still to be looked up. Commits
    per reply. Returns the counts."""
    rows = _stored(con)
    counts, setup = Counter(), light.load(con) if rows else None
    for r in rows:
        counts[read(con, r, setup)] += 1
        con.commit()
    con.commit()
    return counts


def _content(con, answer_id):
    """(text, {(page id, role)}) of an answer."""
    return (con.execute("SELECT answer_md FROM answers WHERE id = ?", (answer_id,)).fetchone()[0],
            {tuple(r) for r in con.execute("SELECT page_id, role FROM sources WHERE answer_id = ?", (answer_id,))})


def stale(con, where, params, after=0):
    """The stored replies that another parser version read, or that couldn't be read ({id, engine, provider, answer_id}),
    with an id above `after`. where, params: which of them, on replies r and collections c."""
    rows = con.execute(
        "SELECT r.id, r.engine, r.answer_id, c.provider, a.parser_version FROM replies r "
        "JOIN collections c ON c.id = r.collection_id LEFT JOIN answers a ON a.id = r.answer_id "
        f"WHERE r.status IN ('read', 'unreadable') AND r.id > ? AND {where} ORDER BY r.id", [after, *params]).fetchall()
    return [r for r in rows if r["parser_version"] != parser_version(r["provider"], r["engine"])]


def read_again(con, replies, setup, request):
    """Read these stored replies (stale()) again for a request: each gets a new answer beside the earlier one, which stays
    and no longer counts. The caller commits. Returns the counts, with what differs from the earlier answers."""
    counts = Counter()
    for r in replies:
        state = read(con, r, setup, request=request)
        counts["kept their answer (not readable any more)" if state == "unreadable" and r["answer_id"] else state] += 1
        if state == "read" and r["answer_id"]:
            now_counts = con.execute("SELECT answer_id FROM replies WHERE id = ?", (r["id"],)).fetchone()[0]
            (text, pages), (new_text, new_pages) = _content(con, r["answer_id"]), _content(con, now_counts)
            counts["texts changed"] += text != new_text
            counts["sources added"] += len(new_pages - pages)
            counts["sources removed"] += len(pages - new_pages)
    return +counts   # without the zeros


# ---- The pages' keys -----------------------------------------------------------------------------------------------

def remap_due(con):
    """Whether the pages' keys were last made with other rules of url_key() (common/urls.py, VERSION)."""
    row = con.execute("SELECT version FROM scheduler_state WHERE task = 'urls'").fetchone()
    return not row or row[0] != str(urls.VERSION)


def remap(con):
    """Bring the pages' keys to url_key()'s current rules (extraction/store.remap_pages()): of two addresses that are
    one page now, the citations without a text take the other's. The caller commits. Returns the counts."""
    counts = store.remap_pages(con)
    if counts["pages merged"]:
        setup = light.load(con)
        for (page_id,) in con.execute("SELECT DISTINCT alias_of FROM pages WHERE alias_of IS NOT NULL").fetchall():
            light.page(con, page_id, setup)
    con.execute("INSERT INTO scheduler_state (task, last_started, version) VALUES ('urls', ?, ?) "
                "ON CONFLICT (task) DO UPDATE SET last_started = excluded.last_started, version = excluded.version",
                (datetime.now(timezone.utc).isoformat(timespec="seconds"), str(urls.VERSION)))
    return counts
