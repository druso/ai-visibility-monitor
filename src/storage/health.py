"""Source health per engine: an engine whose answers keep arriving but stop carrying their sources (a provider's reply
changed shape, a parser no longer finds them) looks healthy everywhere else, so its citation figures fall silently.

Per finished run (no job pending or queued) and engine, over its `done` answers whose cited pages are told: the share
citing at least one source, and cited sources per answer (role `cited`: what the citation figures count). An answer that
doesn't tell which of its pages it cites (responses.not_told: its two readings disagree, or it shows source marks and
names no page) is in no citation figure; the run's line says how many there are, whatever its state. A run × engine with
Google redirects still `pending` (collection/redirects.py) isn't judged yet: its sources arrive as the redirects are
looked up, a few ticks after the answers ("sources pending"). That lasts `pending_grace_h` from the run's finish
(runs.finished_at, else its run_date): redirects that no route resolves stay pending for good (obey_robots, Google
refusing, no Oxylabs), so after it the run is judged with them missing, and describe() names them. Failed redirects are
a real loss and count as such.

Each figure is set against the engine's baseline: the median over the same provider and engine's previous runs, up to
config.SOURCE_HEALTH["baseline_runs"], leaving out runs with too few such answers, runs with sources pending and runs
flagged themselves (so a loss that lasts stays flagged instead of becoming the norm). An engine whose baseline share
is under `min_share` cites too rarely to judge, and is ok. States:
- "no sources": none of its answers has a source;
- "sources fell": with at least `min_runs` baseline runs, either figure under `fall` × its baseline;
- "roles unknown": neither of those, and an answer that doesn't tell its cited pages. One is enough: it never happens
  while the provider's reply keeps its shape;
- "ok", "not enough history" (no baseline run, or fewer than `min_runs` for a fall), "too few answers" (fewer than
  `min_answers`), "sources pending".

Computed on read from runs, responses, sources and source_redirects, nothing stored: a run repaired by re-extraction
stops being flagged by itself. Shown on the Pipeline page, in the tick's summary, on the Overview and Sources pages
and in the MCP server's get_overview (docs/deployment.md, "Source health")."""
import statistics
from datetime import datetime, timedelta, timezone

import config

UNKNOWN = "roles unknown"
FLAGGED = (UNKNOWN, "no sources", "sources fell")
PENDING = "sources pending"

# SQL: a run (alias u) is finished: closed, with no answer still to come. The runs judged here, and those counted by the
# set-up line (dashboard/queries/metrics.py, setup_changes()).
FINISHED = ("u.status <> 'running' AND NOT EXISTS (SELECT 1 FROM responses p WHERE p.run_id = u.id "
            "AND p.status IN ('pending', 'queued'))")

_RUNS = f"""
SELECT u.id AS run_id, u.run_date, u.finished_at, u.provider, r.engine,
       SUM(CASE WHEN r.status = 'done' THEN 1 ELSE 0 END) AS answers,
       SUM(CASE WHEN r.status = 'no_answer' THEN 1 ELSE 0 END) AS no_answer,
       SUM(CASE WHEN r.status = 'failed' THEN 1 ELSE 0 END) AS failed,
       SUM(CASE WHEN r.status = 'done' AND s.n > 0 THEN 1 ELSE 0 END) AS with_sources,
       SUM(CASE WHEN r.status = 'done' THEN COALESCE(s.n, 0) ELSE 0 END) AS sources,
       SUM(CASE WHEN r.status = 'done' AND r.not_told LIKE '%"cited"%' THEN 1 ELSE 0 END) AS roles_unknown,
       SUM(COALESCE(sr.pending, 0)) AS redirects_pending,
       SUM(COALESCE(sr.failed, 0)) AS redirects_failed
FROM runs u
JOIN responses r ON r.run_id = u.id
LEFT JOIN (SELECT response_id, COUNT(*) AS n FROM sources WHERE role = 'cited' GROUP BY response_id) s
       ON s.response_id = r.id
LEFT JOIN (SELECT response_id, SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                  SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed
           FROM source_redirects GROUP BY response_id) sr ON sr.response_id = r.id
WHERE {FINISHED}
GROUP BY u.id, u.run_date, u.finished_at, u.provider, r.engine
ORDER BY u.provider, r.engine, u.run_date, u.id
"""


