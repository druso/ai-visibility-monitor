"""Requests about the past (table redo_requests): the only way a past record is made again. Three kinds: `extraction`
(stored replies and pages read again by today's parsers), `light` (today's rules, brands and labels) and `llm` (a version
wanted for past records, and what is missing, failed or out of step made again).

Here is what the app and the commands share: asking (ask()), what a request would do (light_preview(), llm_preview()),
yes and no to the LLM work it brings (approve(), decline()), and how far each is (status()). Its own work is done by
src/past.py, in the tick or at once by src/redo.py. docs/llm_analysis.md, "Asking for the past again"."""
import json
from collections import Counter, defaultdict
from datetime import date

import config
from llm import definitions
from storage import config_tables, db, false_matches, marks, spend
from storage.config_tables import ConfigError

KINDS = {"extraction": "Replies and pages read again", "light": "Light analysis", "llm": "LLM analysis"}
FIRST = {"extraction": "replies", "light": "answers", "llm": "marks"}   # the first step of its own work
REASONS = ("never analysed", "earlier version", "failed", "out of step")
WAITS = "waiting for OK"   # mark_states.state
NOT_SHOWN = object()       # of a cost to agree to: nobody was shown one
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
          "December")


def _in(ids):
    return ",".join("?" * len(ids)) or "NULL"


def _request(row):
    """A row, its JSON read."""
    return {**{k: row[k] for k in row.keys()}, "prompts": json.loads(row["prompts"]) if row["prompts"] else None,
            "counts": Counter(json.loads(row["counts"] or "{}"))}


def get(con, request_id):
    row = con.execute("SELECT * FROM redo_requests WHERE id = ?", (int(request_id),)).fetchone()
    if not row:
        raise ConfigError(f"there is no request {request_id}")
    return _request(row)


# ---- Which records --------------------------------------------------------------------------------------------------

def scope(date_from=None, date_to=None, prompts=None):
    """The records a request is about, by the day and the prompt of their answers. Raises ConfigError."""
    for day in (date_from, date_to):
        try:
            if day is not None and date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError:
            raise ConfigError(f"{day!r} is not a day (YYYY-MM-DD)") from None
    if date_from and date_to and date_from > date_to:
        raise ConfigError(f"{date_from} is after {date_to}")
    if prompts is not None and not prompts:
        raise ConfigError("no prompt is chosen")
    return {"date_from": date_from, "date_to": date_to, "prompts": None if prompts is None else sorted(set(prompts))}


def _where(about, day, prompt):
    """(SQL, params) of a scope, given the columns of an answer's day and prompt."""
    parts = [(f"{day} >= ?", [about["date_from"]]) if about["date_from"] else None,
             (f"{day} <= ?", [about["date_to"]]) if about["date_to"] else None,
             (f"{prompt} IN ({_in(about['prompts'])})", about["prompts"]) if about["prompts"] is not None else None]
    parts = [p for p in parts if p]
    return " AND ".join(sql for sql, _ in parts) or "1 = 1", [x for _, params in parts for x in params]


def on_answers(about):
    """scope() on current_answers a."""
    return _where(about, "a.collected_on", "a.prompt_id")


def on_replies(about):
    """scope() on replies r and collections c."""
    return _where(about, "substr(c.due_at, 1, 10)", "r.prompt_id")


def on_texts(about):
    """scope() on page_texts v: those the answers were read with; every one when nothing narrows it."""
    where, params = on_answers(about)
    if not params:
        return "1 = 1", []
    return ("v.id IN (SELECT l.text_id FROM source_light l JOIN sources s ON s.id = l.source_id "
            f"JOIN current_answers a ON a.answer_id = s.answer_id WHERE {where})", params)


# ---- What a light request does ---------------------------------------------------------------------------------------

def light_due(con, about, version, after=0):
    """The answers of a scope read with another light version than this one, above the id `after`."""
    where, params = on_answers(about)
    return [r[0] for r in con.execute(
        "SELECT a.answer_id FROM current_answers a JOIN answer_light l ON l.answer_id = a.answer_id "
        f"WHERE l.light_version <> ? AND a.answer_id > ? AND {where} ORDER BY a.answer_id", [version, after, *params])]


