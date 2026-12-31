"""Operations: is the pipeline ready and running. The database check, the tick service's heartbeat, the readiness
checklist the Pipeline page gates its Start button on, collections, queue jobs, Azure batches, run logs. No
Streamlit."""
import json
import time
from bisect import bisect_right
from datetime import datetime, timedelta, timezone

import pandas as pd

import config
from figures import frame
from llm import definitions
from storage import alerts, config_tables, db, health, schedule, spend

HEARTBEAT_MAX_AGE = timedelta(hours=2)    # the cron runs every 15 min; a tick can last ~1 h (LLM drain): older means it isn't running
UNKNOWN = "unknown until the tick service's first heartbeat (its keys are its own variables, not the settings app's)"


def database(con):
    """The database the settings app reads: backend, location (no password), server version, round-trip time, and the
    configuration rows seeded."""
    t = time.perf_counter()
    con.execute("SELECT 1").fetchone()
    ms = (time.perf_counter() - t) * 1000
    version = (con.execute("SELECT version()").fetchone()[0].split(" on ")[0] if db.is_postgres()
               else "SQLite " + con.execute("SELECT sqlite_version()").fetchone()[0])
    one = lambda sql: con.execute(sql).fetchone()[0]   # noqa: E731
    return {"postgres": db.is_postgres(), "location": db.location(), "version": version, "ms": round(ms, 1),
            "brands": one("SELECT COUNT(*) FROM brands WHERE deleted_at IS NULL"),
            "prompts": one("SELECT COUNT(*) FROM prompts WHERE active = 1"),
            "labels": one("SELECT COUNT(*) FROM domain_labels"),
            "analyses": one("SELECT COUNT(*) FROM current_analyses"),
            "switches": one("SELECT COUNT(*) FROM prompt_analyses"),
            "analysed": one("SELECT COUNT(*) FROM prompt_analyses pa JOIN prompts p ON p.id = pa.prompt_id "
                            "WHERE p.active = 1"),
            "running": one("SELECT COUNT(DISTINCT pa.analysis) FROM prompt_analyses pa JOIN current_analyses a "
                           "ON a.name = pa.analysis")}


def _age(iso):
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None


def tick_version(beat):
    """The core version the tick service runs, from its last heartbeat: "unknown" when that one doesn't say (an older
    core wrote it), None without a heartbeat."""
    return (beat.get("core_version") or "unknown") if beat else None


def core_versions(beat):
    """(a line with the settings app's core version and the tick service's, whether the two are known to differ)."""
    ours, ticks = config.core_version(), tick_version(beat)
    if ticks is None:
        return f"Core version: {ours} (the settings app's; no tick yet)", False
    if ticks == ours:
        return f"Core version: {ours}", False
    line = f"Core version: {ours} on the settings app, {ticks} on the tick service"
    return (line, False) if ticks == "unknown" else (f"{line}: the two services run different versions", True)


