"""The past made again, for a request (storage/redo_requests.py): the request's own work, which calls nothing outside
the database. Stored replies and pages are read again by today's parsers (`extraction`), answers get
today's light analysis (`light`), and an approved `llm` request puts its marks in the queue. The redirects that a newer
parser finds are looked up by the tick afterwards (collection/redirects.py), some of them for money.

A request goes through its records in order of id and keeps the last one done, in the transaction that wrote them: one
that is stopped or killed goes on from there. The versions kept with the records say what is left, so asking twice does
nothing twice. A record that raises stays as it was, is counted, and holds up neither the others nor the next request.
The LLM analyses that a request brings wait until someone says yes (marks.waits). One request at a time,
under the tick's lock (storage/lock.py): two passes over the same page texts could wait for each other."""
import time
import traceback
from collections import Counter

from analysis import light
from collection import reading, replies
from storage import db
from storage import redo_requests as requests
from tasks import fetch_page

FREE = ("extraction", "light")          # these run while the pipeline is paused too
ERRORS = ("met an error", "not read")   # of a request's counts: records that raised, and stay as they were
BATCH = {"replies": 20, "pages": 10, "answers": 20}   # records per transaction


def _read_replies(con, rows, r, setup):
    return reading.read_again(con, rows, setup, r["id"])


def _read_pages(con, ids, r, setup):
    return sum((fetch_page.read_again(con, i, setup, r["id"]) for i in ids), Counter())


def _read_answers(con, ids, r, setup):
    before = setup.texts_read
    light.answers(con, ids, setup, request=r["id"])
    return Counter({"answers read": len(ids), "page texts read": setup.texts_read - before})


# Step: ({id: record} left of it, in order; what does a batch of the records; the step after it).
STEPS = {"replies": (lambda con, r, setup: {x["id"]: x for x in reading.stale(con, *requests.on_replies(r), r["last_id"])},
                     _read_replies, "pages"),
         "pages": (lambda con, r, setup: {i: i for i in fetch_page.stale(con, *requests.on_texts(r), r["last_id"])},
                   _read_pages, "redirects"),
         "answers": (lambda con, r, setup: {i: i for i in requests.light_due(con, r, setup.version, r["last_id"])},
                     _read_answers, None)}


def work(con, until=None, kinds=FREE, only=None):
    """Do the open requests' own work, oldest first, until `until` (a time.time(); None: to the end). kinds: of these.
    only: this one. Commits as it goes. Returns (a line per request it worked on, how many errors it met): a request that
    raises is left for the next time, and the others go on."""
    lines, errors, last = [], 0, (only or 1) - 1
    while (until is None or time.time() < until) and (r := requests.next_one(con, kinds, last)) and \
            only in (None, r["id"]):
        last, before = r["id"], Counter(r["counts"])
        try:
            run(con, r, until, con.commit)
        except db.TransactionLost:
            raise
        except Exception as e:
            con.rollback()   # raises if the connection is lost: that is nobody's error here
            con.execute("SELECT 1")
            traceback.print_exc()
            errors += 1
            lines.append(f"request {r['id']}: ERROR {type(e).__name__}: {str(e)[:200]}")
            continue
        counts = r["counts"] - before
        errors += sum(counts[k] for k in ERRORS)
        lines.append(f"request {r['id']}: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "nothing to do")
                     + (", more at the next tick" if r["step"] not in (None, "redirects") else ""))
    requests.close(con)
    return lines, errors


def _do(con, do, records, r, setup):
    """do() a batch; when it raises, each of its records by itself, and one that raises alone is left as it was."""
    try:
        with db.savepoint(con):
            return do(con, records, r, setup)
    except db.TransactionLost:
        raise
    except Exception:
        if len(records) == 1:
            traceback.print_exc()
            one = records[0]
            print(f"Request {r['id']}, {r['step']}: {one if isinstance(one, int) else one['id']} met an error and stays "
                  "as it was.")
            return Counter({"met an error": 1})
    return sum((_do(con, do, [x], r, setup) for x in records), Counter())


def run(con, r, until, commit):
    """One request's own work (work()); commit is called after each batch."""
    if r["step"] == "marks":
        requests.want(con, r)
        commit()
        return
    if r["step"] == "replies" and reading.remap_due(con):   # url_key()'s rules changed in a deploy
        reading.remap(con)
        commit()
    setup = light.load(con)
    while r["step"] in STEPS:
        left, do, after = STEPS[r["step"]]
        records, n = left(con, r, setup), BATCH[r["step"]]
        ids = list(records)
        commit()   # nothing is held between two batches
        for some in (ids[i:i + n] for i in range(0, len(ids), n)):
            if until is not None and time.time() >= until or not requests.is_open(con, r["id"]):
                return
            counts = _do(con, do, [records[i] for i in some], r, setup)
            requests.advance(con, r, some[-1], counts)
            commit()
        requests.done(con, r, step=after)
        commit()
    replies.end(con)
    commit()


def try_extraction(con, about):
    """What reading the past again would change (redo.py extraction --dry-run): it is read, and everything rolled back.
    Returns (the counts, the LLM analyses it would bring: redo_requests.waiting(), their estimated cost, the redirects it
    would have looked up: redo_requests.links())."""
    try:
        id_ = requests.ask(con, "dry run", "extraction", about, commit=False)
        r = requests.get(con, id_)
        run(con, r, None, lambda: None)
        numbers = requests.waiting(con, id_)
        return r["counts"], numbers, requests.estimate(con, numbers), requests.links(con, id_)
    finally:
        con.rollback()
