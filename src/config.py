"""Settings we choose (facts about each service live in its connector, src/connectors/). Brands, prompts and domain
labels live in the database (storage/config_tables.py): the files of the configuration folder only seed empty tables.
An instance overrides the settings below in its configuration folder's settings.yaml (docs/configuration.md)."""

import json
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent          # the code's root: src/, .env

# Variables that name which database or which deployment, and the dashboard's passwords: with an instance folder they
# come from the environment or the instance's .env only, never from the core's .env (docs/configuration.md, "Several
# instances on one checkout").
INSTANCE_ONLY = ["DATABASE_URL", "RAILWAY_DB", "mcp_database_url", "mcp_service_database_url", "mcp_tokens",
                 "mcp_public_host", "app_password", "admin_password"]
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
# DATA_DIR (git-ignored): database, logs, raw responses. ENV_FILES: the .env files secret() reads, in order.
CONFIG_DIR, INSTANCE_DIR, DATA_DIR, DB_PATH, ENV_FILES = locate(os.environ, ROOT)
PROMPTS_FILE = CONFIG_DIR / "prompts.csv"              # seed of prompts
DOMAIN_TYPES_FILE = CONFIG_DIR / "domain_types.csv"    # seed of domain_labels: domain types and owners
BRANDS_FILE = CONFIG_DIR / "brands.json"               # seed of brands
ANALYSES_DIR = CONFIG_DIR / "analyses"                 # the LLM analyses, one folder each (docs/llm_analysis.md)
SETTINGS_FILE = CONFIG_DIR / "settings.yaml"           # overrides of the settings in this file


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

LOCATIONS = ["US"]  # country codes the engines answer from (one collection job per prompt, engine and location)
SAMPLES_PER_PROMPT = 1
MAX_ATTEMPTS = 5    # per collection job, the first included: collect.py --retry-failed stops after this
POLL_ERROR_GRACE_S = 2 * 3600   # a collection job whose polls keep failing (network, HTTP 5xx) this long after it was
                                 # submitted is failed as 'unanswered', so --retry-failed sends it again

ENGINES = ["chatgpt", "gemini", "google_ai_overview", "google_ai_mode"]   # Perplexity isn't collected: docs/providers.md

# The perspective the dashboard and the MCP server open on: one of our brands' names (kind own or own_property), or
# None = our brands as one. Readers can still switch. Checked when read (config_tables.default_perspective()): a name
# that isn't one of our brands stops the dashboard's pages and the MCP tools. docs/configuration.md, "settings.yaml".
PERSPECTIVE = None

# Scraping providers that collect the answers. Collection (collect.py, the tick) runs every provider here whose key is
# set, each as its own run per day, so the dashboard can switch between them. What they spend is recorded, never
# limited: a used-up account waits for a new key (storage/alerts.py). Endpoints and datasets: connectors/<provider>.py.
PROVIDERS = ["oxylabs", "brightdata"]

# What each request costs, in the provider's unit (connectors/<provider>.py UNIT: Oxylabs USD, Bright Data credits).
# Their replies carry no cost, so it is recorded from here when the reply arrives (responses.cost, jobs.cost of
# fetch_page, source_redirects.cost); a changed price counts from then on. Oxylabs: list prices for ChatGPT, Gemini
# and AI Overview; AI Mode assumed to cost the same as ChatGPT; page prices are estimates (docs/providers.md, "Prices").
PROVIDER_PRICES = {
    "oxylabs": {"chatgpt": 0.0015, "gemini": 0.0015, "google_ai_overview": 0.00135, "google_ai_mode": 0.0015,
                "page": 0.001, "page_js": 0.002},                                              # per answer, per page
    "brightdata": {"chatgpt": 1, "gemini": 1, "google_ai_overview": 1, "google_ai_mode": 1},   # per record
}

# Brands to find in answers, as they seed an empty `brands` table: name -> (kind, regexes), matching case-insensitive.
# After the seed the database is the source of truth (edited in the app); brands.json is its download format.
BRANDS = ({name: (b["kind"], b["patterns"]) for name, b in json.loads(BRANDS_FILE.read_text(encoding="utf-8")).items()}
          if BRANDS_FILE.exists() else {})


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
# dashboard's Pipeline page. Off (the seed), a tick records its heartbeat and re-derives past data after a code change
# (collection/derived.py), nothing else: no collection, no queue work, no API spend. `tick.py --force` ignores it.

# A tick starts a collection when its slot is due: the last slot + collect_every_s, less tick.SLACK (at once if there
# has been none; docs/deployment.md, "The tick"). Every tick retries the latest run's failed jobs (up to MAX_ATTEMPTS).
SCHEDULE = {
    "collect_every_s": 7 * 24 * 3600,     # weekly: the default; the app's setting `schedule` (Configuration › Schedule)
}
COLLECT_EVERY_DAYS = (1, 60)   # the interval's range, in whole days, here and in the app: a run is known by its date