def checks(con):
    """The readiness checklist: [{check, ok, detail, required}], and `address` where the detail gives the database's.
    Start is allowed when every required one is ok."""
    d = database(con)
    beat = config_tables.heartbeat(con)
    age = _age(beat["at"]) if beat else None
    keys = (beat or {}).get("keys", {})
    collects = [p for p in config.PROVIDERS if keys.get(p)]
    unpriced = unpriced_models(con)
    out = [
        {"check": "Settings app reaches the database", "ok": True, "required": True, "address": True,
         "detail": f"{d['location']} · {d['version']} · {d['ms']} ms"},
        {"check": "The database is Postgres", "ok": d["postgres"], "required": True,
         "detail": "Postgres" if d["postgres"] else "SQLite: a local database, not the hosted one"},
        {"check": "Configuration seeded", "required": True,
         "ok": bool(d["brands"] and d["prompts"]),
         "detail": f"{d['brands']} brands, {d['prompts']} active prompts"},
        # Not required: without labels the built-in rules type the sites.
        {"check": "Domains are labelled", "required": False, "ok": bool(d["labels"]),
         "detail": f"{d['labels']} domain labels" if d["labels"] else
                   "no domain label: no site counts as ours or a competitor's"},
        # Not required: an instance may run with no LLM analysis (docs/llm_analysis.md).
        {"check": "LLM analyses", "required": False, "ok": bool(d["running"]),
         "detail": f"{d['analyses']} analyses, {d['switches']} analysis switches, {d['running']} running"
                   if d["running"] else
                   f"{d['analyses']} analyses, none switched on for a prompt: collection and text-search figures only"
                   if d["analyses"] else "no LLM analysis: collection and text-search figures only"},
        {"check": "Tick service is running (heartbeat in the last 2 hours)", "required": True,
         "ok": bool(beat) and age is not None and age < HEARTBEAT_MAX_AGE,
         "detail": (f"last heartbeat {beat['at']} ({int(age.total_seconds() // 60)} min ago), service "
                    f"{beat.get('service') or '?'}, core {tick_version(beat)}, instance commit "
                    f"{(beat.get('commit') or '?')[:7]}") if beat
                   else "no heartbeat yet: the cron service hasn't run against this database"},
        {"check": "Tick service uses this same database", "required": True, "address": True,
         "ok": bool(beat) and beat.get("database") == d["location"],
         "detail": f"tick: {beat.get('database')}" if beat else "unknown until the first heartbeat"},
        {"check": "Tick service has a collecting provider's key", "required": True, "ok": bool(collects),
         "detail": UNKNOWN if not beat else f"Collects with: {', '.join(collects)}" if collects else
                   f"no key of {' or '.join(config.PROVIDERS)} on the tick service"},
        # Required once an analysis is switched on, loaded or not: its work would only wait.
        {"check": "Tick service has the Azure OpenAI settings", "required": bool(d["analysed"]),
         "ok": bool(keys.get("azure_endpoint") and keys.get("azure_key")) or not d["analysed"],
         "detail": "not needed: no LLM analysis is switched on for an active prompt" if not d["analysed"] else
                   UNKNOWN if not beat else ", ".join(
                       f"{env} {'set' if keys.get(k) else 'missing'}"
                       for k, env in (("azure_endpoint", "AZURE_OPENAI_ENDPOINT"), ("azure_key", "AZURE_API_KEY")))},
        # Not required: both are the owner's choice (docs/deployment.md, "Spending").
        {"check": "Azure has a monthly limit", "required": False, "ok": config.LLM_MONTHLY_LIMIT_USD is not None,
         "detail": "no limit is set (llm_monthly_limit_usd in settings.yaml)" if config.LLM_MONTHLY_LIMIT_USD is None
                   else f"${config.LLM_MONTHLY_LIMIT_USD:.2f}"},
        {"check": "Every LLM model in use has a price", "required": False, "ok": not unpriced,
         "detail": f"no price in llm_prices for {', '.join(unpriced)}: its cost is unknown, and the monthly limit "
                   "doesn't count it" if unpriced else "every running analysis's cost is counted"},
        # Not required: only a running pipeline makes the call that clears it.
        {"check": "Every provider takes our key and can be reached", "required": False,
         "ok": not (rejected := alerts.rejected_keys(con)),
         "detail": "; ".join(f"{p}: {v.get('reason', 'key rejected')} since {v['since'][:16]} (last {v['last'][:16]}): "
                             f"{v['error']}" for p, v in rejected.items())
                   or "no provider is refusing our calls or out of reach"},
        # Not required: an engine losing its sources is a data problem, not a reason to stop (storage/health.py).
        {"check": "Every engine's latest collection has its usual sources", "required": False,
         "ok": not (flagged := health.alerts(con)),
         "detail": "; ".join(health.describe(r) for r in flagged) or
                   "no engine's latest ended collection lost its sources (Source health, below)"},
    ]
    return out


def ready(checks_):
    return all(c["ok"] for c in checks_ if c["required"])


