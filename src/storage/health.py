"""Source health per engine: an engine whose replies keep arriving but stop carrying their sources, or can't be read (a
provider's reply changed shape, a parser no longer finds them), looks healthy everywhere else, so its citation figures
fall silently.

Per ended collection and engine, over its answers whose cited pages are told: the share citing at least one source, and
cited sources per answer (role `cited`: what the citation figures count). An answer that doesn't tell which pages it
cites (answers.not_told: its two readings disagree, it shows source marks and names no page, or every page it cites is a
redirect that wasn't resolved) is in no citation figure; the line says how many there are, whatever the state. Failed
redirects are a real loss and count as such.

Each figure is set against the engine's baseline: the median over the same provider and engine's previous collections,
up to config.SOURCE_HEALTH["baseline_runs"], leaving out those with too few such answers, those whose redirects weren't
allowed to be looked up and those flagged themselves (so a loss that lasts stays flagged instead of becoming the norm).
An engine whose baseline share is under `min_share` cites too rarely to judge, and is ok. States, the first that holds:
- "unreadable": of at least `min_answers` replies received, more than a third can't be read;
- "not looked up": the settings forbid looking its redirects up (redirects.obey_robots). Shown, not flagged;
- "no sources": none of its answers has a source;
- "sources fell": with at least `min_runs` in the baseline, either figure under `fall` × its baseline;
- "roles unknown": an answer that doesn't tell its cited pages. One is enough: it never happens while the provider's
  reply keeps its shape and the redirects are resolved;
- "ok", "not enough history" (no baseline, or fewer than `min_runs` for a fall), "too few answers" (fewer than
  `min_answers`).

A loss that is there from the first collection on has no earlier figure to show against. So, apart from the state, a
collection is `low` ("unusually low") when less than `low_share` of its answers cite a source: a value for every engine,
which finds a parser that reads no sources and not a partial loss.

Computed on read from collections, replies, answers, sources and reply_redirects, nothing stored: a collection read again
by a repaired parser stops being flagged by itself. Shown on the Pipeline page, in the tick's summary, on the Overview
and Sources pages and in the MCP server's get_overview (docs/deployment.md, "Source health")."""
import statistics
from datetime import date

import config
from storage import schedule

UNREADABLE, NOT_LOOKED_UP, UNKNOWN = "unreadable", "not looked up", "roles unknown"
FLAGGED = (UNREADABLE, UNKNOWN, "no sources", "sources fell")
# reply_redirects.error of those given up because the settings forbid the lookup (collection/redirects.py).
FORBIDDEN = "Google's robots.txt disallows them (redirects.obey_robots)"

# Every question asked, whatever came back (current_answers has only those that were answered): for the readers that say
# which questions a collection asked and what became of each. outcome: answered, no_answer (no AI Overview shown), or the
# state of a reply without an answer.
QUESTIONS = """
SELECT r.id AS reply_id, r.answer_id, r.collection_id, c.provider, c.due_at, c.ended_at,
       substr(c.due_at, 1, 10) AS collected_on, r.prompt_id, r.engine, r.status, r.error, a.not_told,
       CASE a.has_answer WHEN 1 THEN 'answered' WHEN 0 THEN 'no_answer' ELSE r.status END AS outcome
FROM replies r
JOIN collections c ON c.id = r.collection_id
LEFT JOIN answers a ON a.id = r.answer_id
"""

