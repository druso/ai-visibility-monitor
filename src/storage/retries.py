"""What failed for good, and trying it again: one list (failed()) and one function (again()), for the Pipeline page and
`python src/redo.py failed`. Nothing here is tried again by itself any more, and again() only queues: the ticks do the
work. docs/llm_analysis.md, "What failed"."""
from collections import Counter

import config
from storage import config_tables, marks, redo_requests, schedule, spend

# What a line of the list is, and what trying it again does.
KINDS = {"reply": "asks the provider again", "links": "looks up the redirects again, then reads the reply again",
         "page": "one more fetch", "fetch": "one more fetch", "analysis": "one more LLM analysis"}
LATEST = "(SELECT MAX(id) FROM collections GROUP BY provider)"
# Failed or blocked, and not due again: SCRAPER["retry_after_days"] is used up.
EXHAUSTED = "p.status IN ('failed', 'blocked') AND p.next_fetch IS NULL AND p.alias_of IS NULL"
LOST = "x.status IN ('failed', 'given_up')"   # a redirect that found no page and is looked up no more


def _in(values):
    return ",".join("?" * len(values)) or "NULL"


# ---- The list --------------------------------------------------------------------------------------------------------

def failed(con):
    """Everything a person can have tried again, as plain values: {what: of KINDS, id, item: what it is about, reason,
    at: when it failed, attempts, cost: what trying it again costs, None when unknown, unit, price: the cost in words}."""
    return [*_replies(con), *_links(con), *_pages(con), *_fetches(con), *_analyses(con)]


def _row(what, r, item, cost, unit="USD", words=""):
    text = "unknown" if cost is None else words + (redo_requests.money(cost) if unit == "USD" else f"{cost:g} {unit}")
    return {"what": what, "id": r["id"], "item": item, "reason": r["reason"], "at": r["at"], "attempts": r["attempts"],
            "cost": cost, "unit": unit, "price": text}


def _replies(con):
    """The failed replies of each provider's latest collection. An older collection buys nothing more: an answer bought
    today would be dated then."""
    return [_row("reply", r, f"{r['provider']}, {schedule.minute(r['due_at'])}, {r['engine']}: {r['text']}",
                 config.PROVIDER_PRICES[r["provider"]].get(r["engine"]), spend.unit(r["provider"]))
            for r in con.execute(
                "SELECT r.id, c.provider, c.due_at, r.engine, p.text, r.attempts, r.error AS reason, "
                "r.submitted_at AS at FROM replies r JOIN collections c ON c.id = r.collection_id "
                "JOIN prompts p ON p.id = r.prompt_id "
                f"WHERE r.status = 'failed' AND c.id IN {LATEST} ORDER BY c.provider, r.id")]


def _links(con):
    """The replies of any collection that were read without some of their redirects; none while the settings forbid
    looking them up."""
    if config.REDIRECTS["obey_robots"]:
        return []
    return [_row("links", r, f"{r['n']} link{'' if r['n'] == 1 else 's'} of {r['engine']}'s reply {r['id']} of "
                 f"{r['due_at'][:10]}: {r['text']}", redo_requests.links_cost(r["n"]), words="up to ")
            for r in con.execute(
                "SELECT r.id, r.engine, c.due_at, p.text, COUNT(*) AS n, MAX(x.attempts) AS attempts, "
                "MAX(x.error) AS reason, MAX(x.checked_at) AS at FROM reply_redirects x JOIN replies r ON r.id = x.reply_id "
                "JOIN collections c ON c.id = r.collection_id JOIN prompts p ON p.id = r.prompt_id "
                f"WHERE {LOST} AND r.status IN ('read', 'unreadable') "
                "GROUP BY r.id, r.engine, c.due_at, p.text ORDER BY r.id")]


def _pages(con):
    """The pages of the scrape list whose automatic retries are used up."""
    cited = ("EXISTS (SELECT 1 FROM sources s JOIN pages a ON a.id = s.page_id "
             "JOIN current_answers c ON c.answer_id = s.answer_id "
             "WHERE COALESCE(a.alias_of, a.id) = p.id AND s.role = 'cited' AND c.collected_on >= ?)")
    return [_row("page", r, r["url"], config.PROVIDER_PRICES["oxylabs"]["page_js"], words="up to ") for r in con.execute(
        "SELECT p.id, p.url, p.attempts, COALESCE(p.last_error, p.status) AS reason, p.last_fetched AS at FROM pages p "
        f"WHERE {EXHAUSTED} AND {cited} ORDER BY p.last_fetched, p.id", (config.SCRAPER["since"],))]


