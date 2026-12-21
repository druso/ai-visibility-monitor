"""Operations: is the pipeline ready and running. The database check, the tick service's heartbeat, the readiness
checklist the Pipeline page gates its Start button on, collection runs, queue jobs, Azure batches, run logs. No
Streamlit."""
import time
from datetime import datetime, timedelta, timezone

import config
from dashboard.queries import frame
from storage import alerts, config_tables, db, spend

HEARTBEAT_MAX_AGE = timedelta(hours=2)    # the cron runs every 15 min; a tick can last ~1 h (LLM drain): older means it isn't running
UNKNOWN = "unknown until the tick service's first heartbeat (its keys are its own variables, not the dashboard's)"


def database(con):
    """The database this dashboard reads: backend, location (no password), server version, round-trip time, and the
    configuration rows seeded."""
    t = time.perf_counter()
    con.execute("SELECT 1").fetchone()
    ms = (time.perf_counter() - t) * 1000
    version = (con.execute("SELECT version()").fetchone()[0].split(" on ")[0] if db.is_postgres()
               else "SQLite " + con.execute("SELECT sqlite_version()").fetchone()[0])
    one = lambda sql: con.execute(sql).fetchone()[0]   # noqa: E731
    return {"postgres": db.is_postgres(), "location": db.location(), "version": version, "ms": round(ms, 1),
            "brands": one("SELECT COUNT(*) FROM brands"),
            "prompts": one("SELECT COUNT(*) FROM prompts WHERE active = 1"),
            "labels": one("SELECT COUNT(*) FROM domain_labels"),
            "analyses": one("SELECT COUNT(*) FROM analyses WHERE is_current = 1"),
            "switches": one("SELECT COUNT(*) FROM prompt_analyses"),
            "running": one("SELECT COUNT(DISTINCT pa.analysis) FROM prompt_analyses pa JOIN analyses a "
                           "ON a.name = pa.analysis AND a.is_current = 1"),
            "responses": one("SELECT COUNT(*) FROM responses")}


def _age(iso):
    try:
        return datetime.now(timezone.utc) - datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None


def checks(con):
    """The readiness checklist: [{check, ok, detail, required}]. Start is allowed when every required one is ok."""
    d = database(con)
    beat = config_tables.heartbeat(con)
    age = _age(beat["at"]) if beat else None
    keys = (beat or {}).get("keys", {})
    oxy = config.PROVIDERS["oxylabs"]
    oxy_spent = spend.spent(con, "oxylabs")
    out = [
        {"check": "Dashboard reaches the database", "ok": True, "required": True,
         "detail": f"{d['location']} · {d['version']} · {d['ms']} ms"},
        {"check": "The database is Postgres", "ok": d["postgres"], "required": True,
         "detail": "Postgres" if d["postgres"] else "SQLite: a local database, not the hosted one"},
        {"check": "Configuration seeded", "required": True,
         "ok": all(d[k] for k in ("brands", "prompts", "labels")),
         "detail": f"{d['brands']} brands, {d['prompts']} active prompts, {d['labels']} domain labels"},
        # Not required: an instance may run with no LLM analysis (docs/llm_analysis.md).
        {"check": "LLM analyses", "required": False, "ok": bool(d["running"]),
         "detail": f"{d['analyses']} analyses, {d['switches']} analysis switches, {d['running']} running"
                   if d["running"] else
                   f"{d['analyses']} analyses, none switched on for a prompt: collection and text-search figures only"
                   if d["analyses"] else "no LLM analysis: collection and text-search figures only"},
        {"check": "Tick service is running (heartbeat in the last 2 hours)", "required": True,
         "ok": bool(beat) and age is not None and age < HEARTBEAT_MAX_AGE,
         "detail": (f"last heartbeat {beat['at']} ({int(age.total_seconds() // 60)} min ago), service "
                    f"{beat.get('service') or '?'}, commit {(beat.get('commit') or '?')[:7]}") if beat
                   else "no heartbeat yet: the cron service hasn't run against this database"},
        {"check": "Tick service uses this same database", "required": True,
         "ok": bool(beat) and beat.get("database") == d["location"],
         "detail": f"tick: {beat.get('database')}" if beat else "unknown until the first heartbeat"},
        {"check": "Tick service has the Oxylabs key", "required": True, "ok": bool(keys.get("oxylabs")),
         "detail": UNKNOWN if not beat else
                   "oxylab_key set" if keys.get("oxylabs") else "oxylab_key missing on the tick service"},
        {"check": "Tick service has the Azure OpenAI settings", "required": True,
         "ok": bool(keys.get("azure_endpoint") and keys.get("azure_key")),
         "detail": UNKNOWN if not beat else ", ".join(
             f"{env} {'set' if keys.get(k) else 'missing'}"
             for k, env in (("azure_endpoint", "AZURE_OPENAI_ENDPOINT"), ("azure_key", "AZURE_API_KEY")))},
        {"check": "Oxylabs budget left", "required": True, "ok": oxy_spent < oxy["budget"],
         "detail": f"estimated {spend.fmt('oxylabs', oxy_spent)} spent of {spend.fmt('oxylabs', oxy['budget'])} "
                   "(config.PROVIDERS)"},
        # Not required: only a running pipeline makes the call that clears it.
        {"check": "No provider rejected its key or used up its quota", "required": False,
         "ok": not (rejected := alerts.rejected_keys(con)),
         "detail": "; ".join(f"{p}: {v.get('reason', 'key rejected')} since {v['since'][:16]} (last {v['last'][:16]}): "
                             f"{v['error']}" for p, v in rejected.items()) or "every call so far was accepted"},
        {"check": "Bright Data not collected", "required": False, "ok": not keys.get("brightdata"),
         "detail": UNKNOWN if not beat else "brightdata_key not set on the tick service" if not keys.get("brightdata")
                   else "brightdata_key is set: the tick collects Bright Data too"},
    ]
    return out


