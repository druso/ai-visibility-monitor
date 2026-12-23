"""Google's redirect links in AI answers (google.com/goto?url=<opaque token>), resolved to the pages they lead to.

Oxylabs returns AI Mode's sources as these redirects. The token holds no readable URL, so each one takes a request;
extraction stays offline: store.extract() records an answer's redirects in `source_redirects` as `pending`, resolve()
looks them up and extracts the answer again, which then has its sources. The tick calls it after collection and any
re-extraction, so the redirects a new parser version finds in stored answers are resolved the same way.

Per redirect: a direct GET that reads only the Location header (the page itself is the scraper's job), then Oxylabs'
page endpoint, within the provider's budget. Oxylabs loads the target page, so it fails when that page does. One
attempt per call of resolve(), MAX_ATTEMPTS in all; then the redirect is `failed` and its source stays out. When Google
refuses us and Oxylabs can't be used, nothing is lost: resolve() stops without using an attempt."""
import time
import traceback
from collections import Counter
from datetime import datetime, timezone
from itertools import groupby
from urllib.parse import urlsplit

import requests

import config
from analysis import light, mentions
from common.brands import load_brands
from common.urls import domain
from connectors import oxylabs, retry, web
from extraction import store
from storage import alerts, db
from storage.spend import spent

MAX_ATTEMPTS = 3
OXYLABS_TIMEOUT_S = 60


class Resolver:
    """The two routes, for one resolve() call. lookup() returns (target or None, error, cost); raises Refused when no
    route can be used any more."""

    class Refused(Exception):
        pass

    def __init__(self, con, direct=None):
        self.con, self.direct = con, direct or web.Direct()
        self.direct_open = True
        left = (config.PROVIDERS["oxylabs"]["budget"] - spent(con, "oxylabs")) / oxylabs.PRICES["page"]
        self.oxylabs_left = min(config.SCRAPER["max_oxylabs_per_run"], int(left)) if oxylabs.authorize() else 0

    def lookup(self, url):
        error = None
        if self.direct_open:
            target, error = self._direct(url)
            if target:
                return target, None, 0
        if self.oxylabs_left > 0:
            target, oxylabs_error, cost = self._oxylabs(url)
            if target or oxylabs_error:
                return target, oxylabs_error, cost
        if not self.direct_open:
            raise self.Refused("Google refuses direct requests and Oxylabs can't be used")
        return None, error, 0

    def _direct(self, url):
        r = self.direct.hop(url)
        to = r.get("location") or ""
        if r["status"] in (403, 429) or (domain(to).endswith("google.com") and urlsplit(to).path.startswith("/sorry")):
            print(f"[redirects] Google refuses direct requests (HTTP {r['status']}): using Oxylabs.")
            self.direct_open = False
            return None, None
        return (to, None) if store.is_page(to) else (None, r["error"] or f"HTTP {r['status']}, no page in Location")

    def _oxylabs(self, url):
        """(target, error, cost); all empty when Oxylabs refuses the account."""
        self.oxylabs_left -= 1
        try:
            r = oxylabs.scrape(url, False, config.SCRAPER["location"], OXYLABS_TIMEOUT_S)
        except retry.KeyRejected as e:
            self.oxylabs_left = 0
            alerts.key_rejected(self.con, "oxylabs", e)
            return None, None, 0
        except (oxylabs.ScrapeError, requests.RequestException) as e:   # a failed scrape isn't charged
            return None, f"{type(e).__name__}: {e}"[:300], 0
        except oxylabs.BadReply as e:
            return None, f"Oxylabs reply: {e}"[:300], oxylabs.PRICES["page"]
        to = (r.get("metadata") or {}).get("url") or ""
        return (to, None, oxylabs.PRICES["page"]) if store.is_page(to) else \
            (None, "Oxylabs: no page in metadata.url", oxylabs.PRICES["page"])


def resolve(con, seconds=None, direct=None):
    """Look up the pending redirects, newest answers first, for up to `seconds` (None: all of them), and extract each
    answer again as soon as its own are done. Commits per answer. Returns counts."""
    rows = con.execute(
        "SELECT x.id, x.response_id, x.url, x.attempts, r.engine, u.provider FROM source_redirects x "
        "JOIN responses r ON r.id = x.response_id JOIN runs u ON u.id = r.run_id "
        "WHERE x.status = 'pending' ORDER BY x.response_id DESC, x.id").fetchall()
    counts = Counter()
    if not rows:
        return counts
    resolver, brands = Resolver(con, direct), load_brands(con)
    until = time.monotonic() + seconds if seconds is not None else None
    refused = False
    for response_id, group in groupby(rows, key=lambda r: r["response_id"]):
        if refused or (until and time.monotonic() > until):
            break
        found = False
        for row in group:
            try:
                target, error, cost = resolver.lookup(row["url"])
            except Resolver.Refused as e:
                print(f"[redirects] Stopped: {e}. The next tick tries again.")
                refused = True
                break
            attempts = row["attempts"] + 1
            status = "resolved" if target else "failed" if attempts >= MAX_ATTEMPTS else "pending"
            con.execute("UPDATE source_redirects SET target = ?, status = ?, attempts = ?, error = ?, cost = cost + ?, "
                        "checked_at = ? WHERE id = ?",
                        (target, status, attempts, error, cost,
                         datetime.now(timezone.utc).isoformat(timespec="seconds"), row["id"]))
            counts["to retry" if status == "pending" else status] += 1
            found = found or bool(target)
        if found:
            _extract(con, response_id, row["engine"], row["provider"], brands)
        con.commit()
    counts["left"] = con.execute("SELECT COUNT(*) FROM source_redirects WHERE status = 'pending'").fetchone()[0]
    print("[redirects] " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return counts


def _extract(con, response_id, engine, provider, brands):
    """The answer again, now with its targets. One that fails is marked as at collection; the others go on."""
    try:
        with db.savepoint(con):
            store.extract(con, response_id, engine, provider, store.raw_reply(con, response_id))
            mentions.mentions(con, [response_id], brands)
            light.answer(con, response_id)
    except Exception as e:
        traceback.print_exc()
        con.execute("UPDATE responses SET status = 'failed', error = ? WHERE id = ?",
                    (store.parse_error(e), response_id))
