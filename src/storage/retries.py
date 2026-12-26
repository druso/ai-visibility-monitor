"""Trying failed work again, by hand (llm_analysis.py --retry, a backfill, the Pipeline page): failed queue jobs,
pages whose automatic retries are used up and failed replies. Only queues: the tick does the work. A requeued job keeps
its row, with its attempts starting over, and its last_error, so a rejected reply's reason reaches the next attempt
(tasks/llm.py). Results are replaced when a new reply is stored."""
from datetime import datetime, timezone

import config
from storage import config_tables, schedule

ITEM_TASKS = {"answer": "analyse_answer", "page": "analyse_page"}   # the LLM tasks, by the item they analyse
# The answer part of an answer job's key: what the prompt gets of the answer besides its question and engine. md5() is
# Postgres's; storage.db registers it on SQLite.
ANSWER_HASH = "substr(md5(coalesce(a.answer_md, '')), 1, 16)"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _marks(values):
    return ",".join("?" * len(values)) or "NULL"


def llm_jobs(con, statuses=("failed",)):
    """The LLM jobs in these statuses that can run again: of their analysis's current version, on an item that is
    still what their key names (an answer that counts, the page's current text). A job of an older version, answer or
    page text is left to the sweep and to a backfill. Oldest change first: {id, task, analysis, item, key, status,
    attempts, reason, at}."""
    current = {(r["name"], r["version"]) for r in
               con.execute("SELECT name, version FROM analyses WHERE is_current = 1")}
    tasks = list(ITEM_TASKS.values())
    jobs = [j for j in con.execute(f"SELECT * FROM jobs WHERE task IN ({_marks(tasks)}) "
                                   f"AND status IN ({_marks(statuses)}) ORDER BY updated_at, id", (*tasks, *statuses))
            if (j["item_key"].split(":")[0], j["version"]) in current]
    answers = [int(j["item_key"].split(":")[1]) for j in jobs if j["task"] == ITEM_TASKS["answer"]]
    hashes = {r[0]: r[1] for r in con.execute(
        f"SELECT a.answer_id, {ANSWER_HASH} FROM current_answers a WHERE a.answer_id IN ({_marks(answers)})", answers)}
    texts = [int(j["item_key"].split(":")[2]) for j in jobs if j["task"] == ITEM_TASKS["page"]]
    urls = {r[0]: r[1] for r in con.execute(
        "SELECT v.id, p.url FROM page_texts v JOIN pages p ON p.current_text_id = v.id "
        f"WHERE p.alias_of IS NULL AND v.id IN ({_marks(texts)})", texts)}
    out = []
    for j in jobs:
        analysis, item_id, rest = j["item_key"].split(":", 2)
        if j["task"] == ITEM_TASKS["answer"]:
            item = f"answer {item_id}" if hashes.get(int(item_id)) == rest else None
        else:
            item = urls.get(int(rest))
        if item:
            out.append({"id": j["id"], "task": j["task"], "analysis": analysis, "item": item, "key": j["item_key"],
                        "status": j["status"], "attempts": j["attempts"], "reason": j["last_error"],
                        "at": j["updated_at"]})
    return out


def failed_jobs(con):
    """llm_jobs() that failed, and the page fetches that crashed out of their attempts and whose page still waits on
    them (no newer job for the same key; analysis None)."""
    rows = con.execute(
        "SELECT j.*, p.url, p.status AS page_status, p.next_fetch, p.id AS page_id FROM jobs j "
        "JOIN pages p ON j.item_key LIKE CAST(p.id AS TEXT) || ':%' "
        "WHERE j.task = 'fetch_page' AND j.status = 'failed' AND p.alias_of IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM jobs x WHERE x.task = j.task AND x.item_key = j.item_key AND x.id > j.id) "
        "ORDER BY j.updated_at, j.id").fetchall()
    due = {j["page_id"]: j["next_fetch"] or ("new" if j["page_status"] is None else None) for j in rows}
    fetches = [{"id": j["id"], "task": j["task"], "analysis": None, "item": j["url"], "key": j["item_key"],
                "status": j["status"], "attempts": j["attempts"], "reason": j["last_error"], "at": j["updated_at"]}
               for j in rows
               if j["item_key"] == f"{j['page_id']}:{due[j['page_id']]}"]
    return llm_jobs(con) + fetches


def requeue(con, ids):
    """Queue failed, done or skipped jobs again, their attempts starting over. The caller commits. Returns the ids
    queued (a job in any other status is left alone)."""
    out = []
    for i in ids:
        if con.execute("UPDATE jobs SET status = 'queued', attempts = 0, run_after = NULL, locked_until = NULL, "
                       "updated_at = ? WHERE id = ? AND status IN ('failed', 'done', 'skipped')",
                       (_now(), int(i))).rowcount:
            out.append(int(i))
    return out