def _in_grace(row, now):
    """Whether the run finished less than SOURCE_HEALTH["pending_grace_h"] before `now` (from its run_date when it has
    no finish time)."""
    at = datetime.fromisoformat(row["finished_at"] or row["run_date"])
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return now - at < timedelta(hours=config.SOURCE_HEALTH["pending_grace_h"])


def _assess(row, earlier, now):
    """The state of one run against the engine's earlier runs (already assessed), with its baseline figures."""
    rule = config.SOURCE_HEALTH
    base = [e for e in earlier if e["told"] >= rule["min_answers"] and e["state"] not in (*FLAGGED, PENDING)]
    base = base[-rule["baseline_runs"]:]
    out = {"base_share": statistics.median(e["share"] for e in base) if base else None,
           "base_per_answer": statistics.median(e["per_answer"] for e in base) if base else None,
           "base_runs": len(base)}
    state = _judge(row, out, now)
    if row["roles_unknown"] and state not in FLAGGED:
        state = UNKNOWN
    return {**out, "state": state}


def _judge(row, base, now):
    """The state by the answers whose cited pages are told (`told`)."""
    rule = config.SOURCE_HEALTH
    if row["told"] < rule["min_answers"]:
        return "too few answers"
    if row["redirects_pending"] and _in_grace(row, now):
        return PENDING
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


def history(con, now=None):
    """Every finished run × engine, oldest first per provider and engine: run_id, run_date, provider, engine, answers,
    no_answer, failed, roles_unknown, told (answers whose cited pages are), with_sources, sources, share, per_answer,
    redirects_pending, redirects_failed, base_share, base_per_answer, base_runs, state. `now`: the time the grace for
    pending redirects is counted to (default: now)."""
    now = now or datetime.now(timezone.utc)
    out, earlier = [], {}
    for r in con.execute(_RUNS).fetchall():
        row = dict(zip(r.keys(), r))
        for k in ("answers", "no_answer", "failed", "with_sources", "sources", "roles_unknown",
                  "redirects_pending", "redirects_failed"):
            row[k] = int(row[k])   # Postgres sums a count as numeric (Decimal)
        n = row["told"] = row["answers"] - row["roles_unknown"]
        row["share"] = row["with_sources"] / n if n else 0.0
        row["per_answer"] = row["sources"] / n if n else 0.0
        past = earlier.setdefault((row["provider"], row["engine"]), [])
        row.update(_assess(row, past, now))
        past.append(row)
        out.append(row)
    return out


def alerts(con):
    """The engines whose latest finished run is flagged: [history row], one per provider and engine."""
    latest = {}
    for row in history(con):
        latest[(row["provider"], row["engine"])] = row
    return [row for row in latest.values() if row["state"] in FLAGGED]


def flagged(con, provider, start, end, engines=None):
    """The flagged runs of a provider dated from start to end (ISO dates, inclusive), for these engines (None: all)."""
    return [row for row in history(con) if row["state"] in FLAGGED and row["provider"] == provider
            and start <= row["run_date"] <= end and (engines is None or row["engine"] in engines)]


def figures(row):
    """What a flagged run's state rests on, e.g. "0 of 50 answers cite a source (0%), 0.0 per answer; usually 78%, 1.8",
    and how many more answers don't tell which pages they cite."""
    if row["state"] == UNKNOWN:
        return (f"{row['roles_unknown']} of {row['answers']} answers don't tell which pages they cite, and are in no "
                "citation figure")
    unknown = f"; {row['roles_unknown']} more don't tell which pages they cite" if row["roles_unknown"] else ""
    return (f"{row['with_sources']} of {row['told']} answers cite a source ({row['share']:.0%}), "
            f"{row['per_answer']:.1f} per answer; usually {row['base_share']:.0%}, {row['base_per_answer']:.1f}"
            f"{unknown}")


def describe(row):
    """One line about a flagged run, e.g. "google_ai_mode: no sources in run 5 (2026-12-09, oxylabs): 0 of 50 answers
    cite a source (0%), 0.0 per answer; usually 78%, 1.8; 47 redirects never looked up"."""
    lost = [f"{n} redirects {what}" for n, what in ((row["redirects_pending"], "never looked up"),
                                                    (row["redirects_failed"], "failed")) if n]
    return "; ".join([f"{row['engine']}: {row['state']} in run {row['run_id']} ({row['run_date']}, {row['provider']}): "
                      f"{figures(row)}", *lost])
