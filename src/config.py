"""Settings we choose (facts about each service live in its connector, src/connectors/). Brands, prompts and domain
labels live in the database (storage/config_tables.py): the files of the configuration folder only seed empty tables.
An instance overrides the settings below in its configuration folder's settings.yaml (docs/configuration.md)."""

import os
import re
import subprocess
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent          # the code's root: src/, .env

# Variables that name which database or which deployment, and the dashboard's passwords: with an instance folder they
# come from the environment or the instance's .env only, never from the core's .env (docs/configuration.md, "Several
# instances on one checkout").
INSTANCE_ONLY = ["DATABASE_URL", "RAILWAY_DB", "mcp_database_url", "mcp_service_database_url", "mcp_tokens",
                 "mcp_public_host", "accounts_database_url", "google_client_id", "google_client_secret",
                 "app_password", "admin_password"]
OFF = "off"   # a setting with this value is off: the lookup stops there (docs/configuration.md, "Secrets")


def locate(environ, root):
    """Where this run's configuration, data and .env files are: (config_dir, instance_dir, data_dir, db_path,
    env_files). The instance folder is GEO_CONFIG_DIR's parent unless that is `root` (then None: the core's own data/
    and .env, as in the Docker image). GEO_DATA_DIR and GEO_DB override the data folder and the SQLite file. The GEO_*
    variables are read from the environment only. docs/configuration.md, "Several instances on one checkout"."""
    root = Path(root)
    config_dir = Path(environ.get("GEO_CONFIG_DIR") or root / "config")
    instance_dir = config_dir.resolve().parent if environ.get("GEO_CONFIG_DIR") else None
    if instance_dir is not None and instance_dir.resolve() == root.resolve():
        instance_dir = None
    data_dir = Path(environ.get("GEO_DATA_DIR") or (instance_dir or root) / "data")
    db_path = Path(environ.get("GEO_DB") or data_dir / "geo.db")
    env_files = ([instance_dir / ".env"] if instance_dir else []) + [root / ".env"]
    return config_dir, instance_dir, data_dir, db_path, env_files


# CONFIG_DIR: the instance's configuration folder, what it tracks and how (docs/configuration.md). Every file in it is
# optional: without seeds the tables start empty and are filled in the dashboard's Configuration page.
# DATA_DIR (git-ignored): database, logs. ENV_FILES: the .env files secret() reads, in order.
CONFIG_DIR, INSTANCE_DIR, DATA_DIR, DB_PATH, ENV_FILES = locate(os.environ, ROOT)
PROMPTS_FILE = CONFIG_DIR / "prompts.csv"              # seed of prompts
DOMAIN_TYPES_FILE = CONFIG_DIR / "domain_types.csv"    # seed of domain_labels: domain types and owners
BRANDS_FILE = CONFIG_DIR / "brands.json"               # seed of brands
ANALYSES_DIR = CONFIG_DIR / "analyses"                 # the LLM analyses, one folder each (docs/llm_analysis.md)
SETTINGS_FILE = CONFIG_DIR / "settings.yaml"           # overrides of the settings in this file


def present(path):
    """Whether a folder has this file. One that can't be looked at counts: reading it says why."""
    try:
        return Path(path).exists()
    except OSError:
        return True


def _from_file(path, name):
    if not path.exists():
        return None
    from dotenv import dotenv_values
    env = dotenv_values(path)
    return env.get(name) or env.get(name.upper())


def source(name):
    """Where secret(name) comes from: (value, 'environment' | 'instance .env' | 'core .env' | None). Lookup order:
    the environment, the instance's .env, the core's .env (not for INSTANCE_ONLY names when there is an instance
    folder); an empty value counts as unset. The value `off` (any case) stops the lookup: (None, 'off (<where>)').
    docs/configuration.md, "Secrets" and "Several instances on one checkout"."""
    found = [(os.environ.get(name) or os.environ.get(name.upper()), "environment")]
    files = list(zip(ENV_FILES, ["instance .env", "core .env"] if len(ENV_FILES) > 1 else ["core .env"]))
    if len(files) > 1 and name.lower() in {n.lower() for n in INSTANCE_ONLY}:
        files = files[:1]
    for value, label in found + [(_from_file(path, name), label) for path, label in files]:
        if value and value.strip():
            if value.strip().lower() == OFF:
                return None, f"off ({label})"
            return value.strip(), label
    return None, None


def secret(name):
    """A secret from the environment (as in Docker, where .env is passed as env vars) or the .env files. None if
    unset."""
    return source(name)[0]


