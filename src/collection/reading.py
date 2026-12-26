"""From a stored reply to an answer: extraction (extraction/store.py), then its brand mentions and light analyses, in
one transaction. A reply waits as `received` until it is read; one the parser can't read becomes `unreadable`, with the
reason, and is never bought again. Any other error (a lock, a brand deleted meanwhile) says nothing about the reply: it
stays `received`, with the reason, and is read again at the next tick, until the provider's next collection opens. Calls
nothing outside the database."""
import traceback
from collections import Counter

from analysis import light, mentions
from common.brands import load_brands
from extraction import Unreadable, parser_version, store
from storage import db

# A redirect still to be looked up (collection/redirects.py): the reply's answer waits for it.
WAITING = "EXISTS (SELECT 1 FROM reply_redirects x WHERE x.reply_id = r.id AND x.status = 'pending')"


def read(con, reply, brands, last=False):
    """Read one stored reply ({id, engine, provider}). Returns "read", "waiting" (for its redirects), "unreadable", or
    "not read" after an error that isn't the reply's: it is read again later, or, when this is the `last` try, is
    unreadable too. One that had been read before keeps its earlier answer. The caller commits. Raises
    db.TransactionLost, with nothing marked."""
    reply_id = reply["id"]
    try:
        with db.savepoint(con):
            answer_id = store.extract(con, reply_id, reply["engine"], reply["provider"], store.raw_reply(con, reply_id))
            if answer_id is None:
                con.execute("UPDATE replies SET error = NULL WHERE id = ? AND status = 'received'", (reply_id,))
                return "waiting"
            mentions.mentions(con, [answer_id], brands)
            mentions.object_brands(con, [answer_id], brands)
            light.answer(con, answer_id)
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
    brands = load_brands(con) if rows else None
    for r in rows:
        read(con, r, brands, last=True)


def not_read(con):
    """How many stored replies the last try to read met an error on (read())."""
    return con.execute("SELECT COUNT(*) FROM replies WHERE status = 'received' AND error IS NOT NULL").fetchone()[0]


def read_received(con):
    """Read every reply that is stored and not read, except those whose redirects are still to be looked up. Commits
    per reply. Returns the counts."""
    rows = _stored(con)
    counts, brands = Counter(), load_brands(con) if rows else None
    for r in rows:
        counts[read(con, r, brands)] += 1
        con.commit()
    con.commit()
    return counts


def _content(con, answer_id):
    """(text, {(page id, role)}) of an answer."""
    return (con.execute("SELECT answer_md FROM answers WHERE id = ?", (answer_id,)).fetchone()[0],
            {tuple(r) for r in con.execute("SELECT page_id, role FROM sources WHERE answer_id = ?", (answer_id,))})


def read_again(con, everything=False, dry_run=False):
    """Read the stored replies again: those another parser version read, and the unreadable ones; every one with
    `everything`. Each gives a new answer beside the earlier one, which stays and no longer counts. By hand only
    (rebuild.py extract): the LLM analyses then read the new answers. dry_run rolls everything back. Returns the
    counts, with what differs from the earlier answers."""
    rows = con.execute(
        "SELECT r.id, r.engine, r.answer_id, c.provider, a.parser_version FROM replies r "
        "JOIN collections c ON c.id = r.collection_id LEFT JOIN answers a ON a.id = r.answer_id "
        "WHERE r.raw_json IS NOT NULL ORDER BY r.id").fetchall()
    todo = [r for r in rows if everything or r["parser_version"] != parser_version(r["provider"], r["engine"])]
    counts, brands = Counter(), load_brands(con)
    for i, r in enumerate(todo, 1):
        state = read(con, r, brands)
        counts[state] += 1
        if state == "read" and r["answer_id"]:
            now_counts = con.execute("SELECT answer_id FROM replies WHERE id = ?", (r["id"],)).fetchone()[0]
            (text, pages), (new_text, new_pages) = _content(con, r["answer_id"]), _content(con, now_counts)
            counts["texts changed"] += text != new_text
            counts["sources added"] += len(new_pages - pages)
            counts["sources removed"] += len(pages - new_pages)
        if not dry_run and i % 200 == 0:
            con.commit()
    con.rollback() if dry_run else con.commit()
    return +counts   # without the zeros
