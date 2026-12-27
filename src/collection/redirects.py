"""Google's redirect links in AI answers (google.com/goto?url=<opaque token>), resolved to the pages they lead to.

Oxylabs returns AI Mode's sources as these redirects. The token holds no readable URL, so each one takes a request;
extraction stays offline: store.extract() records a reply's redirects in `reply_redirects` as `pending` and the reply
waits; resolve() looks them up, then has the reply read (collection/reading.py), once. The tick calls it after
collection; the redirects that a new parser finds in stored replies are looked up the same way, and so are those tried
again by hand (storage/retries.py). A reply that has an answer keeps it meanwhile, and is read for the request that had
them looked up (reply_redirects.request_id).

Two routes: a direct GET that reads only the Location header (the page itself is the scraper's job), and Oxylabs' page
endpoint, at most SCRAPER["max_oxylabs_per_run"] per call of resolve(). Oxylabs loads the target page, so it fails
when that page does.
config.REDIRECTS says which are used, in which order ("proxy"), and whether Google's robots.txt is obeyed
("obey_robots", the default): it disallows these links, so they are then `given_up` at once. One attempt per call of
resolve(), config.REDIRECT_ATTEMPTS in all; then the redirect is `failed` and its source stays out. When no route can
be used (Google refuses us, Oxylabs isn't available), resolve() stops without using an attempt, and they wait: until the
provider's next collection opens (replies.close_older()), which gives them up. Those of a reply that arrived after that
have nothing to wait for: they are given up when resolve() stops, so that their collection can end. Those of a request
about the past are given up once no route could be used for alerts.GIVE_UP_AFTER and the request is as old as that; they
can be tried again by hand."""
import time
from collections import Counter
from datetime import datetime, timezone
from itertools import groupby
from urllib.parse import urlsplit

import requests

import config
from analysis import light
from collection import reading
from common.urls import domain
from connectors import oxylabs, retry, web
from extraction import parser_version, store
from storage import alerts
from storage.health import FORBIDDEN