@lru_cache(maxsize=1)
def core_version():
    """The version of the core that runs: GEO_CORE_VERSION, which a released image carries (Dockerfile); else, in a
    checkout, git's description of its commit; else "unreleased". Only the checkout's own repository is asked, never one
    around it or the one a git hook names (GIT_DIR). Read once per process. docs/deployment.md, "The image"."""
    if version := os.environ.get("GEO_CORE_VERSION", "").strip():
        return version
    if (ROOT / ".git").exists():   # a folder, or a worktree's file
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        try:
            out = subprocess.run(["git", "-C", str(ROOT), "describe", "--tags", "--always"], env=env, timeout=5,
                                 capture_output=True, encoding="utf-8", errors="replace")
        except (OSError, subprocess.SubprocessError):   # no git, or no reply in time
            return "unreleased"
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    return "unreleased"


# Postgres connection URL (postgresql://user:password@host:port/db?sslmode=require). Unset = the SQLite file DB_PATH.
# DATABASE_URL set but empty in the environment overrides the .env files and forces SQLite (tests, local copies).
DATABASE_URL = (os.environ["DATABASE_URL"].strip() or None) if "DATABASE_URL" in os.environ else secret("DATABASE_URL")

LOCATIONS = ["US"]  # the country the engines answer from, one code: no figure tells two countries apart
SAMPLES_PER_PROMPT = 1
MAX_ATTEMPTS = 5    # per reply, the first included; then it is failed
POLL_ERROR_GRACE_S = 2 * 3600   # a reply whose polls keep failing (network, HTTP 5xx) this long after it was sent counts
                                 # as a failed attempt, and is sent again
REPLY_WAIT_S = 24 * 3600        # so does one the provider hasn't given by then, whatever the polls say

ENGINES = ["chatgpt", "gemini", "google_ai_overview", "google_ai_mode"]   # Perplexity isn't collected: docs/providers.md

# The perspective the dashboard and the MCP server open on: one of our brands' names (kind own or own_property), or
# None = our brands as one. Readers can still switch. Checked when read (config_tables.default_perspective()): a name
# that isn't one of our brands stops the dashboard's pages and the MCP tools. docs/configuration.md, "settings.yaml".
PERSPECTIVE = None

# Scraping providers that collect the answers. Collection (collect.py, the tick) runs every provider here whose key is
# set, each its own collection, so the dashboard can switch between them. What they spend is recorded, never
# limited: a used-up account waits for a new key (storage/alerts.py). Endpoints and datasets: connectors/<provider>.py.
PROVIDERS = ["oxylabs", "brightdata"]

# What each request costs, in the provider's unit (connectors/<provider>.py UNIT: Oxylabs USD, Bright Data credits).
# Their replies carry no cost, so it is recorded from here when the reply arrives (replies.cost, jobs.cost of
# fetch_page, reply_redirects.cost); a changed price counts from then on. Oxylabs: list prices for ChatGPT, Gemini
# and AI Overview; AI Mode assumed to cost the same as ChatGPT; page prices are estimates (docs/providers.md, "Prices").
PROVIDER_PRICES = {
    "oxylabs": {"chatgpt": 0.0015, "gemini": 0.0015, "google_ai_overview": 0.00135, "google_ai_mode": 0.0015,
                "page": 0.001, "page_js": 0.002},                                              # per answer, per page
    "brightdata": {"chatgpt": 1, "gemini": 1, "google_ai_overview": 1, "google_ai_mode": 1},   # per record
}

# ---- What the instance declares: its site types and its industry's words ------------------------------------------
# The core has no list of categories. A site's type (domain_labels.type) is one the instance declares in settings.yaml,
# `domain_types`: {type: {"group": the group the figures show it under, "role": optional}}. The code asks only for a
# type's role, and there is one per behaviour that needs it:
#   official      the business's own site: with a brand of ours it is "ours", with a competitor's "competitor"
#   reseller      sells a tracked brand (its brand column): not a page to get onto; the action "Reseller cited"
#   forum         its pages are threads
#   social        its pages are posts and videos
#   institution   given to government and education suffixes; not a page a brand gets onto
#   unclassified  no label and no rule: the labelling worklist
# Each role is also a type, of the same name, that is always there: the rules of analysis/domains.py assign some of
# them, and an instance that declares nothing has these. docs/configuration.md, "Site types".
UNCLASSIFIED = "unclassified"
ROLES = ("official", "reseller", "forum", "social", "institution", UNCLASSIFIED)
OTHER_GROUP = "other"         # the group of what has no declared type
ROLE_TYPES = {r: {"group": OTHER_GROUP if r == UNCLASSIFIED else r, "role": r} for r in ROLES}
DOMAIN_TYPES = ROLE_TYPES

