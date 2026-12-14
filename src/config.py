"""Settings we choose (facts about each service live in its connector, src/connectors/). Brands, prompts and domain
labels live in the database (storage/config_tables.py): the files of the configuration folder only seed empty tables.
An instance overrides the settings below in its configuration folder's settings.yaml (docs/configuration.md)."""

import json
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent          # the code's root: src/, .env
DATA_DIR = Path(os.environ.get("GEO_DATA_DIR") or ROOT / "data")   # git-ignored: database, logs, raw responses
DB_PATH = Path(os.environ.get("GEO_DB") or DATA_DIR / "geo.db")
# The instance's configuration folder: what it tracks and how (docs/configuration.md). Every file in it is optional:
# without seeds the tables start empty and are filled in the dashboard's Configuration page.
CONFIG_DIR = Path(os.environ.get("GEO_CONFIG_DIR") or ROOT / "config")
PROMPTS_FILE = CONFIG_DIR / "prompts.csv"              # seed of prompts
DOMAIN_TYPES_FILE = CONFIG_DIR / "domain_types.csv"    # seed of domain_labels: domain types and owners
BRANDS_FILE = CONFIG_DIR / "brands.json"               # seed of brands
ANALYSES_DIR = CONFIG_DIR / "analyses"                 # the LLM analyses, one folder each (docs/llm_analysis.md)
SETTINGS_FILE = CONFIG_DIR / "settings.yaml"           # overrides of the settings in this file
ENV_FILE = ROOT / ".env"


def secret(name):
    """A secret from the environment (as in Docker, where .env is passed as env vars) or from .env. None if unset."""
    value = os.environ.get(name) or os.environ.get(name.upper())
    if not value and ENV_FILE.exists():
        from dotenv import dotenv_values
        env = dotenv_values(ENV_FILE)
        value = env.get(name) or env.get(name.upper())
    return value.strip() if value else None


# Postgres connection URL (postgresql://user:password@host:port/db?sslmode=require). Unset = the SQLite file DB_PATH.
# DATABASE_URL set but empty in the environment overrides .env and forces SQLite (tests, local copies).
DATABASE_URL = (os.environ["DATABASE_URL"].strip() or None) if "DATABASE_URL" in os.environ else secret("DATABASE_URL")

LOCATIONS = ["US"]  # country codes the engines answer from (one collection job per prompt, engine and location)
SAMPLES_PER_PROMPT = 1
MAX_ATTEMPTS = 5    # per collection job, the first included: collect.py --retry-failed stops after this
POLL_ERROR_GRACE_S = 2 * 3600   # a collection job whose polls keep failing (network, HTTP 5xx) this long after it was
                                 # submitted is failed as 'unanswered', so --retry-failed sends it again

ENGINES = ["chatgpt", "gemini", "google_ai_overview", "google_ai_mode"]   # Perplexity isn't collected: docs/providers.md

# Scraping providers that collect the answers, and the budget each may spend. Collection (collect.py, the tick)
# runs every provider here whose key is set (each as its own run per day, so the dashboard can switch between them)
# and skips one whose estimated spend (storage/spend.py: spent_outside_db + price x jobs in the database) plus the
# new run would exceed its budget. Amounts are in the provider's unit (connectors/<provider>.py: UNIT, PRICES;
# endpoints and datasets live there too).
PROVIDERS = {
    "oxylabs": {
        "budget": 5.00,             # USD, all-time (an estimate: storage/spend.py)
        "spent_outside_db": 0.00,   # spent before the database's first response
    },
    "brightdata": {
        "budget": 5000,             # credits, all-time (an estimate: storage/spend.py)
        "spent_outside_db": 0,      # spent outside the pipeline, not in the database
    },
}

# Brands to find in answers, as they seed an empty `brands` table: name -> (kind, regexes), matching case-insensitive.
# After the seed the database is the source of truth (edited in the app); brands.json is its download format.
BRANDS = ({name: (b["kind"], b["patterns"]) for name, b in json.loads(BRANDS_FILE.read_text(encoding="utf-8")).items()}
          if BRANDS_FILE.exists() else {})