def light_preview(con, about, version):
    """What a light request would make again with this version (today's): {'answers', 'texts': the page texts they were
    read with, of another version too, which other answers may share, 'settings': the changed settings they predate}."""
    where, params = on_answers(about)
    due = f"l.light_version <> ? AND {where}"
    answers, texts = (con.execute(sql, [*more, version, *params]).fetchone()[0] for sql, more in (
        (f"SELECT COUNT(*) FROM current_answers a JOIN answer_light l ON l.answer_id = a.answer_id WHERE {due}", []),
        ("SELECT COUNT(*) FROM text_light t WHERE t.light_version <> ? AND t.text_id IN (SELECT k.text_id "
         "FROM current_answers a JOIN answer_light l ON l.answer_id = a.answer_id JOIN sources s "
         f"ON s.answer_id = a.answer_id JOIN source_light k ON k.source_id = s.id WHERE {due})", [version])))
    was = con.execute("SELECT v.rules, v.config FROM light_versions v WHERE v.version IN (SELECT l.light_version "
                      f"FROM current_answers a JOIN answer_light l ON l.answer_id = a.answer_id WHERE {due})",
                      [version, *params]).fetchall()
    return {"answers": answers, "texts": texts, "settings": changed_settings(con, was)}


def changed_settings(con, versions):
    """The settings that differ between today and these light versions ({rules, config}), each once: ['brand Ashby
    Botanic Park', 'label guide.example', …]."""
    today, out = _settings(config_tables.light_settings(*config_tables.light_tables(con))), set()
    for v in versions:
        then = _settings(v["config"]) if v["config"] else {}
        out |= {_name(k, then.get(k) or today.get(k)) for k in then.keys() | today.keys() if then.get(k) != today.get(k)}
    return sorted(out)


def _settings(text):
    """{(what, key): the setting} of config_tables.light_settings()."""
    d = json.loads(text)
    return {**{("brand", b[0]): b for b in d["brands"]}, **{("label", x[0]): x for x in d["labels"]},
            **{("site type", t): [t, role] for t, role in d["types"].items()},
            **{("page words", k): [k, words] for k, words in d["words"].items()}}


def _name(key, setting):
    return f"{key[0]} {setting[1] if key[0] == 'brand' else setting[0]}"


# ---- What an LLM request does ----------------------------------------------------------------------------------------

def llm_due(con, analysis, version, about):
    """The past records that an `llm` request wants in this version: those its trigger selects, among the answers of the
    scope (default prompts: those the analysis is switched on for) and the texts they cite. [{item_type, item,
    collection_id, mark_id (None: it has no mark), job_id, reason}], reason one of REASONS, or None where there is
    nothing to pay for: this version's output is in step, it is under way, or a new collection asked for it already."""
    where, params = on_answers(about)
    if about["prompts"] is None:
        where += " AND EXISTS (SELECT 1 FROM prompt_analyses p WHERE p.prompt_id = a.prompt_id AND p.analysis = ?)"
        params = [*params, analysis]
    items = {("answer", r[0]): r[1] for r in con.execute(
        f"SELECT a.answer_id, a.collection_id FROM current_answers a WHERE a.has_answer = 1 AND {where}", params)}
    items |= {("page", r[0]): r[1] for r in con.execute(
        "SELECT l.text_id, MAX(a.collection_id) FROM current_answers a JOIN sources s ON s.answer_id = a.answer_id "
        f"JOIN source_light l ON l.source_id = s.id WHERE s.role = 'cited' AND l.text_id IS NOT NULL AND {where} "
        "GROUP BY l.text_id", params)}
    selected = marks.selected(con, analysis, version, items)
    had = {("page" if m["answer_id"] is None else "answer", m["answer_id"] or m["text_id"]): m for m in con.execute(
        "SELECT m.id, m.answer_id, m.text_id, m.needed, m.wanted_version, m.waits, o.id AS output_id, o.out_of_step, "
        "j.id AS job_id, j.status, CASE WHEN EXISTS (SELECT 1 FROM outputs x WHERE x.mark_id = m.id) THEN 1 ELSE 0 END "
        "AS analysed FROM marks m LEFT JOIN outputs o ON o.mark_id = m.id AND o.version = ? "
        f"LEFT JOIN jobs j ON j.task = {marks.TASK} AND j.item_key = CAST(m.id AS TEXT) AND j.version = ? "
        "WHERE m.analysis = ?", (version, version, analysis))}

    def reason(m):
        if m is None:
            return "never analysed"
        wants = m["wanted_version"] == version
        if m["status"] in ("running", "waiting") or wants and m["status"] == "queued":
            return None
        if m["status"] == "failed":
            return "failed"
        if m["output_id"]:
            return "out of step" if m["out_of_step"] else None
        if wants and m["needed"] and not m["waits"]:
            return None
        return "earlier version" if m["analysed"] else "never analysed"
    return [{"item_type": k[0], "item": k[1], "collection_id": items[k], "mark_id": m and m["id"],
             "job_id": m and m["job_id"], "reason": reason(m)} for k in sorted(selected) for m in [had.get(k)]]