# Words of the instance's industry, added to the page-type rules true of any site (analysis/pages.py). Plain words, not
# patterns. docs/configuration.md, "Page-type words".
PAGE_WORDS = {
    "product_paths": [],      # a path segment that is one, or starts with it and "-", makes a page a product page
    "product_schemas": [],    # schema.org types of what the industry sells, next to Product and Offer
    "listing_nouns": [],      # what a ranking title counts: "the most … <noun>", "7 … <noun>"
    "listing_verbs": [],      # "10 … to <verb>"
}


def role(type_):
    """The role of a domain type, or None: a type without one, one that isn't declared, no type."""
    return DOMAIN_TYPES.get(type_, {}).get("role")


def types_with(*roles):
    """The domain types that have one of these roles."""
    return [t for t, d in DOMAIN_TYPES.items() if d["role"] in roles]


def type_groups():
    """The groups the figures split third-party sites into, in the order the types are declared, `other` last. Not
    those of official and reseller sites, which are shown by owner."""
    by_owner = types_with("official", "reseller")
    groups = dict.fromkeys(d["group"] for t, d in DOMAIN_TYPES.items() if t not in by_owner)
    return [g for g in groups if g != OTHER_GROUP] + [OTHER_GROUP]


# ---- Tick (src/tick.py, a cron service every 15 minutes) ---------------------------------------------------------------
# The on/off switch is in the database (setting `scheduler`, storage/config_tables.py), started and paused from the
# dashboard's Pipeline page. Off (the seed), a tick records its heartbeat and brings what a code change moved up to date
# (page keys, costs), nothing else: no collection, no queue work, no API spend. `tick.py --force` ignores it.

# When a tick opens a collection (storage/schedule.py; docs/deployment.md, "The tick"). The app's setting `schedule`
# (Configuration › Schedule) wins over it. What failed is sent again by the next tick, up to MAX_ATTEMPTS.
SCHEDULE = {
    "every": "7 days",   # "<n> hours" or "<n> days" (interval()), at least 1 hour
    "start": None,       # the time the intervals count from (moment()); None: the first collection opens at once, and
                         # its time is kept as the setting's
}

TICK = {
    "time_budget_s": 600,     # stop claiming queue jobs after this; the next tick carries on
    "collect_poll_s": 300,    # poll pending collection jobs this long; later ticks fetch the rest
    "redirects_s": 180,       # look up Google's source redirects this long; later ticks do the rest
    "requests_s": 180,        # work on what was asked again of the past this long (src/past.py); later ticks go on
    "lease_s": 1800,          # a job left running this long by a tick that died is queued again
    "llm_drain_s": 3000,      # then stay this long at most while LLM batches are out, to send the next ones as room
                              # frees (longer than the 15-minute cron: Railway skips a run while the last one is going)
    "llm_poll_s": 60,         # how often the drain checks the batches
    "llm_sync_s": 180,        # in the main phase, sync LLM work (jobqueue.work_pool) stops claiming after this per
                              # task, so a sync backlog leaves fetch_page its share of time_budget_s; the drain
                              # carries on with it
}

# ---- Queue tasks (src/jobqueue.py, src/tasks/) ----------------------------------------------------------------
# Rules per task; the code is registered by the module named in the comment. A task without a rule has those of
# TASK_DEFAULTS:
#   mode          "sync" (a pool of parallel calls, jobqueue.work_pool) or "batch" (submit a group, poll it in later
#                 ticks); an LLM analysis whose `models` has only `sync` runs sync whatever the task's mode
#   max_attempts  attempts per job, the first included; backoff_s: seconds before the first retry, doubled for each
#                 further one, whatever the failure (docs/llm_analysis.md, "On the queue")
#   limit         jobs claimed per tick (None = no cap); batch_size: jobs per claim in batch mode
TASK_DEFAULTS = {"mode": "sync", "max_attempts": 3, "backoff_s": 0, "limit": None, "batch_size": 1000}
TASKS = {
    # src/tasks/analyse.py: the LLM analyses (analyses/<name>/), one job per analysis x answer / page version, through
    # Azure OpenAI. Secrets in .env / the environment: AZURE_OPENAI_ENDPOINT (the
    # https://<resource>.openai.azure.com/openai/v1 endpoint) and AZURE_API_KEY. Models are Azure deployment names:
    # batch ones need a GlobalBatch SKU. An analysis's own `models` (analysis.yaml) override these. Attempt 1 uses the
    # first model, each retry the next one (the last is reused), so a model-specific failure doesn't repeat. Which
    # items: storage/marks.py.
    "analyse_answer": {
        "mode": "batch",                  # 24 h window; fine at weekly volume
        "max_attempts": 3,
        "backoff_s": 1800,                # tries about 0, 30 and 90 minutes after the first failure
        "batch_size": 10_000,             # per Azure batch file (limit 100,000 / 200 MB)
        "batch_models": ["gpt-4.1-mini-global-batch"],   # the evaluated model; others after their own eval
        "sync_models": ["gpt-4.1-mini-global-standard"],
    },
    "analyse_page": {
        "mode": "batch",
        "max_attempts": 3,
        "backoff_s": 1800,
        "batch_size": 10_000,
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
    },
}