# Generic groups of domain types (analysis/domains.py TYPES), so views and action rules never use an industry type.
# Official and reseller sites are shown by owner (ours / competitor / third party) instead. The source_details view
# holds the same mapping in SQL (a test checks they agree).
DOMAIN_TYPE_GROUPS = {
    "editorial": "editorial", "local_guide": "editorial", "blog": "editorial",
    "review": "review", "forum": "forum", "social": "social", "institution": "reference",
    "booking": "commerce", "tour_operator": "commerce", "transport": "commerce",
    "official": "official", "reseller": "reseller", "other": "other", "unclassified": "other",
}


# ---- Tick (src/tick.py, a cron service every 15 minutes) ---------------------------------------------------------------
# The on/off switch is in the database (setting `scheduler`, storage/config_tables.py), started and paused from the
# dashboard's Pipeline page. Off (the seed), a tick records its heartbeat and re-derives past data after a code change
# (collection/derived.py), nothing else: no collection, no queue work, no API spend. `tick.py --force` ignores it.

# A tick starts a collection when its slot is due: the last slot + collect_every_s, less tick.SLACK (at once if there
# has been none; docs/deployment.md, "The tick"). Every tick retries the latest run's failed jobs (up to MAX_ATTEMPTS).
SCHEDULE = {
    "collect_every_s": 7 * 24 * 3600,     # weekly: the default; the app's setting `schedule` (Configuration › Schedule)
}

TICK = {
    "time_budget_s": 600,     # stop claiming queue jobs after this; the next tick carries on
    "collect_poll_s": 300,    # poll pending collection jobs this long; later ticks fetch the rest
    "lease_s": 1800,          # a job left running this long by a tick that died is queued again
    "llm_drain_s": 3000,      # then stay this long at most while LLM batches are out, to send the next ones as room
                              # frees (longer than the 15-minute cron: Railway skips a run while the last one is going)
    "llm_poll_s": 60,         # how often the drain checks the batches
    "llm_sync_s": 180,        # in the main phase, sync LLM work (jobqueue.work_pool) stops claiming after this per
                              # task, so a sync backlog leaves fetch_page its share of time_budget_s; the drain
                              # carries on with it
}

# ---- Queue tasks (src/jobqueue.py, src/tasks/) ----------------------------------------------------------------
# Rules per task; the code is registered by the module named in the comment. Defaults in jobqueue.DEFAULTS:
#   mode          "sync" (a pool of parallel calls, jobqueue.work_pool) or "batch" (submit a group, poll it in later
#                 ticks); an LLM analysis whose `models` has only `sync` runs sync whatever the task's mode
#   max_attempts  attempts per job, the first included; backoff_s: wait before a retry, doubled each time
#   limit         jobs claimed per tick (None = no cap); batch_size: jobs per claim in batch mode
#   budget, unit  cap on the task's spend per calendar month (UTC), in `unit`; None = no cap. The task pauses when
#                 it is reached; a batch already submitted still counts once collected.
#   reanalyse     True = a new task version (prompt or schema change) queues again the items an older one did
TASKS = {
    # src/tasks/analyse.py: the LLM analyses (analyses/<name>/), one job per analysis x answer / page version, through
    # Azure OpenAI. Secrets in .env / the environment: AZURE_OPENAI_ENDPOINT (the
    # https://<resource>.openai.azure.com/openai/v1 endpoint) and AZURE_API_KEY. Models are Azure deployment names:
    # batch ones need a GlobalBatch SKU. An analysis's own `models` (analysis.yaml) override these. Attempt 1 uses the
    # first model, each retry the next one (the last is reused), so a model-specific failure doesn't repeat. Which
    # items: the analyses switched on per prompt (table prompt_analyses), from the day each was switched on.
    "analyse_answer": {
        "mode": "batch",                  # 24 h window; fine at weekly volume
        "max_attempts": 3,
        "batch_size": 10_000,             # per Azure batch file (limit 100,000 / 200 MB)
        "budget": 3_000_000,              # tokens a month; ~2.1k per answer on gpt-4.1-mini
        "reanalyse": True,                # a new analysis version re-analyses earlier items
        "unit": "tokens",
        "batch_models": ["gpt-4.1-mini-global-batch"],   # the evaluated model; others after their own eval
        "sync_models": ["gpt-4.1-mini-global-standard"],
    },
    "analyse_page": {
        "mode": "batch",
        "max_attempts": 3,
        "batch_size": 10_000,
        "budget": 10_000_000,             # tokens a month; 2–12k per page and analysis
        "reanalyse": True,                # a new analysis version re-analyses earlier items
        "unit": "tokens",
        "batch_models": ["gpt-4.1-mini-global-batch"],   # the evaluated model; others after their own eval
        "sync_models": ["gpt-4.1-mini-global-standard"],
    },
    # src/tasks/fetch_page.py: fetch the pages answers cite or link (one job per page and due date). "batch" here means
    # each claimed group is fetched in parallel (SCRAPER["workers"]) and finished at once; nothing is left waiting.
    "fetch_page": {
        "mode": "batch",
        "batch_size": 40,                 # pages per claim; the tick checks its time budget between claims
        "limit": 1000,                    # pages per tick
        "max_attempts": 2,                # queue retries are for crashes only: fetch errors are recorded on the
                                          # page and retried by the sweep (SCRAPER["retry_after_days"])
        "budget": 1.50,                   # Oxylabs page fetches, USD a month (also counted in storage.spend.spent());
                                          # a run whose pages are all new: ~$0.23
        "unit": "USD",
    },
}