def retry_jobs(con, editor, ids):
    """requeue() by hand, each job logged in config_changes. Commits. Returns how many were queued."""
    before = {r["id"]: r for r in con.execute(f"SELECT * FROM jobs WHERE id IN ({_marks(ids)})",
                                              [int(i) for i in ids])}
    done = requeue(con, ids)
    for i in done:
        j = before[i]
        config_tables.log(con, editor, "jobs", f"{j['task']}:{j['item_key']}",
                          {"status": j["status"], "attempts": j["attempts"], "error": j["last_error"]},
                          {"status": "queued"})
    con.commit()
    return len(done)


# Failed or blocked, and not due again: SCRAPER["retry_after_days"] is used up.
EXHAUSTED = "p.status IN ('failed', 'blocked') AND p.next_fetch IS NULL AND p.alias_of IS NULL"


def exhausted_pages(con):
    """The pages of the scrape list whose automatic retries are used up: {id, url, status, attempts, reason, at}."""
    cited = ("EXISTS (SELECT 1 FROM sources s JOIN pages a ON a.id = s.page_id "
             "JOIN current_answers c ON c.answer_id = s.answer_id "
             "WHERE COALESCE(a.alias_of, a.id) = p.id AND s.role = 'cited' AND c.collected_on >= ?)")
    return [dict(r) for r in con.execute(
        "SELECT p.id, p.url, p.status, p.attempts, p.last_error AS reason, p.last_fetched AS at FROM pages p "
        f"WHERE {EXHAUSTED} AND {cited} ORDER BY p.last_fetched, p.id", (config.SCRAPER["since"],))]


def retry_pages(con, editor, ids):
    """Make pages whose automatic retries are used up due again, by hand: one more fetch each (the attempts are kept,
    so a failure doesn't start the retries over). Logged in config_changes. Commits. Returns how many."""
    n, due = 0, _now()
    for i in ids:
        row = con.execute(f"SELECT p.url, p.status, p.attempts FROM pages p WHERE p.id = ? AND {EXHAUSTED}",
                          (int(i),)).fetchone()
        if not row:
            continue
        con.execute("UPDATE pages SET next_fetch = ? WHERE id = ?", (due, int(i)))
        config_tables.log(con, editor, "pages", row["url"], {"status": row["status"], "attempts": row["attempts"]},
                          {"next_fetch": due})
        n += 1
    con.commit()
    return n


def failed_replies(con):
    """The failed replies of each provider's latest collection: {id, provider, collection (its time), engine, prompt,
    attempts, reason, at}. An older collection buys nothing more: an answer bought today would be dated then."""
    return [{**dict(r), "collection": schedule.minute(r["collection"])} for r in con.execute(
        "SELECT r.id, c.provider, c.due_at AS collection, r.engine, p.text AS prompt, r.attempts, "
        "r.error AS reason, r.submitted_at AS at FROM replies r JOIN collections c ON c.id = r.collection_id "
        "JOIN prompts p ON p.id = r.prompt_id WHERE r.status = 'failed' "
        "AND c.id IN (SELECT MAX(id) FROM collections GROUP BY provider) ORDER BY c.provider, r.id")]


def retry_replies(con, editor, ids):
    """Queue failed replies again, their attempts starting over: the next tick sends them. Refuses all of them
    (ConfigError) when one is of a collection that isn't its provider's latest. Its collection stays ended, and the new
    answer joins its figures; if the next one opens meanwhile, it isn't sent (replies.fail_unsent()). Logged in
    config_changes. Commits. Returns how many."""
    rows = con.execute(
        "SELECT r.id, r.attempts, r.error, c.id AS collection_id, c.provider, c.due_at, "
        "(SELECT MAX(x.id) FROM collections x WHERE x.provider = c.provider) AS latest FROM replies r "
        "JOIN collections c ON c.id = r.collection_id "
        f"WHERE r.status = 'failed' AND r.id IN ({_marks(ids)})", [int(i) for i in ids]).fetchall()
    if old := next((r for r in rows if r["collection_id"] != r["latest"]), None):
        raise config_tables.ConfigError(
            f"Reply {old['id']} is of the {old['provider']} collection of {schedule.minute(old['due_at'])}, and a "
            "later one has started: an answer bought now would be dated then. Nothing was queued.")
    n = 0
    for r in rows:
        if not con.execute("UPDATE replies SET status = 'queued', attempts = 0 WHERE id = ? AND status = 'failed'",
                           (r["id"],)).rowcount:
            continue   # someone else queued it since it was read above
        n += 1
        config_tables.log(con, editor, "replies", r["id"], {"status": "failed", "attempts": r["attempts"],
                                                            "error": r["error"]}, {"status": "queued"})
    con.commit()
    return n