# Web requests outside the answers' collection: Google's source redirects (REDIRECTS) and cited pages (SCRAPER). Each
# has the same two keys:
#   proxy         when a request goes through Oxylabs (paid) instead of straight from this machine: "never";
#                 "fallback": when the direct request is refused or fails; "first": before the direct one, which is
#                 then the fallback
#   obey_robots   leave alone what the site's robots.txt disallows, on either route (not asked of a page that a site
#                 method reads: SCRAPER["site_methods"])
# Google's source redirects (src/collection/redirects.py): AI Mode's sources are google.com/goto links. Google's
# robots.txt disallows them: with obey_robots they are not looked up, and those answers lack these sources.
REDIRECTS = {
    "proxy": "fallback",
    "obey_robots": True,
}
REDIRECT_ATTEMPTS = 3   # per redirect, one a tick; a core constant, not a setting

# Source health per engine (src/storage/health.py): a collection whose answers lose their sources against the engine's
# own earlier ones, or whose replies can't be read. Core constants, not settings.
SOURCE_HEALTH = {
    "baseline_runs": 4,     # earlier collections whose median is the baseline
    "min_runs": 2,          # of them, needed to judge a fall (one with no sources needs one)
    "min_answers": 10,      # answers a collection needs to be judged, or to count in a baseline
    "fall": 0.65,           # flagged under this share of the baseline (with sources, or sources per answer)
    "min_share": 0.2,       # judged only if it usually cites in at least this share of answers
}

