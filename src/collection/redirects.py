"""Google's redirect links in AI answers (google.com/goto?url=<opaque token>), resolved to the pages they lead to.

Oxylabs returns AI Mode's sources as these redirects. The token holds no readable URL, so each one takes a request;
extraction stays offline: store.extract() records an answer's redirects in `source_redirects` as `pending`, resolve()
looks them up and extracts the answer again, which then has its sources. The tick calls it after collection and any
re-extraction, so the redirects a new parser version finds in stored answers are resolved the same way.

Two routes: a direct GET that reads only the Location header (the page itself is the scraper's job), and Oxylabs' page
endpoint, at most SCRAPER["max_oxylabs_per_run"] per call of resolve(). Oxylabs loads the target page, so it fails
when that page does.
config.REDIRECTS says which are used, in which order ("proxy"), and whether Google's robots.txt is obeyed
("obey_robots", the default): it disallows these links, so nothing is then looked up and they stay `pending`. One
attempt per call of resolve(), MAX_ATTEMPTS in all; then the redirect is `failed` and its source stays out. When no
route can be used (Google refuses us, Oxylabs isn't available), resolve() stops without using an attempt."""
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

MAX_ATTEMPTS = 3
OXYLABS_TIMEOUT_S = 60


class Resolver:
    """The routes config.REDIRECTS allows, for one resolve() call. lookup() returns (target or None, error, cost); raises
    Refused when no route can be used any more."""

    class Refused(Exception):
        pass

    def __init__(self, con, direct):
        self.con, self.direct = con, direct
        self.direct_open = True
        self.order = {"never": [self._direct], "fallback": [self._direct, self._oxylabs],
                      "first": [self._oxylabs, self._direct]}[config.REDIRECTS["proxy"]]
        self.oxylabs_left = config.SCRAPER["max_oxylabs_per_run"] if oxylabs.authorize() else 0

    def lookup(self, url):
        errors, cost = [], 0
        for route in self.order:
            target, error, spent_now = route(url)
            cost += spent_now
            if target:
                return target, None, cost
            if error:
                errors.append(error)
        if not errors:
            raise self.Refused("Google refuses direct requests or they are off, and Oxylabs can't be used or is off")
        return None, "; ".join(errors), cost

    # Each route returns (target, error, cost); all empty when it can't be used (now).

    def _direct(self, url):
        if not self.direct_open:
            return None, None, 0
        r = self.direct.hop(url)
        to = r.get("location") or ""
        if r["status"] in (403, 429) or (domain(to).endswith("google.com") and urlsplit(to).path.startswith("/sorry")):
            print(f"[redirects] Google refuses direct requests (HTTP {r['status']}).")
            self.direct_open = False
            return None, None, 0
        return (to, None, 0) if store.is_page(to) else \
            (None, r["error"] or f"HTTP {r['status']}, no page in Location", 0)

    def _oxylabs(self, url):
        if self.oxylabs_left <= 0:
            return None, None, 0
        self.oxylabs_left -= 1
        price = config.PROVIDER_PRICES["oxylabs"]["page"]
        try:
            r = oxylabs.scrape(url, False, config.SCRAPER["location"], OXYLABS_TIMEOUT_S)
        except retry.KeyRejected as e:
            self.oxylabs_left = 0
            alerts.key_rejected(self.con, "oxylabs", e)
            return None, None, 0
        except (oxylabs.ScrapeError, requests.RequestException) as e:   # a failed scrape isn't charged
            return None, f"{type(e).__name__}: {e}"[:300], 0
        except oxylabs.BadReply as e:
            return None, f"Oxylabs reply: {e}"[:300], price
        to = (r.get("metadata") or {}).get("url") or ""
        return (to, None, price) if store.is_page(to) else \
            (None, "Oxylabs: no page in metadata.url", price)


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
    con.commit()   # no transaction while robots.txt is read
    direct = direct or web.Direct()
    if config.REDIRECTS["obey_robots"] and not web.Robots(direct).allowed(rows[0]["url"]):
        print(f"[redirects] {len(rows)} not looked up: Google's robots.txt disallows them (redirects.obey_robots).")
        return Counter({"not looked up (robots.txt)": len(rows)})
    resolver, brands = Resolver(con, direct), load_brands(con)
    con.commit()   # nor while a redirect is looked up
    until = time.monotonic() + seconds if seconds is not None else None
    refused = False
    for response_id, group in groupby(rows, key=lambda r: r["response_id"]):
        if refused or (until and time.monotonic() > until):
            break
        looked_up, found = [], False   # all of the answer's lookups first, then its writes in one transaction
        for row in group:
            try:
                looked_up.append((row, *resolver.lookup(row["url"])))
            except Resolver.Refused as e:
                print(f"[redirects] Stopped: {e}. The next tick tries again.")
                refused = True
                break
        for row, target, error, cost in looked_up:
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
            mentions.object_brands(con, [response_id], brands)
            light.answer(con, response_id)
    except Exception as e:
        traceback.print_exc()
        con.execute("UPDATE responses SET status = 'failed', error = ? WHERE id = ?",
                    (store.parse_error(e), response_id))