# The page scraper (src/tasks/fetch_page.py, src/scraping/). The scrape list is pages cited or inline (not only
# listed) in answers from runs on or after `since`, minus aliases and skipped hosts.
SCRAPER = {
    "since": "1970-01-01",                # ISO date: only answers from runs on or after it (default: all)
    # No scheduled refetch: a fetched page is done; refetch by hand (scraper.py --refetch-page,
    # --versions to compare). A scheduled refetch of a dynamic page would make a new version and a new LLM analysis.
    "retry_after_days": [1, 3, 7],        # failed / blocked pages; then given up
    "workers": 5,
    "per_host_delay_s": 1.5,              # between direct requests to one host
    "timeout_s": 15,                      # direct route; Oxylabs gets oxylabs_timeout_s
    "oxylabs_timeout_s": 180,
    "max_redirects": 5,
    "max_bytes": 5_000_000,
    "min_words": 50,                      # less main text = extraction failed or a JavaScript page: try oxylabs_js
    "max_oxylabs_per_run": 200,           # Oxylabs requests per tick or CLI run
    "location": "US",                     # Oxylabs routes: the engines answer as US users
    "routes": ["direct", "oxylabs", "oxylabs_js"],   # escalation order
    "domain_routes": {"tripadvisor.com": "oxylabs_js", "reddit.com": "oxylabs"},   # start there; learned ones in `domains`
    "skip_hosts": ["facebook.com", "instagram.com", "tiktok.com", "youtube.com", "youtu.be", "x.com", "twitter.com",
                   "linkedin.com", "pinterest.com", "threads.net"],
    "user_agents": [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:144.0) Gecko/20100101 Firefox/144.0",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15",
    ],
}

# Request parameters per model family, matched on the deployment name's prefix. A parameter a model doesn't
# accept fails every request with HTTP 400: reasoning models take max_completion_tokens (its budget includes
# the hidden reasoning) and no temperature; the others take max_tokens.
LLM_MODELS = {
    "gpt-5": {"max_completion_tokens": 8000, "reasoning_effort": "low"},
    "gpt-6": {"max_completion_tokens": 8000, "reasoning_effort": "low"},   # gpt-6-luna: no batch deployment, sync only
    "gpt-4.1": {"max_tokens": 2000, "temperature": 0},
}

