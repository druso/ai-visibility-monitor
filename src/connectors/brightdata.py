"""Bright Data Scraper API (the backup provider): one dataset per AI engine; a job (snapshot) takes many inputs and
is downloaded once all its records are done. One session, one key, the shared retry policy, the price table. No
database.

Notes on the API: docs/providers.md, "Bright Data"; full schemas:
https://docs.brightdata.com/scrapers-full.json."""
import time

import requests

import config
from connectors.retry import request as _request

BASE = "https://api.brightdata.com/datasets/v3"
KEY = "brightdata_key"
UNIT = "credits"
PRICES = {"chatgpt": 1, "gemini": 1, "google_ai_overview": 1, "google_ai_mode": 1}   # per record

# Scraper API datasets. `prompt_field` is the input field that takes the prompt; `input` is sent with every input.
ENGINES = {
    "chatgpt": {
        "dataset_id": "gd_m7aof0k82r803d5bjm",
        "prompt_field": "prompt",
        # Without require_sources the citations come back empty; with it a job takes 5-8 min.
        "input": {"url": "https://chatgpt.com/", "web_search": True, "require_sources": True},
    },
    "gemini": {
        "dataset_id": "gd_mbz66arm2mf9cu856y",
        "prompt_field": "prompt",
        "input": {"url": "https://gemini.google.com/"},
    },
    "google_ai_overview": {
        # One page of Google results, with the AI Overview in aio_markdown / aio_citations.
        "dataset_id": "gd_mfz5x93lmsjjjylob",
        "prompt_field": "keyword",
        "input": {"url": "https://www.google.com/", "language": "en", "start_page": 1, "end_page": 1},
    },
    "google_ai_mode": {
        # Citation urls are the site's home page only (e.g. https://www.reddit.com/): fine for domains.
        "dataset_id": "gd_mcswdt6z2elth3zqr2",
        "prompt_field": "prompt",
        "input": {"url": "https://www.google.com/", "hl": "en"},
    },
}

_session = requests.Session()


def authorize():
    """Set the key on the session. False if it isn't set."""
    key = config.secret(KEY)
    if key:
        _session.headers["Authorization"] = f"Bearer {key}"
    return bool(key)


def request(method, path, **kw):
    if "Authorization" not in _session.headers:
        authorize()
    return _request(_session, method, BASE + path, **kw)


def submit(engine, rows):
    """Trigger one job for rows ({id, text, location}) of one engine. Each input carries its row id as `index`, to
    match records back. Returns the snapshot id."""
    cfg = ENGINES[engine]
    inputs = [{**cfg["input"], cfg["prompt_field"]: r["text"], "country": r["location"], "index": r["id"]} for r in rows]
    r = request("POST", "/trigger", json={"input": inputs},
                params={"dataset_id": cfg["dataset_id"], "include_errors": "true", "format": "json"})
    if not r.ok:   # an HTTPError, so the caller can tell a failing provider (5xx) from a refused request
        raise requests.HTTPError(f"HTTP {r.status_code}: {r.text[:300]}", response=r)
    return r.json()["snapshot_id"]


def fetch(snapshot_id):
    """The snapshot's records if ready, None if still running. Raises on failure."""
    r = request("GET", f"/progress/{snapshot_id}", retries=1)   # the next poll round tries again anyway
    r.raise_for_status()
    status = r.json().get("status")
    if status == "failed":
        raise RuntimeError(f"snapshot failed: {r.text[:300]}")
    if status != "ready":
        return None
    while True:   # the download answers 202 while the file is still being built
        r = request("GET", f"/snapshot/{snapshot_id}", params={"format": "json"})
        if r.status_code != 202:
            break
        time.sleep(5)
    r.raise_for_status()
    return r.json()