def _fetches(con):
    """The page fetches that crashed out of their attempts and whose page still waits on them (no newer job for the same
    key)."""
    rows = con.execute(
        "SELECT j.id, j.item_key, j.attempts, j.last_error AS reason, j.updated_at AS at, p.url, "
        "p.status AS page_status, p.next_fetch, p.id AS page_id FROM jobs j "
        "JOIN pages p ON j.item_key LIKE CAST(p.id AS TEXT) || ':%' "
        "WHERE j.task = 'fetch_page' AND j.status = 'failed' AND p.alias_of IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM jobs x WHERE x.task = j.task AND x.item_key = j.item_key AND x.id > j.id) "
        "ORDER BY j.updated_at, j.id").fetchall()
    due = {j["page_id"]: j["next_fetch"] or ("new" if j["page_status"] is None else None) for j in rows}
    return [_row("fetch", j, j["url"], config.PROVIDER_PRICES["oxylabs"]["page_js"], words="up to ") for j in rows
            if j["item_key"] == f"{j['page_id']}:{due[j['page_id']]}"]


def _analyses(con):
    """The LLM jobs that failed, of a mark still needed, in the version it wants. A job of another version is over: its
    output, if any, is kept."""
    rows = con.execute(
        "SELECT j.id, m.analysis, m.wanted_version, COALESCE(p.url, 'answer ' || m.answer_id) AS item, j.attempts, "
        "j.last_error AS reason, j.updated_at AS at, CASE WHEN m.answer_id IS NULL THEN 'page' ELSE 'answer' END "
        "AS item_type FROM mark_states m JOIN jobs j ON j.id = m.job_id LEFT JOIN page_texts v ON v.id = m.text_id "
        "LEFT JOIN pages p ON p.id = v.page_id WHERE m.needed = 1 AND j.status = 'failed' "
        "ORDER BY j.updated_at, j.id").fetchall()
    one = {k: redo_requests.estimate(con, {k: 1}) for k in {(r["analysis"], r["wanted_version"], r["item_type"])
                                                            for r in rows}}
    return [_row("analysis", r, f"{r['analysis']}: {r['item']}", cost, words="about " if roughly else "")
            for r in rows for cost, roughly in [one[(r["analysis"], r["wanted_version"], r["item_type"])]]]


def total(rows):
    """What trying these again costs, in words: 'up to $1.20 and 3 credits', 'unknown'."""
    if any(r["cost"] is None for r in rows):
        return "unknown"
    by_unit = Counter()
    for r in rows:
        by_unit[r["unit"]] += r["cost"]
    return "up to " + (" and ".join(redo_requests.money(v) if unit == "USD" else f"{v:g} {unit}"
                                    for unit, v in sorted(by_unit.items(), reverse=True)) or "$0.00")


# ---- Again -----------------------------------------------------------------------------------------------------------

def again(con, editor, picked):
    """Have these lines of failed() tried again, [(what, id)], their attempts starting over; a line that isn't on the
    list any more is left alone. Refuses all of them (ConfigError) when one is a reply of a collection that isn't its
    provider's latest. Each is logged. Commits. Returns {what: how many}.

    A reply joins its collection's figures as a new record; if the next collection opens first, it isn't sent
    (replies.fail_unsent()). Links are looked up for a request of their own: the reply is read again once they are, by the
    same parser, and the LLM analyses that this brings wait for a yes. A page gets one more fetch, its attempts kept, so
    a failure doesn't start the retries over. A job keeps its row and its last error, so the reason a reply was rejected
    for reaches the next attempt (tasks/llm.py)."""
    picked = {(what, int(id_)) for what, id_ in picked}
    _refuse_older(con, [id_ for what, id_ in picked if what == "reply"])
    rows = [r for r in failed(con) if (r["what"], r["id"]) in picked]
    ids = {what: [r["id"] for r in rows if r["what"] == what] for what in KINDS}
    done = Counter(reply=_replies_again(con, editor, ids["reply"]), links=_links_again(con, editor, ids["links"]),
                   page=_pages_again(con, editor, ids["page"]), fetch=_jobs_again(con, editor, ids["fetch"]),
                   analysis=_jobs_again(con, editor, ids["analysis"]))
    con.commit()
    return dict(+done)