def status(con):
    """{enabled, collect_every ("7 days"), start (of the rhythm, or None), last_collection (the slot of the last scheduled
    one, or None), next_collection (next_collection()), heartbeat, rejected_keys}."""
    r, slots = schedule.rhythm(con), schedule.last_slots(con)
    return {"enabled": config_tables.scheduler_enabled(con), "collect_every": schedule.text(r.every),
            "start": r.start and schedule.iso(r.start),
            "last_collection": schedule.iso(max(slots.values())) if slots else None,
            "next_collection": next_collection(con, r), "heartbeat": config_tables.heartbeat(con),
            "rejected_keys": alerts.rejected_keys(con)}


def next_collection(con, rhythm):
    """When the next scheduled collection opens in this rhythm: a time (ISO 8601, UTC), or "at once" when a slot is due.
    Of the providers whose key the last tick saw; before one, of every provider."""
    keys = (config_tables.heartbeat(con) or {}).get("keys", {})
    providers = [p for p in config.PROVIDERS if keys.get(p)] or config.PROVIDERS
    return schedule.next_collection(schedule.turns(con, providers, datetime.now(timezone.utc), rhythm))


def collections(con, limit=10):
    """The latest collections (ended_at None: under way), with how many replies each asked for and what became of them
    so far: read, unreadable, failed; the rest is still open."""
    df = frame(con, "SELECT c.id, c.due_at, c.provider, c.kind, c.started_at, "
                    "c.ended_at, COUNT(r.id) AS replies, "
                    + ", ".join(f"COUNT(CASE WHEN r.status = '{s}' THEN 1 END) AS n_{s}"
                                for s in ("read", "unreadable", "failed"))
                    + " FROM collections c LEFT JOIN replies r ON r.collection_id = c.id "
                      "GROUP BY c.id, c.due_at, c.provider, c.kind, c.started_at, c.ended_at "
                      "ORDER BY c.id DESC LIMIT ?", (limit,))
    return df.assign(due_at=df["due_at"].map(schedule.minute))


def source_health_alerts(con):
    """The engines whose latest ended collection is flagged: [{"line", "state"}], the line naming the Google
    redirects of those answers never looked up or failed (the likely cause)."""
    return [{"line": health.describe(row), "state": row["state"]} for row in health.alerts(con)]


def source_health(con, last=8):
    """Source health of the last `last` ended collections of each provider and engine, newest first: collection, its
    time, provider, engine, answers, no_answer, unreadable, failed, share citing a source, cited sources per answer, their
    baselines, state, the answers whose roles are unknown, and the Google redirects never looked up or failed."""
    rows = health.history(con)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows).sort_values(["provider", "engine", "due_at", "collection_id"])
    df = df.groupby(["provider", "engine"]).tail(last).sort_values(["due_at", "collection_id", "engine"],
                                                                    ascending=[False, False, True])
    df["due_at"] = df["due_at"].map(schedule.minute)
    return df[["collection_id", "due_at", "provider", "engine", "state", "answers", "no_answer", "unreadable",
               "failed", "share", "per_answer", "base_share", "base_per_answer", "roles_unknown", "redirects_given_up",
               "redirects_failed"]].reset_index(drop=True)


def replies(con, collection_id):
    """A collection's replies by engine and state."""
    return frame(con, "SELECT engine, status, COUNT(*) AS n FROM replies WHERE collection_id = ? "
                      "GROUP BY engine, status", (collection_id,))


def unpriced_models(con):
    """The deployments without a price (config.LLM_PRICES) that the running analyses use, or that LLM jobs used this
    month."""
    used = {r[0] for r in con.execute(f"SELECT DISTINCT model FROM jobs WHERE {spend.LLM_JOB} AND model IS NOT NULL "
                                      "AND updated_at >= ?", (datetime.now(timezone.utc).strftime("%Y-%m-01"),))}
    for name, cfg in con.execute("SELECT DISTINCT a.name, a.config FROM current_analyses a JOIN prompt_analyses pa "
                                 "ON pa.analysis = a.name").fetchall():
        d = {"name": name, "config": json.loads(cfg)}
        for item_type in d["config"]["applies_to"]:
            mode = definitions.mode(d) or config.TASKS[f"analyse_{item_type}"]["mode"]
            used |= set(definitions.models(d, item_type, sync=mode == "sync"))
    return sorted(used - set(config.LLM_PRICES))