def llm_preview(con, analysis, version, about):
    """What an `llm` request would run: {'records', 'reasons': {reason: how many}, 'cost', 'about' (estimate()), 'left':
    USD left of this month's limit, None without one}."""
    due = [d for d in llm_due(con, analysis, version, about) if d["reason"]]
    reasons = Counter(d["reason"] for d in due)
    cost, roughly = estimate(con, Counter((analysis, version, d["item_type"]) for d in due))
    return {"records": len(due), "reasons": {r: reasons[r] for r in REASONS if r in reasons}, "cost": cost,
            "about": roughly, "left": left_this_month(con)}


def left_this_month(con):
    limit = config.LLM_MONTHLY_LIMIT_USD
    return None if limit is None else max(0, limit - spend.jobs_this_month(con, llm=True))


def estimate(con, numbers):
    """What so many analyses cost, {(analysis, version, item type): how many}: (USD, whether a version that never ran is
    counted at the price of the one before it). USD is None, unknown, when one of them has no price or never ran."""
    total, roughly = 0, False
    for (analysis, version, item_type), n in numbers.items():
        one, before = _average(con, analysis, version, item_type) if n else (0, False)
        if one is None:
            return None, False
        total, roughly = total + n * one, roughly or before
    return total, roughly


def _average(con, analysis, version, item_type):
    """(USD of one analysis, whether it is that of an earlier version)."""
    d = con.execute("SELECT name, config, current_since FROM analyses WHERE name = ? AND version = ?",
                    (analysis, version)).fetchone()
    definition = {"name": d["name"], "config": json.loads(d["config"])}
    mode = definitions.mode(definition) or config.TASKS[marks.TASKS[item_type]]["mode"]
    price = config.LLM_PRICES.get(definitions.models(definition, item_type, sync=mode == "sync")[0]) or {}
    if not any(price.values()):
        return None, False
    # Each job's mark by its id: joined, Postgres without statistics (after a load) goes through all marks per job.
    ran = {r["version"]: r["cost"] / r["n"] for r in con.execute(
        "SELECT j.version, SUM(j.cost) AS cost, COUNT(*) AS n FROM jobs j WHERE j.task = ? AND j.status = 'done' "
        "AND j.cost > 0 AND (SELECT m.analysis FROM marks m WHERE m.id = CAST(j.item_key AS INTEGER)) = ? "
        "GROUP BY j.version",
        (marks.TASKS[item_type], analysis))}
    if version in ran:
        return ran[version], False
    before = [r[0] for r in con.execute("SELECT version FROM analyses WHERE name = ? AND current_since < ? "
                                        "ORDER BY current_since DESC", (analysis, d["current_since"]))]
    return next((ran[v] for v in before if v in ran), None), True


def analyses(n):
    return f"{n:,} LLM analys{'i' if n == 1 else 'e'}s"


def money(cost, roughly=False):
    """'$4.10', 'about $4.10' or 'unknown', of estimate()."""
    if cost is None:
        return "unknown"
    return ("about " if roughly else "") + (f"${cost:.2f}" if cost >= 0.1 or not cost else f"${cost:.4f}")


# ---- Asking ----------------------------------------------------------------------------------------------------------

def ask(con, editor, kind, about, analysis=None, version=None, agreed=None, cost=NOT_SHOWN, commit=True, step=None):
    """A new request; returns its id. An `llm` one is asked and approved at once: agreed and cost are what its preview
    showed (llm_preview()), and another number or a higher cost now is refused. Its marks are made by the next tick, or
    at once by the command. Logged. Raises ConfigError."""
    row = {"kind": kind, "date_from": about["date_from"], "date_to": about["date_to"],
           "prompts": None if about["prompts"] is None else json.dumps(about["prompts"]),
           "editor": (editor or "").strip(), "requested_at": config_tables.now(), "step": step or FIRST[kind]}
    if kind == "llm":
        version = version or (con.execute("SELECT version FROM current_analyses WHERE name = ?", (analysis,)).fetchone()
                              or [None])[0]
        if not con.execute("SELECT 1 FROM analyses WHERE name = ? AND version = ?", (analysis, version)).fetchone():
            raise ConfigError(f"there is no analysis {analysis!r}" + (f" of version {version}" if version else ""))
        preview = llm_preview(con, analysis, version, about)
        _same(agreed, preview["records"], cost, preview["cost"])
        row |= {"analysis": analysis, "version": version, "approved_at": row["requested_at"],
                "agreed": preview["records"], "est_cost": preview["cost"]}
    id_ = con.execute(f"INSERT INTO redo_requests ({', '.join(row)}) VALUES ({_in(row)}) RETURNING id",
                      list(row.values())).fetchone()[0]
    config_tables.log(con, editor, "redo_requests", id_, None, {
        k: v for k, v in row.items() if v is not None and k not in ("editor", "step", "requested_at", "est_cost")})
    if commit:
        con.commit()
    return id_