def again_as_shown(con, editor, shown, everything=False):
    """again() for the lines of failed() that a person chose, as they saw them; everything: they chose the whole list.
    Refuses (ConfigError) when one is no longer on it, when a whole list isn't the same any more, or when one costs more
    now, so that nothing is queued that nobody saw."""
    now, chosen = {(r["what"], r["id"]): r for r in failed(con)}, {(r["what"], r["id"]): r for r in shown}
    if chosen.keys() - now.keys() or everything and now.keys() != chosen.keys():
        raise config_tables.ConfigError("what failed has changed since the list was shown: look at it again. Nothing was "
                                        "queued")
    if any(redo_requests.dearer(r["cost"], now[k]["cost"]) for k, r in chosen.items()):
        raise config_tables.ConfigError(f"trying these again costs {total([now[k] for k in chosen])} now, not "
                                        f"{total(shown)}: look at it again. Nothing was queued")
    return again(con, editor, chosen)


def _refuse_older(con, ids):
    old = con.execute(f"SELECT r.id, c.provider, c.due_at FROM replies r JOIN collections c ON c.id = r.collection_id "
                      f"WHERE r.id IN ({_in(ids)}) AND r.status = 'failed' AND c.id NOT IN {LATEST} ORDER BY r.id",
                      ids).fetchone()
    if old:
        raise config_tables.ConfigError(
            f"reply {old['id']} is of the {old['provider']} collection of {schedule.minute(old['due_at'])}, and a later "
            "one has started: an answer bought now would be dated then. Nothing was queued")


def _replies_again(con, editor, ids):
    n = 0
    for i in ids:
        r = con.execute("SELECT attempts, error FROM replies WHERE id = ?", (i,)).fetchone()
        if not con.execute("UPDATE replies SET status = 'queued', attempts = 0 WHERE id = ? AND status = 'failed' "
                           f"AND collection_id IN {LATEST}", (i,)).rowcount:
            continue   # someone else queued it since the list was read
        n += 1
        config_tables.log(con, editor, "replies", i, {"status": "failed", "attempts": r["attempts"],
                                                      "error": r["error"]}, {"status": "queued"})
    return n


def _links_again(con, editor, ids):
    if not ids:
        return 0
    request = redo_requests.ask(con, editor, "extraction", redo_requests.scope(), commit=False, step="redirects")
    links = [con.execute("UPDATE reply_redirects AS x SET status = 'pending', attempts = 0, request_id = ? "
                         f"WHERE x.reply_id = ? AND {LOST}", (request, i)).rowcount for i in ids]
    redo_requests.advance(con, redo_requests.get(con, request), 0, {"links tried again": sum(links)})
    return sum(n > 0 for n in links)


def _pages_again(con, editor, ids):
    n, due = 0, config_tables.now()
    for i in ids:
        r = con.execute("SELECT url, status, attempts FROM pages WHERE id = ?", (i,)).fetchone()
        if con.execute(f"UPDATE pages AS p SET next_fetch = ? WHERE p.id = ? AND {EXHAUSTED}", (due, i)).rowcount:
            n += 1
            config_tables.log(con, editor, "pages", r["url"], {"status": r["status"], "attempts": r["attempts"]},
                              {"next_fetch": due})
    return n


def _jobs_again(con, editor, ids):
    before = {r["id"]: r for r in con.execute(f"SELECT * FROM jobs WHERE id IN ({_in(ids)})", ids)}
    done = marks.requeue(con, ids, ("failed",))
    for i in done:
        j = before[i]
        config_tables.log(con, editor, "jobs", f"{j['task']}:{j['item_key']}",
                          {"status": j["status"], "attempts": j["attempts"], "error": j["last_error"]},
                          {"status": "queued"})
    return len(done)