def azure_month(con):
    """{spent, limit, reached}: the LLM jobs' cost this calendar month (UTC) against config.LLM_MONTHLY_LIMIT_USD."""
    spent, limit = spend.jobs_this_month(con, llm=True), config.LLM_MONTHLY_LIMIT_USD
    return {"spent": spent, "limit": limit, "reached": limit is not None and spent >= limit}


def costs(con):
    """What was spent, as (per month, per collection), newest first: a column per service and unit, e.g. "oxylabs USD"
    (replies, page fetches, redirect lookups), "azure USD". A reply counts under its own collection and, per month, when
    it arrived (was sent, if it never did); everything else when it was spent, to the minute, so per collection it goes to
    the latest one started by then. A collection is named by its time and id, "2026-11-04 17:45 (12)"."""
    parts = [frame(con, sql) for sql in (
        "SELECT r.collection_id AS collection, substr(COALESCE(r.received_at, r.submitted_at), 1, 16) AS at, "
        "c.provider AS service, r.cost_unit AS unit, SUM(r.cost) AS cost FROM replies r "
        "JOIN collections c ON c.id = r.collection_id WHERE r.cost > 0 "
        "GROUP BY 1, 2, 3, 4",
        f"SELECT substr(updated_at, 1, 16) AS at, CASE WHEN {spend.LLM_JOB} THEN 'azure' ELSE 'oxylabs' END AS service, "
        "'USD' AS unit, SUM(cost) AS cost FROM jobs WHERE cost > 0 GROUP BY 1, 2",
        "SELECT substr(checked_at, 1, 16) AS at, 'oxylabs' AS service, 'USD' AS unit, SUM(cost) AS cost "
        "FROM reply_redirects WHERE cost > 0 GROUP BY 1")]
    parts = [p for p in parts if len(p)]
    if not parts:
        return pd.DataFrame(), pd.DataFrame()
    df = pd.concat(parts, ignore_index=True)
    if "collection" not in df:
        df["collection"] = None
    known = con.execute("SELECT id, due_at, started_at FROM collections ORDER BY started_at, id").fetchall()
    started, names = [c["started_at"][:16] for c in known], {c["id"]: f"{schedule.minute(c['due_at'])} ({c['id']})"
                                                             for c in known}
    in_order = ["before the first", *names.values()]
    df["collection"] = [names[own] if pd.notna(own) else in_order[bisect_right(started, at)]
                        for own, at in zip(df["collection"], df["at"])]
    df["month"], df["what"] = df["at"].str[:7], df["service"] + " " + df["unit"]
    per_month, per_collection = (
        df.pivot_table(index=by, columns="what", values="cost", aggfunc="sum", fill_value=0).rename_axis(columns=None)
        for by in ("month", "collection"))
    return (per_month.sort_index(ascending=False),
            per_collection.loc[[name for name in reversed(in_order) if name in per_collection.index]])


def jobs(con):
    """Queue jobs per task and status, with what they cost this month (USD)."""
    month = datetime.now(timezone.utc).strftime("%Y-%m-01")
    df = frame(con, "SELECT task, status, COUNT(*) AS jobs FROM jobs GROUP BY task, status")
    spent = frame(con, "SELECT task, COALESCE(SUM(cost), 0) AS usd_this_month, SUM(input_tokens) AS input_tokens, "
                       "SUM(output_tokens) AS output_tokens FROM jobs WHERE updated_at >= ? GROUP BY task", (month,))
    return df, spent


# The queue jobs (alias j), an LLM one with its mark (m); ITEM: what the job is about.
JOBS = f"jobs j LEFT JOIN marks m ON {spend.LLM_JOB} AND CAST(m.id AS TEXT) = j.item_key"
ITEM = "COALESCE('answer ' || m.answer_id, 'page text ' || m.text_id, j.item_key)"


def job_errors(con, limit=30):
    return frame(con, f"SELECT j.task, m.analysis, {ITEM} AS item, j.status, j.attempts, j.model, j.last_error, "
                      f"j.updated_at FROM {JOBS} WHERE j.last_error IS NOT NULL ORDER BY j.updated_at DESC LIMIT ?",
                 (limit,))