def _same(agreed, now, cost, cost_now):
    if agreed is not None and agreed != now:
        raise ConfigError(f"it is about {analyses(now)} now, not {agreed}: look at it again. Nothing was approved")
    if cost is not NOT_SHOWN and dearer(cost, cost_now):
        raise ConfigError(f"its estimated cost is {money(cost_now)} now, not {money(cost)}: look at it again. Nothing was "
                          "approved")


def dearer(shown, now):
    """Whether a cost (USD, None: unknown) is higher now than the one a person was shown, as money() writes them."""
    return shown is not None and (now is None or now > shown and money(now) != money(shown))


def _held(con, request_id):
    """The request, held until the transaction ends: of a yes, a no and the tick that marks for it, one goes on at a
    time. All three take the marks first, then the request; one that needs records too (want()) takes those before."""
    db.lock_table(con, "marks")
    db.lock_rows(con, "redo_requests", [int(request_id)])
    return get(con, request_id)


def want(con, r):
    """The marks of an `llm` request (get()): the version wanted for its records, and those with a reason in the queue.
    More than were agreed to, since something else changed meanwhile: nothing is done, and the request waits for another
    yes. Nothing is done either when someone declined it since it was read. One transaction, the caller's to commit."""
    due = llm_due(con, r["analysis"], r["version"], r)
    for item_type in marks.COLUMN:
        false_matches.hold(con, item_type, [d["item"] for d in due if d["item_type"] == item_type])
    now = _held(con, r["id"])
    if now["declined_at"] or not now["approved_at"]:
        return
    n = sum(d["reason"] is not None for d in due)
    if n > r["agreed"]:
        cost, _ = estimate(con, Counter((r["analysis"], r["version"], d["item_type"]) for d in due if d["reason"]))
        con.execute("UPDATE redo_requests SET approved_at = NULL, agreed = ?, est_cost = ? WHERE id = ?",
                    (n, cost, r["id"]))
        return
    marks.want(con, r["id"], r["analysis"], r["version"], due)
    done(con, r, Counter(d["reason"] for d in due if d["reason"]))


# ---- Its own work ----------------------------------------------------------------------------------------------------

def next_one(con, kinds, after=0):
    """The oldest request of these kinds, above the id `after`, with work of its own left; None if there is none."""
    row = con.execute("SELECT * FROM redo_requests WHERE step IS NOT NULL AND step <> 'redirects' AND done_at IS NULL "
                      f"AND id > ? AND kind IN ({_in(kinds)}) AND (kind <> 'llm' OR approved_at IS NOT NULL) "
                      "ORDER BY id LIMIT 1", [after, *kinds]).fetchone()
    return row and _request(row)


def is_open(con, request_id):
    """Nobody has declined it since."""
    return bool(con.execute("SELECT 1 FROM redo_requests WHERE id = ? AND done_at IS NULL", (request_id,)).fetchone())


def advance(con, r, last_id, counts):
    """r did the records up to last_id of its step, with these counts. The caller commits, with the records."""
    r["counts"].update(counts)
    r["last_id"] = last_id
    con.execute("UPDATE redo_requests SET last_id = ?, counts = ? WHERE id = ?",
                (last_id, json.dumps(+r["counts"]), r["id"]))


def done(con, r, counts=(), step=None):
    """r finished its step; `step` is next (None: its own work is done). The caller commits."""
    advance(con, r, 0, counts)
    r["step"] = step
    con.execute("UPDATE redo_requests SET step = ? WHERE id = ?", (step, r["id"]))


