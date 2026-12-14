"""The retry policy shared by the paid APIs: rate limits, server errors and network errors are retried with backoff;
a rejected key raises KeyRejected at once."""
import time

import requests

RETRY_STATUS = (429, 500, 502, 503, 504)
TRANSPORT = (requests.ConnectionError, requests.Timeout)


class KeyRejected(requests.HTTPError):
    """HTTP 401 or 403: the key is missing, wrong or out of credit. Retrying won't help."""


def request(session, method, url, retries=4, timeout=120, **kw):
    """session.request with up to `retries` retries on RETRY_STATUS and network errors (waits 5, 10, 20, 40 s).
    Returns the last response; raises KeyRejected on 401/403, and the network error after the last attempt.

    A GET (a poll) is retried on any network error. Another method only when the connection was never made
    (ConnectTimeout): a POST that failed after it was sent may have started a job, and sending it again could pay
    for two. The caller leaves such a row for a later run."""
    retry_on = TRANSPORT if method.upper() == "GET" else (requests.ConnectTimeout,)
    for attempt in range(retries + 1):
        try:
            r = session.request(method, url, timeout=timeout, **kw)
        except retry_on:
            if attempt == retries:
                raise
            time.sleep(5 * 2 ** attempt)
            continue
        if r.status_code not in RETRY_STATUS or attempt == retries:
            break
        time.sleep(5 * 2 ** attempt)
    if r.status_code in (401, 403):
        raise KeyRejected(f"HTTP {r.status_code}: {r.text[:200]}", response=r)
    return r


def transient(e):
    """The provider was unreachable or failing (a network error, HTTP 429 or 5xx), not the request: worth trying
    again later, without using an attempt."""
    if isinstance(e, KeyRejected):
        return False
    if isinstance(e, TRANSPORT):
        return True
    response = getattr(e, "response", None)
    return isinstance(e, requests.HTTPError) and response is not None and response.status_code in RETRY_STATUS