# The page scraper (src/tasks/fetch_page.py, src/scraping/). The scrape list is pages cited (not only listed)
# in answers of collections on or after `since`, minus aliases and skipped hosts (less what a site method reads).
SCRAPER = {
    "since": "1970-01-01",                # ISO date: only answers collected on or after it (default: all)
    # A page that a new collection cites is fetched again once its last successful fetch is this many days old (UTC
    # dates); None or "never": only by hand. refetch_domains overrules it per domain, subdomains included, the most
    # specific entry first: {"news.example": 7, "archive.example": "never"} (docs/configuration.md, "Fetching again").
    "refetch_days": None,
    "refetch_domains": {},
    "retry_after_days": [1, 3, 7],        # failed / blocked pages; then given up
    "workers": 5,
    "per_host_delay_s": 1.5,              # between direct requests to one host
    "timeout_s": 15,                      # direct route; Oxylabs gets oxylabs_timeout_s
    "oxylabs_timeout_s": 180,
    "max_redirects": 5,
    "max_bytes": 5_000_000,
    "min_words": 50,                      # less main text = a thin page (a JavaScript page, a bot or paywall page):
                                          # try oxylabs_js; page analyses skip it; listed on the Pipeline page
    "max_oxylabs_per_run": 200,           # Oxylabs requests per tick or CLI run: a guard against a runaway bug
    "location": "US",                     # Oxylabs routes: the engines answer as US users
    "proxy": "fallback",                  # never | fallback | first (above)
    "obey_robots": True,
    # Sites read in their own way (src/scraping/sites.py): the provider that reads each, or "off". They need an Oxylabs
    # key. Turning reddit on means not obeying Reddit's robots.txt (docs/configuration.md, "Site methods").
    "site_methods": {"youtube": "oxylabs", "reddit": "off"},
    "domain_routes": {"reddit.com": "oxylabs"},   # start there; learned ones in `domains`; an instance adds its own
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
LLM_SYNC = {
    "workers": {"gpt-6-luna-global-standard": 8},
    "default_workers": 4,                 # gpt-4.1-mini-global-standard: 8 at a time hit HTTP 429 in the eval
    "rate_waits": [15, 30, 60, 120],
    "grow_after": 20,
}

# USD per million tokens per Azure deployment (input, output): what an LLM job costs (jobs.cost, from the token counts
# of Azure's replies). List prices: gpt-4.1-mini Global Standard and Global Batch (half); gpt-6-luna Global Standard
# from third-party price trackers (Dec 2026; no Microsoft page found), above 272k input tokens a request costs more,
# which ours never reach. A deployment missing here has no known cost: the Pipeline page says so, since the monthly
# limit can't count it.
LLM_PRICES = {
    "gpt-4.1-mini-global-standard": {"input": 0.40, "output": 1.60},
    "gpt-4.1-mini-global-batch": {"input": 0.20, "output": 0.80},
    "gpt-6-luna-global-standard": {"input": 0.10, "output": 0.50},
}

# What the LLM tasks together may spend on Azure per calendar month (UTC), in USD; None = no limit. Reached, their work
# waits for the next month (a batch already sent still counts once collected) and collection carries on.
LLM_MONTHLY_LIMIT_USD = None


def llm_cost(model, input_tokens, output_tokens):
    """USD of these tokens on a deployment (LLM_PRICES), or None when its price is unknown."""
    p = LLM_PRICES.get(model)
    return (input_tokens * p["input"] + output_tokens * p["output"]) / 1e6 if p else None


# ---- Which assistants may sign people in ---------------------------------------------------------------------------

# Where an assistant may have the answer to a sign-in sent (docs/mcp.md, "Which assistants"): one that asks for any
# other address isn't registered. `:*`, for a local program: any port and path. `/*`: one more part of the path. Each
# is its maker's own address or this computer's: another one here could receive a person's access.
RETURN_ADDRESSES = (
    "http://localhost:*", "http://127.0.0.1:*",              # Claude Code and other programs on the person's computer
    "https://claude.ai/api/mcp/auth_callback",               # Claude on the web, desktop and phone
    "https://claude.com/api/mcp/auth_callback",
    "https://chatgpt.com/connector_platform_oauth_redirect",   # ChatGPT, for a server that names itself in the answer
    "https://chatgpt.com/connector/oauth/*",                   # ... and for one that doesn't
)

# ---- The instance's overrides (CONFIG_DIR/settings.yaml) ---------------------------------------------------------
# Each top-level key replaces or merges into the setting of the same name in capitals: a mapping merges key by key
# (a nested mapping too), anything else replaces. A name the code doesn't have, or a value of another kind than the
# core's own, stops the start, so a typo can't be ignored silently. docs/configuration.md, "settings.yaml".
OVERRIDABLE = ["LOCATIONS", "SAMPLES_PER_PROMPT", "MAX_ATTEMPTS", "ENGINES", "PERSPECTIVE", "PROVIDER_PRICES",
               "SCHEDULE", "TICK", "TASKS", "SCRAPER", "REDIRECTS", "LLM_MODELS", "LLM_BATCH", "LLM_SYNC",
               "LLM_PRICES", "LLM_MONTHLY_LIMIT_USD", "DOMAIN_TYPES", "PAGE_WORDS"]
CORE_SETTINGS = {name: globals()[name] for name in OVERRIDABLE}   # as set above, before any settings.yaml


class SettingsError(ValueError):
    """settings.yaml names a setting that doesn't exist, or holds a value the setting can't take."""


NEVER = "never"   # scraper.refetch_days, scraper.refetch_domains: no fetching again
PROXY = ("never", "fallback", "first")
ROUTES = ("direct", "oxylabs", "oxylabs_js")   # how a page is fetched (scraping/fetch.py)
SITE_METHODS = {"youtube": ("oxylabs",), "reddit": ("oxylabs",)}   # the providers that can read each site

FREE_NAMES = {"enqueued_tokens", "workers"}   # mappings of a number per deployment: the names are the instance's
# Numbers that can't be 0 (the others can: no wait, no limit on words)
ONE_OR_MORE = {"samples_per_prompt", "max_attempts", "batch_size", "limit", "workers", "default_workers", "grow_after",
               "chars_per_token", "enqueued_tokens", "default_enqueued_tokens", "max_bytes"}
ABOVE_ZERO = {"timeout_s", "oxylabs_timeout_s", "lease_s", "llm_poll_s"}   # seconds that can't be 0, but can be 0.5
NOT_EMPTY = {"engines", "batch_models", "sync_models", "user_agents"}   # lists the code takes an entry from
NOT_A_SETTING = {"budget": "use llm_monthly_limit_usd", "routes": "use scraper.proxy",
                 "collect_every_s": "use schedule.every, a number of hours or days (every: 7 days)"}


def interval(value):
    """The timedelta of an interval between collections: "6 hours", "7 days". Raises ValueError."""
    m = re.fullmatch(r"\s*([1-9]\d{0,4})\s+(hour|day)s?\s*", value) if isinstance(value, str) else None
    if not m:
        raise ValueError("must be a whole number of hours or days, at least 1 hour, with its unit: 6 hours, 7 days")
    return timedelta(**{f"{m[2]}s": int(m[1])})


def moment(value):
    """The UTC datetime of a time: ISO 8601 as a text, or as YAML reads it; UTC when it names no zone. A date alone is
    none. Raises ValueError."""
    try:
        if isinstance(value, str) and re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", value := value.strip()):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime):
            value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).replace(microsecond=0)
    except (ValueError, OverflowError):   # no such day or hour; a year out of range once in UTC
        pass
    raise ValueError("must be a date and time, UTC unless it says otherwise: 2027-01-04T17:45:00+00:00")