def close(con):
    """End the requests with nothing left: their own work done, their redirects looked up, and no mark of theirs
    waiting, due or under way. Commits."""
    con.execute("UPDATE redo_requests SET step = NULL WHERE step = 'redirects' AND NOT EXISTS (SELECT 1 FROM "
                "reply_redirects x WHERE x.request_id = redo_requests.id AND x.status = 'pending')")
    ids = [r[0] for r in con.execute("SELECT id FROM redo_requests WHERE done_at IS NULL AND step IS NULL")]
    left = {r[0] for r in con.execute(f"SELECT DISTINCT request_id FROM mark_states WHERE request_id IN ({_in(ids)}) "
                                      f"AND state IN ('{WAITS}', 'due', 'under way')", ids)} if ids else set()
    con.executemany("UPDATE redo_requests SET done_at = ? WHERE id = ? AND done_at IS NULL",
                    [(config_tables.now(), i) for i in ids if i not in left])
    con.commit()


def links(con, request_id):
    """The redirects that a request still has to be looked up: (how many, the most that can cost: links_cost()). (0, 0)
    while the settings forbid it (REDIRECTS["obey_robots"]): they are then given up."""
    n = 0 if config.REDIRECTS["obey_robots"] else con.execute(
        "SELECT COUNT(*) FROM reply_redirects WHERE request_id = ? AND status = 'pending'", (request_id,)).fetchone()[0]
    return n, links_cost(n)


def links_cost(n):
    """The most that looking up so many redirects can cost, in USD: every attempt through Oxylabs, if it may be used."""
    return 0 if config.REDIRECTS["proxy"] == "never" else \
        n * config.REDIRECT_ATTEMPTS * config.PROVIDER_PRICES["oxylabs"]["page"]


def links_text(n, cost):
    return f"{n:,} link{'' if n == 1 else 's'} to look up, for up to {money(cost)}"


# ---- Yes and no ------------------------------------------------------------------------------------------------------

def waiting(con, request_id):
    """The LLM analyses that wait for a yes to this request: {(analysis, version, item type): how many}."""
    return Counter({(r["analysis"], r["wanted_version"], r["item_type"]): r["n"] for r in con.execute(
        "SELECT analysis, wanted_version, CASE WHEN answer_id IS NULL THEN 'page' ELSE 'answer' END AS item_type, "
        "COUNT(*) AS n FROM mark_states WHERE request_id = ? AND state = ? GROUP BY 1, 2, 3 ORDER BY 1, 2, 3",
        (request_id, WAITS))})


def approve(con, editor, request_id, agreed=None, cost=NOT_SHOWN):
    """Yes to the LLM analyses that wait for this request. agreed, cost: what the person was shown; another number or a
    higher cost now is refused. What the request brings later waits for a yes of its own. Logged and committed. Returns
    how many. Raises ConfigError."""
    try:
        r = _held(con, request_id)
        if r["declined_at"]:
            raise ConfigError(f"request {request_id} was declined on {day(r['declined_at'])}: ask again instead")
        if again := r["kind"] == "llm" and r["step"]:   # it grew since it was approved (want())
            n, cost_now = r["agreed"], r["est_cost"]
            if r["approved_at"]:
                raise ConfigError(f"request {request_id} is approved already: the next tick takes it up")
        elif r["step"]:
            raise ConfigError(f"request {request_id} is still at work: how many LLM analyses it brings isn't known yet")
        else:
            n = (numbers := waiting(con, request_id)).total()
            cost_now = estimate(con, numbers)[0]
        if not n:
            raise ConfigError(f"nothing waits for request {request_id}")
        _same(agreed, n, cost, cost_now)
        con.execute("UPDATE redo_requests SET approved_at = ?, done_at = NULL, agreed = ?, est_cost = ? WHERE id = ?",
                    (config_tables.now(), n, cost_now, request_id))
        if not again:
            con.execute("UPDATE marks SET waits = 0 WHERE id IN (SELECT mark_id FROM mark_states WHERE request_id = ? "
                        "AND state = ?)", (request_id, WAITS))
        config_tables.log(con, editor, "redo_requests", request_id, None, {"approved": n})
    except BaseException:
        con.rollback()
        raise
    con.commit()
    return n