_COLLECTIONS = f"""
SELECT c.id AS collection_id, c.due_at, substr(c.due_at, 1, 10) AS collected_on, c.provider, r.engine,
       SUM(CASE WHEN a.has_answer = 1 THEN 1 ELSE 0 END) AS answers,
       SUM(CASE WHEN a.has_answer = 0 THEN 1 ELSE 0 END) AS no_answer,
       SUM(CASE WHEN r.status = 'unreadable' THEN 1 ELSE 0 END) AS unreadable,
       SUM(CASE WHEN r.status = 'failed' THEN 1 ELSE 0 END) AS failed,
       SUM(CASE WHEN a.has_answer = 1 AND s.n > 0 THEN 1 ELSE 0 END) AS with_sources,
       SUM(CASE WHEN a.has_answer = 1 THEN COALESCE(s.n, 0) ELSE 0 END) AS sources,
       SUM(CASE WHEN a.has_answer = 1 AND a.not_told LIKE '%"cited"%' THEN 1 ELSE 0 END) AS roles_unknown,
       SUM(COALESCE(x.given_up, 0)) AS redirects_given_up, SUM(COALESCE(x.failed, 0)) AS redirects_failed,
       SUM(COALESCE(x.forbidden, 0)) AS redirects_forbidden
FROM collections c
JOIN replies r ON r.collection_id = c.id
LEFT JOIN answers a ON a.id = r.answer_id
LEFT JOIN (SELECT answer_id, COUNT(*) AS n FROM sources WHERE role = 'cited' GROUP BY answer_id) s
       ON s.answer_id = a.id
LEFT JOIN (SELECT reply_id, SUM(CASE WHEN status = 'given_up' THEN 1 ELSE 0 END) AS given_up,
                  SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                  SUM(CASE WHEN status = 'given_up' AND error = '{FORBIDDEN.replace("'", "''")}' THEN 1 ELSE 0 END)
                      AS forbidden
           FROM reply_redirects GROUP BY reply_id) x ON x.reply_id = r.id
WHERE c.ended_at IS NOT NULL
GROUP BY c.id, c.due_at, c.provider, r.engine
ORDER BY c.provider, r.engine, c.due_at, c.id
"""


def _assess(row, earlier):
    """The state of one collection against the engine's earlier ones (already assessed), with its baseline figures."""
    rule = config.SOURCE_HEALTH
    base = [e for e in earlier if e["told"] >= rule["min_answers"] and e["state"] not in (*FLAGGED, NOT_LOOKED_UP)]
    base = base[-rule["baseline_runs"]:]
    out = {"base_share": statistics.median(e["share"] for e in base) if base else None,
           "base_per_answer": statistics.median(e["per_answer"] for e in base) if base else None,
           "base_runs": len(base)}
    if row["received"] >= rule["min_answers"] and 3 * row["unreadable"] > row["received"]:
        return {**out, "state": UNREADABLE}
    if row["redirects_forbidden"]:
        return {**out, "state": NOT_LOOKED_UP}
    state = _judge(row, out)
    if row["roles_unknown"] and state not in FLAGGED:
        state = UNKNOWN
    return {**out, "state": state}


def _judge(row, base):
    """The state by the answers whose cited pages are told (`told`)."""
    rule = config.SOURCE_HEALTH
    if row["told"] < rule["min_answers"]:
        return "too few answers"
    if not base["base_runs"]:
        return "not enough history"
    if base["base_share"] < rule["min_share"]:
        return "ok"   # an engine that rarely cites: too few sources to see a fall
    if row["with_sources"] == 0:
        return "no sources"
    if base["base_runs"] < rule["min_runs"]:
        return "not enough history"
    if row["share"] < rule["fall"] * base["base_share"] or row["per_answer"] < rule["fall"] * base["base_per_answer"]:
        return "sources fell"
    return "ok"


COUNTS = ("answers", "no_answer", "unreadable", "failed", "with_sources", "sources", "roles_unknown",
          "redirects_given_up", "redirects_failed", "redirects_forbidden")


def history(con):
    """Every ended collection × engine, oldest first per provider and engine: collection_id, due_at, collected_on,
    provider, engine, the COUNTS, received (answers, no_answer and unreadable), told (answers whose cited pages are),
    share, per_answer, base_share, base_per_answer, base_runs, state, low."""
    out, earlier = [], {}
    for r in con.execute(_COLLECTIONS).fetchall():
        row = dict(zip(r.keys(), r))
        for k in COUNTS:
            row[k] = int(row[k])   # Postgres sums a count as numeric (Decimal)
        row["received"] = row["answers"] + row["no_answer"] + row["unreadable"]
        n = row["told"] = row["answers"] - row["roles_unknown"]
        row["share"] = row["with_sources"] / n if n else 0.0
        row["per_answer"] = row["sources"] / n if n else 0.0
        past = earlier.setdefault((row["provider"], row["engine"]), [])
        row.update(_assess(row, past))
        row["low"] = n >= config.SOURCE_HEALTH["min_answers"] and row["state"] != NOT_LOOKED_UP \
            and row["share"] < config.SOURCE_HEALTH["low_share"]
        past.append(row)
        out.append(row)
    return out