# The rules: each returns what is wrong with a value, as a list of messages; [] when the setting can take it.

def _one_of(allowed):
    return lambda where, value: [] if value in allowed else [f"{where} must be one of {', '.join(allowed)}"]


def _check_since(where, value):
    try:
        ok = re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and date.fromisoformat(value)
    except (TypeError, ValueError):   # TypeError: YAML reads a date without quotes as a date, not as a text
        ok = False
    return [] if ok else [f"{where} must be a date in quotes (\"2026-01-15\")"]


def _check_with(read, optional=False):
    """The rule of a value that this function can read; optional: null will do too."""
    def check(where, value):
        try:
            if not (optional and value is None):
                read(value)
        except ValueError as e:
            return [f"{where} {e}"]
        return []
    return check


def _check_site_methods(where, value):
    if not isinstance(value, dict):
        return [f"{where} must be a mapping"]
    out = []
    for site, provider in value.items():
        if site not in SITE_METHODS:
            out.append(f"unknown {where} entry {site!r} (known: {', '.join(SITE_METHODS)})")
        elif provider not in (*SITE_METHODS[site], OFF, False):   # YAML reads a bare off as false
            out.append(f"{where}.{site} must be one of {', '.join((*SITE_METHODS[site], OFF))}")
    return out


def _check_routes(where, value):
    if not isinstance(value, dict) or not all(isinstance(d, str) and r in ROUTES for d, r in value.items()):
        return [f"{where} must map each domain to one of {', '.join(ROUTES)}"]
    return []


def refetch_after(value):
    """The days after which a page may be fetched again, or None for never. Raises ValueError."""
    if value in (None, NEVER):
        return None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    raise ValueError(f"must be a whole number of days from 1, or {NEVER}")


def _check_refetch_domains(where, value):
    if not isinstance(value, dict):
        return [f"{where} must map each domain to a number of days, or {NEVER}"]
    out = []
    for domain, days in value.items():
        if not isinstance(domain, str) or not re.fullmatch(r"(?!www\.)[^\s/:A-Z]+\.[^\s/:A-Z]+", domain):
            out.append(f"{where}: {domain!r} is not a domain in small letters, without www.: news.example")
        elif days is None:
            out.append(f"{where}.{domain} must be a whole number of days from 1, or {NEVER}")
        else:
            out += _check_with(refetch_after)(f"{where}.{domain}", days)
    return out


# A typo here must not switch robots.txt off or spend money. By the setting's name, wherever it is.
RULES = {"proxy": _one_of(PROXY), "mode": _one_of(("sync", "batch")), "since": _check_since,
         "every": _check_with(interval), "start": _check_with(moment, optional=True),
         "site_methods": _check_site_methods, "domain_routes": _check_routes,
         "refetch_days": _check_with(refetch_after), "refetch_domains": _check_refetch_domains}


def _check_value(where, name, value, core):
    """A value against the core's own: of the same kind and, in a mapping, with the same names."""
    if name in RULES:
        return RULES[name](where, value)
    if isinstance(core, dict):
        if not isinstance(value, dict):
            return [f"{where} must be a mapping"]
        out = []
        for k, v in value.items():
            if name in FREE_NAMES:
                out += _check_value(f"{where}.{k}", name, v, 1)
            elif k in core:
                out += _check_value(f"{where}.{k}", k, v, core[k])
            elif k in NOT_A_SETTING:
                out.append(f"{where}.{k} is not a setting: {NOT_A_SETTING[k]}")
            else:
                out.append(f"unknown {where} entry {k!r} (known: {', '.join(core)})")
        return out
    if isinstance(core, list):
        if not isinstance(value, list):
            return [f"{where} must be a list"]
        if name in NOT_EMPTY and not value:
            return [f"{where} must have at least one entry"]
        return [p for v in value for p in _check_value(f"{where}, entry {v!r},", name, v, core[0])]
    if isinstance(core, bool):
        return [] if isinstance(value, bool) else [f"{where} must be true or false"]
    if isinstance(core, str):
        return [] if isinstance(value, str) and value.strip() else [f"{where} must be a text"]
    if name == "limit" and value is None:   # no cap
        return []
    if name in ABOVE_ZERO:
        return [] if _amount(value) and value > 0 else [f"{where} must be a number above 0"]
    seconds = name.endswith("_s") or name == "rate_waits"   # a wait or a time limit: a fraction will do
    least, whole = (1 if name in ONE_OR_MORE else 0), not seconds and (core is None or isinstance(core, int))
    if _amount(value) and value >= least and (isinstance(value, int) or not whole):
        return []
    return [f"{where} must be a {'whole ' if whole else ''}number, {least} or more"]