def decline(con, editor, request_id):
    """No: what waits for this request is not analysed, now or when it brings more, and work of its own that is left
    stops. What it made stays. A later request can ask for the same. Logged and committed. Returns how many LLM
    analyses. Raises ConfigError."""
    try:
        r = _held(con, request_id)
        n = waiting(con, request_id).total()
        if r["declined_at"] or not (n or r["step"]):
            raise ConfigError(f"request {request_id} has nothing left to decline")
        at = config_tables.now()
        con.execute("UPDATE redo_requests SET declined_at = ?, done_at = ? WHERE id = ?", (at, at, request_id))
        con.execute("UPDATE reply_redirects SET status = 'given_up', "
                    "error = 'the request that asked for it was declined' WHERE request_id = ? AND status = 'pending'", (request_id,))
        config_tables.log(con, editor, "redo_requests", request_id, None, {"declined": n})
    except BaseException:
        con.rollback()
        raise
    con.commit()
    return n


# ---- How far they are ------------------------------------------------------------------------------------------------

def day(at):
    """'12 January', of a time as stored; with the year when it isn't this one."""
    d = date.fromisoformat(at[:10])
    this_year = config_tables.now()[:4] == at[:4]
    return f"{d.day} {MONTHS[d.month - 1]}" + ("" if this_year else f" {d.year}")


def about_text(con, r):
    """What a request is about: 'Light analysis, answers from 2026-11-01, prompts 1, 4'."""
    text = KINDS[r["kind"]] + (f" `{r['analysis']}` {r['version']}" if r["analysis"] else "")
    if r["kind"] == "extraction" and r["counts"]["links tried again"]:
        text = "Links looked up again"
    if r["date_from"] or r["date_to"]:
        text += ", answers" + (f" from {r['date_from']}" if r["date_from"] else "") + \
            (f" to {r['date_to']}" if r["date_to"] else "")
    if r["prompts"] is not None:
        numbers = [x[0] for x in con.execute(f"SELECT number FROM prompts WHERE id IN ({_in(r['prompts'])}) "
                                             "ORDER BY number", r["prompts"])]
        text += ", prompts " + ", ".join(map(str, numbers[:10])) + (" …" if len(numbers) > 10 else "")
    return text


def status(con, r):
    """How far a request is: {id, about, editor, requested_at, state, waits: the LLM analyses that wait for a yes, cost
    and roughly (of them, estimate()), answerable, declinable: decline() has something to stop, links: those to look up
    (links()), did: what it did, one line}. state: 'to do', 'at work', 'waiting for OK', 'being analysed', 'done' or
    'declined on …'."""
    numbers, states = waiting(con, r["id"]), Counter({x[0]: x[1] for x in con.execute(
        "SELECT state, COUNT(*) FROM mark_states WHERE request_id = ? GROUP BY state", (r["id"],))})
    grew = r["kind"] == "llm" and r["step"] and not r["approved_at"]
    waits = r["agreed"] if grew else numbers.total()
    cost, roughly = (r["est_cost"], False) if grew else estimate(con, numbers)
    if r["declined_at"]:
        state = f"declined on {day(r['declined_at'])}"
    elif r["step"] and not grew:
        state = "waiting for links to be looked up" if r["step"] == "redirects" else \
            "at work" if r["last_id"] or r["counts"] else "to do at the next tick"
    elif waits:
        state = WAITS
    else:
        state = "being analysed" if states["due"] or states["under way"] else "done"
    did = {**r["counts"], **{f"LLM analyses {s}": states[s] for s in ("done", "failed") if states[s]}}
    return {"id": r["id"], "about": about_text(con, r), "editor": r["editor"], "requested_at": r["requested_at"],
            "state": state, "waits": waits, "cost": cost, "roughly": roughly,
            "answerable": state == WAITS, "declinable": bool((waits or r["step"]) and not r["declined_at"]),
            "links": links(con, r["id"]), "did": ", ".join(f"{n} {what}" for what, n in did.items())}


def open_requests(con):
    """status() of the requests that aren't over: work of their own left, LLM analyses waiting for a yes or under way.
    A page fetched later for a request that was over can bring it back."""
    return [status(con, _request(r)) for r in con.execute(
        "SELECT * FROM redo_requests WHERE declined_at IS NULL AND (done_at IS NULL OR id IN "
        "(SELECT request_id FROM mark_states WHERE state = ?)) ORDER BY id", (WAITS,)).fetchall()]


def last_done(con, limit=10):
    """status() of the last requests that are over, latest first."""
    here = {r["id"] for r in open_requests(con)}
    rows = con.execute("SELECT * FROM redo_requests WHERE done_at IS NOT NULL ORDER BY done_at DESC, id DESC LIMIT ?",
                       (limit + len(here),)).fetchall()
    return [status(con, _request(r)) for r in rows if r["id"] not in here][:limit]