def batches(con, limit=30):
    return frame(con, "SELECT batch_id, task, model, n_jobs, status, request_counts, errors, submitted_at, polled_at, "
                      "finished_at FROM llm_batches ORDER BY submitted_at DESC LIMIT ?", (limit,))


def pages(con):
    """Pages by scraper status (NULL = not fetched yet)."""
    return frame(con, "SELECT COALESCE(status, 'not fetched') AS status, COUNT(*) AS pages FROM pages "
                      "GROUP BY COALESCE(status, 'not fetched') ORDER BY pages DESC")


def thin_pages(con):
    """Fetched pages whose current text is under SCRAPER["min_words"] words (no page analysis reads them): what the
    extraction and the rendered route couldn't get, or videos without subtitles, most cited first (aliases' answers
    included). html_kb: the stored page, gzipped."""
    return frame(con, "SELECT p.url, v.route, v.word_count AS words, LENGTH(v.html_gz) / 1024 AS html_kb, "
                      "(SELECT COUNT(DISTINCT s.answer_id) FROM sources s JOIN current_answers x "
                      " ON x.answer_id = s.answer_id JOIN pages a ON a.id = s.page_id "
                      " WHERE s.role = 'cited' AND COALESCE(a.alias_of, a.id) = p.id) AS answers "
                      "FROM pages p JOIN page_texts v ON v.id = p.current_text_id "
                      "WHERE p.status = 'ok' AND v.word_count < ? ORDER BY answers DESC, p.url",
                 (config.SCRAPER["min_words"],))


def logs(con, limit=50, start=0):
    return frame(con, "SELECT id, source, started_at, finished_at, status, summary FROM logs ORDER BY id DESC LIMIT ? OFFSET ?",
                 (limit, start))


def log(con, log_id):
    """One run with its whole output, or None."""
    row = con.execute("SELECT id, source, started_at, finished_at, status, summary, text FROM logs WHERE id = ?",
                      (log_id,)).fetchone()
    return row and dict(row)


def project(con, f=None):
    """What is said about the setup and the data, as one or, with filters, from their perspective: prompts
    (active, non-branded), our brands (ours: us; our_other_brands: the rest, under a brand) and the
    competitors, engines and providers with answers, ended collections and their answers, pages fetched, LLM outputs
    that count."""
    one = lambda sql: con.execute(sql).fetchone()[0]   # noqa: E731
    naming = config_tables.prompts_naming(con, f and f.perspective)
    brands = config_tables.brands(con)
    own = [b["name"] for b in sorted(brands, key=lambda b: (b["kind"] != "own", b["name"]))   # main first
           if b["kind"] in config_tables.OWN_KINDS]
    ours = [f.perspective] if f and f.perspective else own
    n, first, last = con.execute("SELECT COUNT(*), MIN(due_at), MAX(due_at) FROM collections "
                                 "WHERE ended_at IS NOT NULL").fetchone()
    return {
        "prompts": one("SELECT COUNT(*) FROM prompts WHERE active = 1"),
        "non_branded": sum(r[0] not in naming for r in con.execute("SELECT id FROM prompts WHERE active = 1")),
        "ours": ours,
        "our_other_brands": [b for b in own if b not in ours],
        "competitors": sum(b["kind"] == "competitor" for b in brands),
        "engines": [r[0] for r in con.execute("SELECT DISTINCT engine FROM current_answers ORDER BY engine")],
        "providers": [r[0] for r in con.execute("SELECT DISTINCT provider FROM collections ORDER BY provider")],
        "collections": n, "first_collected": first and first[:10], "last_collected": last and last[:10],
        "answers": one("SELECT COUNT(*) FROM current_answers WHERE has_answer = 1 AND ended_at IS NOT NULL"),
        "pages": one("SELECT COUNT(*) FROM pages"),
        "fetched": one("SELECT COUNT(*) FROM pages WHERE current_text_id IS NOT NULL"),
        "analysed": one("SELECT COUNT(*) FROM current_outputs"),
        "analyses": [r[0] for r in con.execute("SELECT name FROM current_analyses ORDER BY name")],
    }