def _amount(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < float("inf")


def _check_locations(value):
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and re.fullmatch("[A-Z]{2}", v)
                                                           for v in value):
        return ["locations must be a list of one country code, two capital letters, e.g. [GB]"]   # a bare NO is false
    if len(value) > 1:
        return ["locations takes one country: the figures would add up several"]
    return []


def _check_engines(value):
    return _check_value("engines", "engines", value, CORE_SETTINGS["ENGINES"]) or [
        f"unknown engine {e!r} (known: {', '.join(CORE_SETTINGS['ENGINES'])})" for e in value
        if e not in CORE_SETTINGS["ENGINES"]]


def _check_perspective(value):   # whose brand it is: instance.check() and config_tables.default_perspective()
    ok = value is None or isinstance(value, str) and value.strip()
    return [] if ok else ["perspective must be one of our brands' names, or null"]


def _check_limit(value):
    ok = value is None or _amount(value)
    return [] if ok else ["llm_monthly_limit_usd must be an amount in USD, or null for no limit"]


def _check_prices(key, value):
    """A typo must not make work look free."""
    if not isinstance(value, dict):
        return [f"{key} must be a mapping"]
    out, core = [], CORE_SETTINGS[key.upper()]
    for name, prices in value.items():
        if key == "provider_prices" and name not in core:
            out.append(f"unknown {key} entry {name!r} (known: {', '.join(core)})")
            continue
        allowed = ("input", "output") if key == "llm_prices" else tuple(core[name])
        if not isinstance(prices, dict) or not all(k in allowed and _amount(v) for k, v in prices.items()):
            out.append(f"{key}.{name} must give prices for {', '.join(allowed)}")
        elif key == "llm_prices" and set(prices) | set(core.get(name, {})) != set(allowed):
            out.append(f"{key}.{name} needs both input and output")
    return out


def _check_models(value):
    if not isinstance(value, dict):
        return ["llm_models must be a mapping"]
    return [f"llm_models.{k} must be a mapping of request parameters" for k, v in value.items()
            if not isinstance(k, str) or not isinstance(v, dict)]


def _check_tasks(value):
    return _check_value("tasks", "tasks", value,
                        {t: {**TASK_DEFAULTS, **rules} for t, rules in CORE_SETTINGS["TASKS"].items()})