TICK = {
    "time_budget_s": 600,     # stop claiming queue jobs after this; the next tick carries on
    "collect_poll_s": 300,    # poll pending collection jobs this long; later ticks fetch the rest
    "redirects_s": 180,       # look up Google's source redirects this long; later ticks do the rest
    "pages_reextract_s": 180, # read stored pages again (new extraction rules) this long; later ticks do the rest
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
#   max_attempts  attempts per job, the first included; backoff_s: seconds before the first retry, doubled for each
#                 further one, whatever the failure (docs/llm_analysis.md, "On the queue")
#   limit         jobs claimed per tick (None = no cap); batch_size: jobs per claim in batch mode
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
        "backoff_s": 1800,                # tries about 0, 30 and 90 minutes after the first failure
        "batch_size": 10_000,             # per Azure batch file (limit 100,000 / 200 MB)
        "reanalyse": True,                # a new analysis version re-analyses earlier items
        "batch_models": ["gpt-4.1-mini-global-batch"],   # the evaluated model; others after their own eval
        "sync_models": ["gpt-4.1-mini-global-standard"],
    },
    "analyse_page": {
        "mode": "batch",
        "max_attempts": 3,
        "backoff_s": 1800,
        "batch_size": 10_000,
        "reanalyse": True,                # a new analysis version re-analyses earlier items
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

# Source health per engine (src/storage/health.py): a run whose answers lose their sources against the engine's own
# earlier runs. Core constants, not settings.
SOURCE_HEALTH = {
    "baseline_runs": 4,     # earlier runs whose median is the baseline
    "min_runs": 2,          # baseline runs needed to judge a fall (a run with no sources needs one)
    "min_answers": 10,      # done answers a run needs to be judged, or to count in a baseline
    "fall": 0.65,           # flagged under this share of the baseline (with sources, or sources per answer)
    "min_share": 0.2,       # judged only if it usually cites in at least this share of answers
    "pending_grace_h": 48,  # a run with Google redirects still pending waits this long after it finished to be judged
}

# The page scraper (src/tasks/fetch_page.py, src/scraping/). The scrape list is pages cited (not only listed)
# in answers from runs on or after `since`, minus aliases and skipped hosts (less what a site method reads).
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


# ---- The instance's overrides (CONFIG_DIR/settings.yaml) ---------------------------------------------------------
# Each top-level key replaces or merges into the setting of the same name in capitals: a mapping merges key by key
# (a nested mapping too), anything else replaces. An unknown top-level key, provider or task stops the start, so a
# typo can't be ignored silently. docs/configuration.md, "settings.yaml".
OVERRIDABLE = ["LOCATIONS", "SAMPLES_PER_PROMPT", "MAX_ATTEMPTS", "ENGINES", "PERSPECTIVE", "PROVIDER_PRICES",
               "SCHEDULE", "TICK", "TASKS", "SCRAPER", "REDIRECTS", "LLM_MODELS", "LLM_BATCH", "LLM_SYNC",
               "LLM_PRICES", "LLM_MONTHLY_LIMIT_USD", "DOMAIN_TYPES", "PAGE_WORDS"]
# Their keys are fixed by the code: an override can't add one.
CLOSED = {"PROVIDER_PRICES", "TASKS", "REDIRECTS", "PAGE_WORDS"}


class SettingsError(ValueError):
    """settings.yaml names a setting, provider or task that doesn't exist, isn't a mapping, or holds a value
    the setting can't take."""


PROXY = ("never", "fallback", "first")
ROUTES = ("direct", "oxylabs", "oxylabs_js")   # how a page is fetched (scraping/fetch.py)
SITE_METHODS = {"youtube": ("oxylabs",), "reddit": ("oxylabs",)}   # the providers that can read each site


def _check_web(path, key, value):
    """proxy, obey_robots, site_methods and domain_routes, of scraper and redirects: a typo must not switch robots.txt
    off or spend money."""
    if not isinstance(value, dict):
        raise SettingsError(f"{path}: {key} must be a mapping")
    if "proxy" in value and value["proxy"] not in PROXY:
        raise SettingsError(f"{path}: {key}.proxy must be one of {', '.join(PROXY)}")
    if "obey_robots" in value and not isinstance(value["obey_robots"], bool):
        raise SettingsError(f"{path}: {key}.obey_robots must be true or false")
    if "routes" in value:
        raise SettingsError(f"{path}: {key}.routes is not a setting: use {key}.proxy")
    methods = value.get("site_methods", {})
    if not isinstance(methods, dict):
        raise SettingsError(f"{path}: {key}.site_methods must be a mapping")
    for site, provider in methods.items():
        if site not in SITE_METHODS:
            raise SettingsError(f"{path}: unknown {key}.site_methods entry {site!r} (known: {', '.join(SITE_METHODS)})")
        if provider not in (*SITE_METHODS[site], OFF, False):   # YAML reads a bare off as false
            raise SettingsError(f"{path}: {key}.site_methods.{site} must be one of "
                                f"{', '.join((*SITE_METHODS[site], OFF))}")
    presets = value.get("domain_routes", {})
    if not isinstance(presets, dict) or not all(r in ROUTES for r in presets.values()):
        raise SettingsError(f"{path}: {key}.domain_routes must map each domain to one of {', '.join(ROUTES)}")


def _check_schedule(path, key, value):
    if not isinstance(value, dict):
        raise SettingsError(f"{path}: {key} must be a mapping")
    if "collect_every_s" not in value:
        return
    every, (low, high) = value["collect_every_s"], COLLECT_EVERY_DAYS
    if type(every) is not int or every % 86400 or not low <= every // 86400 <= high:
        raise SettingsError(f"{path}: {key}.collect_every_s must be whole days in seconds, {low} to {high} days "
                            f"({low * 86400} to {high * 86400})")


def _amount(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < float("inf")


def _check_costs(path, key, value, known):
    """The prices and the Azure limit: a typo must not make work look free or leave the limit out."""
    if key == "llm_monthly_limit_usd":
        if value is not None and not _amount(value):
            raise SettingsError(f"{path}: {key} must be an amount in USD, or null for no limit")
        return
    if key == "tasks":
        for task, rules in value.items():
            if isinstance(rules, dict) and "budget" in rules:
                raise SettingsError(f"{path}: tasks.{task}.budget is not a setting: use llm_monthly_limit_usd")
        return
    if not isinstance(value, dict):
        raise SettingsError(f"{path}: {key} must be a mapping")
    for name, prices in value.items():
        allowed = ("input", "output") if key == "llm_prices" else tuple(known[name])
        if not isinstance(prices, dict) or not all(k in allowed and _amount(v) for k, v in prices.items()):
            raise SettingsError(f"{path}: {key}.{name} must give prices for {', '.join(allowed)}")
        if key == "llm_prices" and set(prices) | set(known.get(name, {})) != set(allowed):
            raise SettingsError(f"{path}: {key}.{name} needs both input and output")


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


def _domain_types(path, value):
    """DOMAIN_TYPES from `domain_types`: the declared types in their order (the figures' order of groups), then the
    roles' own types that are not among them."""
    if not isinstance(value, dict):
        raise SettingsError(f"{path}: domain_types must be a mapping of types")
    out = {}
    for name, d in value.items():
        where = f"{path}: domain_types.{name}"
        if not isinstance(name, str) or not TYPE_NAME.fullmatch(name):
            raise SettingsError(f"{where}: a type is a lower-case word (letters, digits, _)")
        if name == UNCLASSIFIED:
            raise SettingsError(f"{where} is the core's: what has no type yet")
        if not isinstance(d, dict) or set(d) - {"group", "role"}:
            raise SettingsError(f"{where} must be a mapping of group and, where it has one, role")
        role_ = d.get("role", name if name in ROLES else None)
        if name in ROLES and role_ != name:
            raise SettingsError(f"{where}: the role of this type is its name")
        if role_ is not None and (role_ not in ROLES or role_ == UNCLASSIFIED):
            raise SettingsError(f"{where}.role must be one of {', '.join(r for r in ROLES if r != UNCLASSIFIED)}")
        group = d.get("group", name if name in ROLES else None)
        if not isinstance(group, str) or not group.strip():
            raise SettingsError(f"{where} needs a group, a text")
        if group.strip() in OWNER_GROUPS:
            raise SettingsError(f"{where}: {group.strip()!r} is no group: figures use it for sites shown by owner")
        out[name] = {"group": group.strip(), "role": role_}
    return {**out, **{t: d for t, d in ROLE_TYPES.items() if t not in out}}


def _check_words(path, value):
    for name, words in value.items():
        pattern, what = WORDS[name]
        if not isinstance(words, list):
            raise SettingsError(f"{path}: page_words.{name} must be a list")
        for w in words:
            if not isinstance(w, str) or not pattern.fullmatch(w):   # YAML reads a bare yes, no, on, off as true/false
                raise SettingsError(f"{path}: page_words.{name}: {w!r} is not {what}")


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
        if name == "PERSPECTIVE" and value is not None and not (isinstance(value, str) and value.strip()):
            raise SettingsError(f"{path}: perspective must be one of our brands' names, or null")
        if name == "SCHEDULE":
            _check_schedule(path, key, value)
        if name in ("SCRAPER", "REDIRECTS"):
            _check_web(path, key, value)
        if name in ("PROVIDER_PRICES", "LLM_PRICES", "LLM_MONTHLY_LIMIT_USD", "TASKS"):
            _check_costs(path, name.lower(), value, target[name])
        if name == "DOMAIN_TYPES":
            target[name] = _domain_types(path, value)
            continue
        if name == "PAGE_WORDS":
            _check_words(path, value)
        target[name] = _merge(target[name], value)
    return data


apply_settings()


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