# Azure's enqueued-token limit per global batch deployment: the input tokens of every batch of a deployment that has
# not ended count against it, whichever task sent it (both LLM tasks share gpt-4.1-mini-global-batch). A submission
# over it is refused (`token_limit_exceeded`), so tasks/llm.py sends only what fits and leaves the rest queued for a
# later tick; a refusal anyway halves the batch and tries again. The numbers are our ceiling, kept 20% under the
# deployment's quota on Azure (gpt-4.1-mini-global-batch: 250K); raise them only after raising the quota. A job's
# tokens are estimated as its request line's length / chars_per_token (measured 3.3-3.9 on real requests:
# the estimate errs high).
LLM_BATCH = {
    "chars_per_token": 3.0,
    "enqueued_tokens": {"gpt-4.1-mini-global-batch": 200_000},   # Azure quota 250K
    "default_enqueued_tokens": 200_000,
}

# Sync LLM calls (tasks/llm.py, through jobqueue.work_pool): requests in parallel per deployment, from its
# tokens-per-minute and requests-per-minute limits (x-ratelimit-* headers). gpt-6-luna-global-standard: 250K tokens
# and 250 requests a minute; 8 at a time on pages ran at ~266K tokens a minute with no refusal. A rate-limit refusal
# (HTTP 429) that comes through the client's own retries waits rate_waits (seconds, one after the other) without
# using an attempt; still refused, the job goes back to the queue and the pool halves (not below 1), then grows by
# one after grow_after successes in a row.
# USD per million tokens per Azure deployment (input, output), for the cost per item on Compare analyses only (the
# budgets count tokens). List prices: gpt-4.1-mini Global Standard and Global Batch (half); gpt-6-luna Global
# Standard from third-party price trackers (Dec 2026; no Microsoft page found), above 272k input tokens a request
# costs more, which ours never reach. A deployment missing here shows no $.
LLM_PRICES = {
    "gpt-4.1-mini-global-standard": {"input": 0.40, "output": 1.60},
    "gpt-4.1-mini-global-batch": {"input": 0.20, "output": 0.80},
    "gpt-6-luna-global-standard": {"input": 0.10, "output": 0.50},
}

LLM_SYNC = {
    "workers": {"gpt-6-luna-global-standard": 8},
    "default_workers": 4,                 # gpt-4.1-mini-global-standard: 8 at a time hit HTTP 429 in the eval
    "rate_waits": [15, 30, 60, 120],
    "grow_after": 20,
}


# ---- The instance's overrides (CONFIG_DIR/settings.yaml) ---------------------------------------------------------
# Each top-level key replaces or merges into the setting of the same name in capitals: a mapping merges key by key
# (a nested mapping too), anything else replaces. An unknown top-level key, provider or task stops the start, so a
# typo can't be ignored silently. docs/configuration.md, "settings.yaml".
OVERRIDABLE = ["LOCATIONS", "SAMPLES_PER_PROMPT", "MAX_ATTEMPTS", "ENGINES", "PROVIDERS", "SCHEDULE", "TICK", "TASKS",
               "SCRAPER", "LLM_MODELS", "LLM_BATCH", "LLM_PRICES", "LLM_SYNC"]
CLOSED = {"PROVIDERS", "TASKS"}   # their keys are fixed by the code: an override can't add one


class SettingsError(ValueError):
    """settings.yaml names a setting, provider or task that doesn't exist, or isn't a mapping."""


def _merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        return {**base, **{k: _merge(base[k], v) if k in base else v for k, v in over.items()}}
    return over


def apply_settings(path=SETTINGS_FILE, target=None):
    """Apply settings.yaml to this module's settings (or to `target`, a dict of them: tests). Returns what it set."""
    target = globals() if target is None else target
    if not Path(path).exists():
        return {}
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise SettingsError(f"{path}: expected a mapping of settings")
    for key, value in data.items():
        name = str(key).upper()
        if name not in OVERRIDABLE:
            raise SettingsError(f"{path}: unknown setting {key!r} (known: {', '.join(n.lower() for n in OVERRIDABLE)})")
        if name in CLOSED:
            if not isinstance(value, dict):
                raise SettingsError(f"{path}: {key} must be a mapping")
            unknown = [k for k in value if k not in target[name]]
            if unknown:
                raise SettingsError(f"{path}: unknown {key} entry {unknown[0]!r} (known: {', '.join(target[name])})")
        target[name] = _merge(target[name], value)
    return data


apply_settings()