OXYLABS_TIMEOUT_S = 60


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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
    """Look up the pending redirects, newest replies first, for up to `seconds` (None: all of them; 0: none), and
    read each reply as soon as its own are done. Commits per reply. Returns counts."""
    rows = con.execute(
        "SELECT x.id, x.reply_id, x.url, x.attempts, x.request_id, r.engine, r.collection_id, c.provider, "
        "CASE WHEN c.ended_at IS NULL AND c.id NOT IN (SELECT MAX(id) FROM collections GROUP BY provider) "
        "THEN 1 ELSE 0 END AS late FROM reply_redirects x "
        "JOIN replies r ON r.id = x.reply_id JOIN collections c ON c.id = r.collection_id "
        "WHERE x.status = 'pending' ORDER BY x.reply_id DESC, x.id").fetchall()
    counts = Counter()
    if not rows:
        alerts.links_ok(con)
        con.commit()
        return counts
    con.commit()   # no transaction while robots.txt is read
    direct = direct or web.Direct()
    if config.REDIRECTS["obey_robots"] and not web.Robots(direct).allowed(rows[0]["url"]):
        print(f"[redirects] {len(rows)} not looked up: {FORBIDDEN}.")
        give_up(con, FORBIDDEN)
        con.commit()
        return Counter({"not looked up (robots.txt)": len(rows)})
    resolver, setup = Resolver(con, direct), light.load(con)
    con.commit()   # nor while a redirect is looked up
    until = time.monotonic() + seconds if seconds is not None else None
    refused, lookups = False, 0
    for reply_id, group in groupby(rows, key=lambda r: r["reply_id"]):
        if refused or (until is not None and time.monotonic() >= until):
            break
        looked_up, left = [], 0   # all of the reply's lookups first, then its writes in one transaction
        for row in (group := list(group)):
            try:
                looked_up.append((row, *resolver.lookup(row["url"])))
            except Resolver.Refused as e:
                print(f"[redirects] Stopped: {e}. The next tick tries again.")
                refused = True
                break
        still = len(looked_up) == len(group)
        for row, target, error, cost in looked_up:
            attempts = row["attempts"] + 1
            status = "resolved" if target else "failed" if attempts >= config.REDIRECT_ATTEMPTS else "pending"
            if not con.execute("UPDATE reply_redirects SET target = ?, status = ?, attempts = ?, error = ?, "
                               "checked_at = ? WHERE id = ? AND status = 'pending'",
                               (target, status, attempts, error, _now(), row["id"])).rowcount:
                status, still = "given up meanwhile", False   # its request was declined: the reply stays as it is
            con.execute("UPDATE reply_redirects SET cost = cost + ? WHERE id = ?", (cost, row["id"]))
            counts["to retry" if status == "pending" else status] += 1
            left += status == "pending"
        lookups += len(looked_up)
        if still and not left:
            counts["not read"] += _read(con, {**group[0], "id": reply_id}, setup, _request(group)) == "not read"
        con.commit()
    if refused and (late := sorted({r["collection_id"] for r in rows if r["late"]})):
        give_up(con, "not looked up: no route could be used, and the next collection has started", late)
        con.commit()
    if lookups:
        alerts.links_ok(con)
        con.commit()
    elif refused and alerts.links_refused(con) >= alerts.GIVE_UP_AFTER:
        before = (datetime.now(timezone.utc) - alerts.GIVE_UP_AFTER).isoformat(timespec="seconds")
        give_up(con, f"not looked up: no route could be used for {alerts.GIVE_UP_AFTER.days} days", asked_before=before)
    con.commit()
    counts["left"] = con.execute("SELECT COUNT(*) FROM reply_redirects WHERE status = 'pending'").fetchone()[0]
    con.commit()
    counts = Counter({k: v for k, v in counts.items() if v or k == "left"})
    print("[redirects] " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return counts


def _request(redirects):
    """The request a reply's redirects are looked up for, if any: the latest."""
    return max((r["request_id"] for r in redirects if r["request_id"]), default=None)


def _read(con, reply, setup, request, last=False):
    """Read a reply whose redirects are done. One that today's parser has read already is read again only if a redirect
    looked up for the request found its page: nothing else can differ. After an error the redirects are `failed`, so
    that they can be tried again."""
    if request is None:
        return reading.read(con, reply, setup, last)
    had = con.execute("SELECT a.parser_version FROM replies r JOIN answers a ON a.id = r.answer_id WHERE r.id = ?",
                      (reply["id"],)).fetchone()
    if had and had[0] == parser_version(reply["provider"], reply["engine"]) and not con.execute(
            "SELECT 1 FROM reply_redirects WHERE reply_id = ? AND request_id = ? AND status = 'resolved'",
            (reply["id"], request)).fetchone():
        return "nothing new"
    if (state := reading.read(con, reply, setup, last, request)) == "not read":
        con.execute("UPDATE reply_redirects SET status = 'failed', target = NULL, error = ? "
                    "WHERE reply_id = ? AND request_id = ? AND status = 'resolved'",
                    ("found, but its reply met an error when it was read again", reply["id"], request))
    return state


def give_up(con, why, collection_ids=None, last=False, asked_before=None):
    """Stop waiting for the pending redirects (of these collections, or of the requests asked until then; neither: all)
    and read their replies without them (last: reading.read()'s). The caller commits."""
    where, args = "x.status = 'pending'", []
    if collection_ids is not None:
        where += f" AND r.collection_id IN ({','.join('?' * len(collection_ids))})"
        args = list(collection_ids)
    if asked_before is not None:
        where += " AND x.request_id IN (SELECT id FROM redo_requests WHERE requested_at <= ?)"
        args.append(asked_before)
    replies = con.execute("SELECT r.id, r.engine, c.provider, MAX(x.request_id) AS request_id FROM reply_redirects x "
                          "JOIN replies r ON r.id = x.reply_id JOIN collections c ON c.id = r.collection_id "
                          f"WHERE {where} GROUP BY r.id, r.engine, c.provider ORDER BY r.id", args).fetchall() \
        if collection_ids != [] else []
    setup = light.load(con) if replies else None
    for r in replies:
        con.execute("UPDATE reply_redirects SET status = 'given_up', error = ?, checked_at = ? "
                    "WHERE reply_id = ? AND status = 'pending'", (why, _now(), r["id"]))
        _read(con, r, setup, r["request_id"], last)
    return len(replies)
