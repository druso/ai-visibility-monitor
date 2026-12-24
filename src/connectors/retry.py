"""The retry policy shared by the paid APIs: rate limits, server errors and network errors are retried with backoff;
a rejected key raises KeyRejected, a used-up quota QuotaExceeded, at once (docs/providers.md, "Retries")."""
import time

import requests

RETRY_STATUS = (429, 500, 502, 503, 504)
CONNECT_TIMEOUT_S = 10   # to reach the provider; request()'s `timeout` is for its reply
TRANSPORT = (requests.ConnectionError, requests.Timeout)


class KeyRejected(requests.HTTPError):
    """HTTP 401 or 403: the key is missing or wrong. Retrying won't help. `reason` names it on the Pipeline page."""
    reason = "key rejected"


class QuotaExceeded(KeyRejected):
    """The account's plan quota or credit is used up (quota_used_up()). Handled like a rejected key: retrying won't
    help until the plan renews or is raised."""
    reason = "quota used up"


def quota_used_up(r):
    """HTTP 402 (Bright Data: the balance can't pay for the request), or an HTTP 429 whose JSON body has the title
    QUOTA_EXCEEDED (Oxylabs: the plan's quota is used up). A plain 429 is a rate limit, retried."""
    if r.status_code == 402:
        return True
    if r.status_code != 429:
        return False
    try:
        body = r.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("title") == "QUOTA_EXCEEDED"


def request(session, method, url, retries=4, timeout=120, **kw):
    """session.request with up to `retries` retries on RETRY_STATUS and network errors (waits 5, 10, 20, 40 s).
    `timeout`: the seconds to wait for the reply, once connected (CONNECT_TIMEOUT_S at most).
    Returns the last response; raises KeyRejected on 401/403, QuotaExceeded on a used-up quota (at once, without the
    retries), and the network error after the last attempt.

    A GET (a poll) is retried on any network error. Another method only when the connection was never made
    (ConnectTimeout): a POST that failed after it was sent may have started a job, and sending it again could pay
    for two. The caller leaves such a row for a later run."""
    retry_on = TRANSPORT if method.upper() == "GET" else (requests.ConnectTimeout,)
    for attempt in range(retries + 1):
        try:
            r = session.request(method, url, timeout=(min(CONNECT_TIMEOUT_S, timeout), timeout), **kw)
        except retry_on:
            if attempt == retries:
                raise
            time.sleep(5 * 2 ** attempt)
            continue
        if r.status_code not in RETRY_STATUS or attempt == retries or quota_used_up(r):
            break
        time.sleep(5 * 2 ** attempt)
    if quota_used_up(r):
        raise QuotaExceeded(f"HTTP {r.status_code}: {r.text[:200]}", response=r)
    if r.status_code in (401, 403):
        raise KeyRejected(f"HTTP {r.status_code}: {r.text[:200]}", response=r)
    return r


def transient(e):
    """The provider was unreachable or failing (a network error, HTTP 429 or 5xx), not the request: worth trying
    again later, without using an attempt. A rejected key or a used-up quota is not."""
    if isinstance(e, KeyRejected):
        return False
    if isinstance(e, TRANSPORT):
        return True
    response = getattr(e, "response", None)
    return isinstance(e, requests.HTTPError) and response is not None and response.status_code in RETRY_STATUS