def ready(checks_):
    return all(c["ok"] for c in checks_ if c["required"])


def status(con):
    """{enabled, collect_every_days, last_collection (the current slot), next_collection, heartbeat, rejected_keys}."""
    row = con.execute("SELECT last_started FROM scheduler_state WHERE task = 'collect'").fetchone()
    last = row[0] if row else None
    every = config_tables.collect_every_days(con)
    nxt = (datetime.fromisoformat(last) + timedelta(days=every)).isoformat(timespec="minutes") if last else None
    return {"enabled": config_tables.scheduler_enabled(con), "collect_every_days": every, "last_collection": last,
            "next_collection": nxt, "heartbeat": config_tables.heartbeat(con), "rejected_keys": alerts.rejected_keys(con)}


def runs(con, limit=10):
    return frame(con, "SELECT id, run_date, provider, status, started_at, finished_at, n_jobs, n_failed FROM runs "
                      "ORDER BY id DESC LIMIT ?", (limit,))


def responses(con, run_id):
    """A run's answers by engine and status."""
    return frame(con, "SELECT engine, status, COUNT(*) AS n FROM responses WHERE run_id = ? GROUP BY engine, status",
                 (run_id,))


def jobs(con):
    """Queue jobs per task and status, with this month's spend (in each task's unit)."""
    month = datetime.now(timezone.utc).strftime("%Y-%m-01")
    df = frame(con, "SELECT task, status, COUNT(*) AS jobs FROM jobs GROUP BY task, status")
    spent = frame(con, "SELECT task, COALESCE(SUM(cost), 0) AS spent, SUM(input_tokens) AS input_tokens, "
                       "SUM(output_tokens) AS output_tokens FROM jobs WHERE updated_at >= ? GROUP BY task", (month,))
    return df, spent


def job_errors(con, limit=30):
    return frame(con, "SELECT task, item_key, status, attempts, model, last_error, updated_at FROM jobs "
                      "WHERE last_error IS NOT NULL ORDER BY updated_at DESC LIMIT ?", (limit,))


def batches(con, limit=30):
    return frame(con, "SELECT batch_id, task, model, n_jobs, status, request_counts, errors, submitted_at, polled_at, "
                      "finished_at FROM llm_batches ORDER BY submitted_at DESC LIMIT ?", (limit,))


def pages(con):
    """Pages by scraper status (NULL = not fetched yet)."""
    return frame(con, "SELECT COALESCE(status, 'not fetched') AS status, COUNT(*) AS pages FROM pages "
                      "GROUP BY COALESCE(status, 'not fetched') ORDER BY pages DESC")


def logs(con, limit=50):
    return frame(con, "SELECT id, source, started_at, finished_at, status, summary FROM logs ORDER BY id DESC LIMIT ?",
                 (limit,))


def log_text(con, log_id):
    row = con.execute("SELECT text FROM logs WHERE id = ?", (log_id,)).fetchone()
    return row[0] if row else None


def project(con):
    """What the landing page says about the setup and the data: prompts (active, non-branded), our brands and the
    competitors, engines and providers with answers, collections, answers, pages fetched, LLM results."""
    one = lambda sql: con.execute(sql).fetchone()[0]   # noqa: E731
    brands = config_tables.brands(con)
    return {
        "prompts": one("SELECT COUNT(*) FROM prompts WHERE active = 1"),
        "non_branded": one("SELECT COUNT(*) FROM prompts WHERE active = 1 AND branded = 0"),
        "ours": [b["name"] for b in sorted(brands, key=lambda b: (b["kind"] != "own", b["name"]))   # main first
                 if b["kind"] in config_tables.OWN_KINDS],
        "competitors": sum(b["kind"] == "competitor" for b in brands),
        "engines": [r[0] for r in con.execute("SELECT DISTINCT engine FROM responses ORDER BY engine")],
        "providers": [r[0] for r in con.execute("SELECT DISTINCT provider FROM runs ORDER BY provider")],
        "runs": one("SELECT COUNT(*) FROM runs"),
        "first_run": one("SELECT MIN(run_date) FROM runs"),
        "last_run": one("SELECT MAX(run_date) FROM runs"),
        "answers": one("SELECT COUNT(*) FROM responses WHERE status = 'done'"),
        "pages": one("SELECT COUNT(*) FROM pages"),
        "fetched": one("SELECT COUNT(*) FROM pages WHERE current_version_id IS NOT NULL"),
        "analysed": one("SELECT COUNT(*) FROM analysis_results"),
        "analyses": [r[0] for r in con.execute("SELECT name FROM analyses WHERE is_current = 1 ORDER BY name")],
    }
