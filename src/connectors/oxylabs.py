"""Oxylabs Web Scraper API: the AI engines as async jobs (submit, then poll) and single pages through the realtime
endpoint. One session, one key, one retry policy (connectors/retry.py), one price table. No database: spend is
counted from the database by storage/spend.py with these prices.

Notes on the API (endpoints, payloads, response fields): docs/providers.md, "Oxylabs"."""
import json

import requests

import config
from connectors.retry import request as _request

BASE = "https://webapi.oxylabs.io"
KEY = "oxylab_key"   # the secret's name in .env / the environment
UNIT = "USD"
# List prices (check them against the current price list). AI Mode is assumed to cost the same as ChatGPT; check the invoice. Page fetches (/v1/scrape)
# are not in the docs: estimates; check the dashboard.
PRICES = {"chatgpt": 0.0015, "gemini": 0.0015, "google_ai_overview": 0.00135, "google_ai_mode": 0.0015,
          "page": 0.001, "page_js": 0.002}

# One async job per answer. `payload` is sent with the prompt as `query` and the country code as `location`.
ENGINES = {
    "chatgpt": {
        "path": "/v1/async/scrape/chatgpt",
        "payload": {"output": ["json"], "search": True},
    },
    "gemini": {
        "path": "/v1/async/scrape/gemini",
        "payload": {"output": ["json"]},
    },
    "google_ai_overview": {
        # A normal Google search; the AI Overview is one block of the parsed SERP. markdown keeps the names of the
        # places Google shows as cards (the json drops them) and shows an overview that hadn't loaded (database.md, "Google answer text").
        "path": "/v1/async/scrape/google/search",
        "payload": {"output": ["json", "markdown"], "expand_aio": True, "run_js": True},
    },
    "google_ai_mode": {
        "path": "/v1/async/scrape/google/aimode",
        "payload": {"output": ["json", "markdown"], "run_js": True},   # run_js is required; markdown keeps the
                                                                    # place-card names (parser); ~3 min per job
    },
}

_session = requests.Session()


class ScrapeError(Exception):
    """/v1/scrape answered with an HTTP error other than a rejected key."""


class BadReply(Exception):
    """/v1/scrape answered 200 with a body that isn't the expected JSON."""


def authorize():
    """Set the key on the session. False if it isn't set."""
    key = config.secret(KEY)
    if key:
        _session.headers["Authorization"] = f"Bearer {key}"
    return bool(key)


def request(method, path, retries=4, timeout=120, **kw):
    if "Authorization" not in _session.headers:
        authorize()
    return _request(_session, method, BASE + path, retries=retries, timeout=timeout, **kw)


# ---- AI engines: one async job per answer ------------------------------------------------------------------------

def submit(engine, prompt, location):
    """Start a job. Returns its request id."""
    cfg = ENGINES[engine]
    r = request("POST", cfg["path"], json={**cfg["payload"], "query": prompt, "location": location})
    r.raise_for_status()
    return r.json()["metadata"]["request_id"]


def fetch(request_id):
    """The job's JSON if finished, None if still running. Raises on failure."""
    r = request("GET", f"/v1/async/scrape/{request_id}", retries=1)   # the next poll round tries again anyway
    r.raise_for_status()
    data = r.json()
    state = data.get("state")
    if state == "done":
        return data
    if state in ("faulted", "failed"):
        raise RuntimeError(f"job {state}: {json.dumps(data)[:300]}")
    return None


# ---- Pages: the realtime endpoint ---------------------------------------------------------------------------------

def scrape(url, js, location, timeout):
    """One page through /v1/scrape, without or with JavaScript rendering; one attempt (the scraper escalates and
    retries). Returns the reply's results[0] (html or content, status_code, metadata.url). Raises retry.KeyRejected,
    ScrapeError, BadReply or requests.RequestException."""
    r = request("POST", "/v1/scrape", retries=0, timeout=timeout,
                json={"url": url, "output": ["html"], "location": location, "run_js": js})
    if r.status_code != 200:
        raise ScrapeError(f"Oxylabs HTTP {r.status_code}: {r.text[:200]}")
    try:
        return r.json()["results"][0]
    except (ValueError, KeyError, IndexError) as e:
        raise BadReply(str(e)) from e