# Names the figures give to sites shown by owner (and the dashboard's label of the last one): a group of the same name
# would be added to them.
OWNER_GROUPS = ("ours", "competitor", "third_party", "untracked brand site", "our_other_brands", "our other brands")
TYPE_NAME = re.compile(r"[a-z][a-z0-9_]*")
WORDS = {   # what an entry of each `page_words` list looks like
    "product_paths": (re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*"), "a word of an address, lower case (garden-tools)"),
    "product_schemas": (re.compile(r"[A-Z][A-Za-z0-9]*"), "a schema.org type (Book)"),
    "listing_nouns": (re.compile(r"[^\W\d_]+(?:[ '’-][^\W\d_]+)*"), "a word or two (garden tools)"),
    "listing_verbs": (re.compile(r"[^\W\d_]+(?:[ '’-][^\W\d_]+)*"), "a word or two (look at)"),
}


def _check_type(name, d):
    """What is wrong with one declared domain type, or None."""
    where = f"domain_types.{name}"
    if not isinstance(name, str) or not TYPE_NAME.fullmatch(name):
        return f"{where}: a type is a lower-case word (letters, digits, _)"
    if name == UNCLASSIFIED:
        return f"{where} is the core's: what has no type yet"
    if not isinstance(d, dict) or set(d) - {"group", "role"}:
        return f"{where} must be a mapping of group and, where it has one, role"
    declared = _declared(name, d)
    if name in ROLES and declared["role"] != name:
        return f"{where}: the role of this type is its name"
    if declared["role"] is not None and declared["role"] not in ROLES[:-1]:   # the last is unclassified
        return f"{where}.role must be one of {', '.join(ROLES[:-1])}"
    if not isinstance(declared["group"], str) or not declared["group"]:
        return f"{where} needs a group, a text"
    if declared["group"] in OWNER_GROUPS:
        return f"{where}: {declared['group']!r} is no group: figures use it for sites shown by owner"
    return None


def _declared(name, d):
    """A declared type's group and role; those of a type named after a role default to its name."""
    own = name if name in ROLES else None
    group = d.get("group", own)
    return {"group": group.strip() if isinstance(group, str) else group, "role": d.get("role", own)}


def _check_types(value):
    if not isinstance(value, dict):
        return ["domain_types must be a mapping of types"]
    return [p for name, d in value.items() if (p := _check_type(name, d))]


def _domain_types(value):
    """DOMAIN_TYPES from `domain_types`: the declared types in their order (the figures' order of groups), then the
    roles' own types that are not among them."""
    return {**{t: _declared(t, d) for t, d in value.items()}, **{t: d for t, d in ROLE_TYPES.items() if t not in value}}


def _check_words(value):
    if not isinstance(value, dict):
        return ["page_words must be a mapping"]
    out = []
    for name, words in value.items():
        if name not in WORDS:
            out.append(f"unknown page_words entry {name!r} (known: {', '.join(WORDS)})")
        elif not isinstance(words, list):
            out.append(f"page_words.{name} must be a list")
        else:   # YAML reads a bare yes, no, on, off as true/false
            pattern, what = WORDS[name]
            out += [f"page_words.{name}: {w!r} is not {what}" for w in words
                    if not isinstance(w, str) or not pattern.fullmatch(w)]
    return out


CHECKS = {"locations": _check_locations, "engines": _check_engines, "perspective": _check_perspective,
          "llm_monthly_limit_usd": _check_limit, "tasks": _check_tasks, "llm_models": _check_models,
          "domain_types": _check_types, "page_words": _check_words,
          "provider_prices": lambda v: _check_prices("provider_prices", v),
          "llm_prices": lambda v: _check_prices("llm_prices", v)}   # the others: _check_value()


def _merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        return {**base, **{k: _merge(base[k], v) if k in base else v for k, v in over.items()}}
    return over


def apply_settings(path=SETTINGS_FILE, target=None):
    """Apply settings.yaml to this module's settings (or to `target`, a dict of them). Returns what is wrong with it, as
    {setting: [messages]}, '' for the file as a whole: a setting with a problem keeps the value it had."""
    target = globals() if target is None else target
    if not present(path):
        return {}
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError) as e:
        return {"": [f"can't be read: {' '.join(str(e).split())}"]}
    if not isinstance(data, dict):
        return {"": ["expected a mapping of settings"]}
    before, problems = dict(target), {}
    for key, value in data.items():
        key = str(key).lower()
        name = key.upper()
        if name not in OVERRIDABLE:
            found = [f"unknown setting {key!r} (known: {', '.join(n.lower() for n in OVERRIDABLE)})"]
        else:
            found = CHECKS[key](value) if key in CHECKS else _check_value(key, key, value, CORE_SETTINGS[name])
        if found:
            problems[key] = found
        else:
            target[name] = _domain_types(value) if name == "DOMAIN_TYPES" else _merge(target[name], value)
    if "llm_models" not in problems:
        families = tuple(target["LLM_MODELS"])
        if unknown := [f"tasks.{task}.{kind}: {m} matches no key of llm_models ({', '.join(families)})"
                       for task, rules in target["TASKS"].items() for kind in ("batch_models", "sync_models")
                       for m in rules.get(kind, []) if not m.startswith(families)]:
            problems.setdefault("tasks", []).extend(unknown)
            target["TASKS"] = before["TASKS"]
    return problems


if _problems := apply_settings():
    raise SettingsError("\n  ".join([f"{SETTINGS_FILE} can't be used:", *(p for ps in _problems.values() for p in ps)]))


def where():
    """What this run uses, for `python src/config.py --where`: folders, database, and where each setting comes from
    (names and sources only, never a value)."""
    from urllib.parse import urlsplit
    if DATABASE_URL:
        u = urlsplit(DATABASE_URL)
        database = f"PostgreSQL {u.hostname}{u.path}"
    else:
        database = f"SQLite {DB_PATH}"
    lines = [f"configuration folder  {CONFIG_DIR}", f"instance folder       {INSTANCE_DIR or 'none'}",
             f"data folder           {DATA_DIR}", f"database              {database}",
             "env files             " + ", ".join(f"{p}{'' if p.exists() else ' (missing)'}" for p in ENV_FILES), ""]
    names = list(INSTANCE_ONLY)
    for path in [ROOT / ".env.example", *ENV_FILES]:
        if path.exists():
            names += re.findall(r"^#?\s*([A-Za-z][A-Za-z0-9_]*)=", path.read_text(encoding="utf-8"), re.MULTILINE)
    seen = set()
    for name in names:
        if name.lower() in seen or name.startswith("GEO_") or name == "TEST_DATABASE_URL":
            continue
        seen.add(name.lower())
        if name == "DATABASE_URL" and "DATABASE_URL" in os.environ and not os.environ["DATABASE_URL"].strip():
            origin = "environment (empty: SQLite)"
        else:
            origin = source(name)[1] or "unset"
        lines.append(f"{name:<28}{origin}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    if sys.argv[1:] != ["--where"]:
        sys.exit("usage: python src/config.py --where")
    print(where())
