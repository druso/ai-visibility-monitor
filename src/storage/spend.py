"""What the pipeline spent, as recorded when each reply arrived: answers (responses.cost), page fetches and LLM jobs
(jobs.cost), redirect lookups (source_redirects.cost). Prices: config.PROVIDER_PRICES and config.LLM_PRICES."""
from datetime import datetime, timezone

import config
import connectors

LLM_JOB = "input_tokens + output_tokens > 0"   # the jobs that called Azure; the others are page fetches (Oxylabs)
UNCOUNTED = "cost IS NULL AND status IN ('done', 'no_answer', 'failed')"
IN_TOKENS = f"{LLM_JOB} AND cost = input_tokens + output_tokens"   # how LLM jobs were stored before costs were in USD


def unit(provider):
    return connectors.PROVIDERS[provider].UNIT


def fmt(provider, amount):
    return f"${amount:.2f}" if unit(provider) == "USD" else f"{amount:g} {unit(provider)}"


def charge(con, response_id, provider, engine, paid=True):
    """Add one finished attempt to an answer's cost: the engine's price, or 0 when the provider delivered nothing
    (neither charges for that). The caller commits."""
    con.execute("UPDATE responses SET cost = COALESCE(cost, 0) + ?, cost_unit = ? WHERE id = ?",
                (config.PROVIDER_PRICES[provider][engine] if paid else 0, unit(provider), response_id))


def jobs_this_month(con, llm):
    """USD the LLM jobs (llm=True) or the page fetches (False) cost this calendar month (UTC)."""
    month = datetime.now(timezone.utc).strftime("%Y-%m-01")
    return con.execute(f"SELECT COALESCE(SUM(cost), 0) FROM jobs WHERE {'' if llm else 'NOT '}({LLM_JOB}) "
                       "AND updated_at >= ?", (month,)).fetchone()[0]


def _priced():
    return [m for m, p in config.LLM_PRICES.items() if p["input"] or p["output"]]


def due(con):
    """Whether fill() has anything to do."""
    models = _priced()
    return bool(con.execute(f"SELECT 1 FROM responses WHERE {UNCOUNTED} LIMIT 1").fetchone()
                or con.execute(f"SELECT 1 FROM jobs WHERE {IN_TOKENS} LIMIT 1").fetchone()
                or models and con.execute(f"SELECT 1 FROM jobs WHERE {LLM_JOB} AND cost = 0 AND model IN "
                                          f"({','.join('?' * len(models))}) LIMIT 1", models).fetchone())


def fill(con):
    """Give a cost, at today's prices, to what has none: answers stored before costs were (one attempt each; a failed
    one without a reply cost nothing), LLM jobs whose cost was their token count, and LLM jobs whose deployment had no
    price until now (without one, 0). What has a cost keeps it. Commits. Returns how many rows."""
    n = 0
    for provider, prices in config.PROVIDER_PRICES.items():
        for engine in connectors.PROVIDERS[provider].ENGINES:
            n += con.execute(
                "UPDATE responses SET cost = CASE WHEN status = 'failed' AND raw_json IS NULL THEN 0 ELSE ? END, "
                f"cost_unit = ? WHERE {UNCOUNTED} AND engine = ? AND run_id IN (SELECT id FROM runs WHERE provider = ?)",
                (float(prices[engine]), unit(provider), engine, provider)).rowcount
    for model in _priced():
        p = config.LLM_PRICES[model]
        n += con.execute(f"UPDATE jobs SET cost = (input_tokens * ? + output_tokens * ?) / 1000000 "
                         f"WHERE model = ? AND ({IN_TOKENS} OR {LLM_JOB} AND cost = 0)",
                         (float(p["input"]), float(p["output"]), model)).rowcount
    n += con.execute(f"UPDATE jobs SET cost = 0 WHERE {IN_TOKENS}").rowcount
    con.commit()
    return n
