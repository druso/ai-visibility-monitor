"""From a stored reply to an answer: extraction (extraction/store.py), then its brand mentions and light analyses, in
one transaction. A reply waits as `received` until it is read; one that can't be becomes `unreadable`, with the reason,
and is never bought again. Calls nothing outside the database."""
import traceback
from collections import Counter

from analysis import light, mentions
from common.brands import load_brands
from extraction import Unreadable, parser_version, store
from storage import db

# A redirect still to be looked up (collection/redirects.py): the reply's answer waits for it.
WAITING = "EXISTS (SELECT 1 FROM reply_redirects x WHERE x.reply_id = r.id AND x.status = 'pending')"


def read(con, reply, brands):
    """Read one stored reply ({id, engine, provider}). Returns "read", "waiting" (for its redirects) or "unreadable".
    One that had been read before and can't be now keeps its earlier answer. The caller commits."""
    reply_id = reply["id"]
    try:
        with db.savepoint(con):
            answer_id = store.extract(con, reply_id, reply["engine"], reply["provider"], store.raw_reply(con, reply_id))
            if answer_id is None:
                return "waiting"
            mentions.mentions(con, [answer_id], brands)
            mentions.object_brands(con, [answer_id], brands)
            light.answer(con, answer_id)
    except Exception as e:   # a reply without an answer, or a parser that fails on it: the others go on
        if not isinstance(e, Unreadable):
            traceback.print_exc()
        why = str(e) if isinstance(e, Unreadable) else f"parse: {type(e).__name__}: {e}"[:2000]
        print(f"[{reply['provider']}] Reply {reply_id} can't be read: {why[:200]}. It is kept.")
        con.execute("UPDATE replies SET status = 'unreadable', error = ? WHERE id = ? AND answer_id IS NULL",
                    (why, reply_id))
        return "unreadable"
    return "read"


def read_received(con):
    """Read every reply that is stored and not read, except those whose redirects are still to be looked up. Commits
    per reply. Returns the counts."""
    rows = con.execute("SELECT r.id, r.engine, c.provider FROM replies r JOIN collections c ON c.id = r.collection_id "
                       f"WHERE r.status = 'received' AND NOT {WAITING} ORDER BY r.id").fetchall()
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