def under_way(con, provider=None):
    """The collections of each provider (or of this one) that haven't ended, together: provider, n, first and last (their
    due_at), replies (asked for) and received (stored, read or not)."""
    return con.execute(
        "SELECT c.provider, COUNT(DISTINCT c.id) AS n, MIN(c.due_at) AS first, MAX(c.due_at) AS last, "
        "COUNT(r.id) AS replies, COUNT(r.received_at) AS received FROM collections c "
        "JOIN replies r ON r.collection_id = c.id WHERE c.ended_at IS NULL" + (" AND c.provider = ?" if provider else "")
        + " GROUP BY c.provider ORDER BY c.provider", (provider,) if provider else ()).fetchall()


def under_way_line(con, provider=None):
    """What the pages with figures say while a collection is under way, or None."""
    rows = under_way(con, provider)
    shown = schedule.shown(con) if rows else None
    lines = [(f"The collection of {_day(shown(r['last']))} is under way" if r["n"] == 1 else
              f"{r['n']} collections are under way, of {_day(shown(r['first']))} to {_day(shown(r['last']))}")
             + f": {r['received']} of {r['replies']} replies are in. The figures don't count "
             + ("it yet." if r["n"] == 1 else "them yet.") for r in rows]
    return " ".join(lines) or None


def _day(when):
    """"2026-11-12" as "12 November", "2026-11-12 14:00" as "12 November 14:00"."""
    d = date.fromisoformat(when[:10])
    return f"{d.day} {d:%B}{when[10:]}"


def alerts(con):
    """The engines whose latest ended collection is flagged: [history row], one per provider and engine."""
    latest = {}
    for row in history(con):
        latest[(row["provider"], row["engine"])] = row
    return [row for row in latest.values() if row["state"] in FLAGGED]


def unusually_low(con):
    """A line per provider and engine whose latest ended collection is `low` and not flagged."""
    latest = {(row["provider"], row["engine"]): row for row in history(con)}
    return [f"{r['engine']}: unusually low in collection {r['collection_id']} ({schedule.minute(r['due_at'])}, "
            f"{r['provider']}): {r['with_sources']} of {r['told']} answers cite a source ({r['share']:.0%}), where every "
            "engine normally does in more than half: its replies may be read wrongly" for r in latest.values()
            if r["low"] and r["state"] not in FLAGGED]


def flagged(con, provider, start, end, engines=None):
    """A provider's flagged collections dated from start to end (ISO dates, inclusive), for these engines (None: all)."""
    return [row for row in history(con) if row["state"] in FLAGGED and row["provider"] == provider
            and start <= row["collected_on"] <= end and (engines is None or row["engine"] in engines)]


def figures(row):
    """What a flagged collection's state rests on, e.g. "0 of 50 answers cite a source (0%), 0.0 per answer; usually
    78%, 1.8", and how many more answers don't tell which pages they cite."""
    if row["state"] == UNREADABLE:
        return f"{row['unreadable']} of {row['received']} replies can't be read, and are in no figure"
    if row["state"] == UNKNOWN:
        return (f"{row['roles_unknown']} of {row['answers']} answers don't tell which pages they cite, and are in no "
                "citation figure")
    unknown = f"; {row['roles_unknown']} more don't tell which pages they cite" if row["roles_unknown"] else ""
    return (f"{row['with_sources']} of {row['told']} answers cite a source ({row['share']:.0%}), "
            f"{row['per_answer']:.1f} per answer; usually {row['base_share']:.0%}, {row['base_per_answer']:.1f}"
            f"{unknown}")


def describe(row):
    """One line about a flagged collection, e.g. "google_ai_mode: no sources in collection 5 (2026-12-09 17:45,
    oxylabs): 0 of 50 answers cite a source (0%), 0.0 per answer; usually 78%, 1.8; 47 redirects failed"."""
    lost = [f"{n} redirects {what}" for n, what in ((row["redirects_given_up"], "never looked up"),
                                                    (row["redirects_failed"], "failed")) if n]
    return "; ".join([f"{row['engine']}: {row['state']} in collection {row['collection_id']} "
                      f"({schedule.minute(row['due_at'])}, {row['provider']}): {figures(row)}", *lost])


def any_ended(con):
    """Whether a collection has ended, so that there are figures."""
    return con.execute("SELECT 1 FROM collections WHERE ended_at IS NOT NULL LIMIT 1").fetchone() is not None
