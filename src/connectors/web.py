"""The direct route to any web site: a GET through requests, with the SSRF guard on every redirect hop, the
connection pinned to the checked address, a delay per host, browser-like headers, and robots.txt. No database.
Settings: config.SCRAPER (timeouts, sizes, redirects, user agents, per-host delay)."""
import ipaddress
import random
import re
import socket
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import requests
from requests.adapters import HTTPAdapter

import config


def cfg():
    return config.SCRAPER


# ---- Safety: SSRF guard and robots.txt ---------------------------------------------------------------------------

def unsafe(url, resolve=socket.getaddrinfo):
    """(refused, reason, ips): `unsafe` when the URL must not be fetched, `unresolved` when its host's name lookup
    failed (it may work later), or None, with the host's addresses (to connect to the checked one). The URLs come from
    AI answers, and the cron service shares a private network with Postgres."""
    s = urlsplit(url)
    if s.scheme not in ("http", "https"):
        return "unsafe", "not http(s)", []
    if s.username or s.password:
        return "unsafe", "credentials in the URL", []
    try:
        port = s.port
    except ValueError:
        return "unsafe", "bad port", []
    if port not in (None, 80, 443):
        return "unsafe", f"port {port}", []
    host = (s.hostname or "").rstrip(".").lower()
    if not host or host == "localhost" or host.endswith((".internal", ".local", ".localhost")):
        return "unsafe", f"internal host {host!r}", []
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            ips = sorted({ipaddress.ip_address(a[4][0].split("%")[0]) for a in resolve(host, None)},
                         key=lambda ip: (ip.version, str(ip)))   # IPv4 first
        except (socket.gaierror, UnicodeError, OSError) as e:
            return "unresolved", f"DNS: {e}", []
    for ip in ips:
        ip4 = getattr(ip, "ipv4_mapped", None) or ip
        if not ip4.is_global or ip4.is_multicast:
            return "unsafe", f"{host} resolves to a non-public address ({ip})", []
    return None, None, [str(ip) for ip in ips]


class Robots:
    """robots.txt per host, fetched once per run through the direct route. Rules for `*` are obeyed. A 4xx means
    no rules; an unreachable robots.txt is taken as no rules too, since the page fetch then fails or escalates."""
    def __init__(self, fetcher):
        self.fetcher, self.cache, self.lock = fetcher, {}, threading.Lock()

    def allowed(self, url):
        s = urlsplit(url)
        base = f"{s.scheme}://{s.netloc}"
        with self.lock:
            entry = self.cache.get(base)
            if entry is None:
                entry = self.cache[base] = {"event": threading.Event(), "parser": None}
                owner = True
            else:
                owner = False
        if owner:
            r = self.fetcher.get(base + "/robots.txt", max_bytes=500_000)
            if r["status"] == 200 and r["body"]:
                p = RobotFileParser()
                p.parse(r["body"].decode("utf-8", "replace").splitlines())
                entry["parser"] = p
            entry["event"].set()
        entry["event"].wait(60)
        return entry["parser"] is None or entry["parser"].can_fetch("*", url)


# ---- Fetching ----------------------------------------------------------------------------------------------------

class HostAdapter(HTTPAdapter):
    """Connects to an IP address while presenting and verifying the original host name (SNI and certificate), so
    the address checked by unsafe() is the one connected to."""
    def __init__(self, host):
        self.host = host
        super().__init__(max_retries=0)

    def init_poolmanager(self, *args, **kwargs):
        kwargs.update(server_hostname=self.host, assert_hostname=self.host)
        super().init_poolmanager(*args, **kwargs)


def browser_headers():
    ua = random.choice(cfg()["user_agents"])
    h = {"User-Agent": ua, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
         "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip, deflate", "Upgrade-Insecure-Requests": "1",
         "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none", "Sec-Fetch-User": "?1"}
    if "Chrome/" in ua:
        v = re.search(r"Chrome/(\d+)", ua).group(1)
        h |= {"sec-ch-ua": f'"Chromium";v="{v}", "Google Chrome";v="{v}", "Not?A_Brand";v="99"',
              "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"' if "Windows" in ua else '"macOS"'}
    return h


class Throttle:
    """At least per_host_delay_s between direct requests to one host. A slot is reserved under the lock
    (next = max(now, last + delay)), so parallel workers can't take the same one."""
    def __init__(self, delay):
        self.delay, self.next, self.lock = delay, {}, threading.Lock()

    def wait(self, host):
        with self.lock:
            slot = max(time.monotonic(), self.next.get(host, 0))
            self.next[host] = slot + self.delay
        time.sleep(max(0, slot - time.monotonic()))


def result(route, **kw):
    """The shape every fetcher returns; errors are returned, not raised. refused: what unsafe() said of the address
    the request, or a redirect of it, would have gone to."""
    return {"route": route, "status": None, "final_url": None, "content_type": "", "body": b"", "cost": 0.0,
            "error": None, "refused": None, **kw}


class Direct:
    """The direct route: requests, redirects followed by hand with the SSRF check on every hop, retries with
    backoff on network errors, 5xx, 429 and 503 (honouring Retry-After up to 60 s)."""
    def __init__(self, throttle=None, resolve=socket.getaddrinfo, session_factory=requests.Session):
        self.throttle = throttle or Throttle(cfg()["per_host_delay_s"])
        self.resolve, self.session_factory = resolve, session_factory

    def get(self, url, max_bytes=None):
        max_bytes = max_bytes or cfg()["max_bytes"]
        headers = browser_headers()
        for _ in range(cfg()["max_redirects"] + 1):
            refused, reason, ips = unsafe(url, self.resolve)
            if refused:
                return result("direct", final_url=url, refused=refused, error=f"{refused}: {reason}")
            r = self._get_with_retries(url, ips, headers, max_bytes)
            if r["status"] in (301, 302, 303, 307, 308) and r.get("location"):
                try:
                    url = urljoin(url, r["location"])
                    urlsplit(url)
                except ValueError:   # e.g. a broken IPv6 host: a fetch error, not a crash
                    return {**r, "error": f"bad redirect: {r['location'][:200]}"}
                continue
            return r
        return result("direct", final_url=url, error="too many redirects")

    def hop(self, url):
        """One request, no redirect followed: `location` in the result says where the URL leads."""
        refused, reason, ips = unsafe(url, self.resolve)
        if refused:
            return result("direct", final_url=url, refused=refused, error=f"{refused}: {reason}")
        return self._get_with_retries(url, ips, browser_headers(), cfg()["max_bytes"])

    def _get_with_retries(self, url, ips, headers, max_bytes):
        """Retries rotate through the host's checked addresses, so one unreachable address (e.g. IPv6 where the
        machine has none) doesn't fail the page."""
        host = urlsplit(url).hostname
        r = None
        for attempt in range(4):
            self.throttle.wait(host)
            r = self._get_once(url, ips[attempt % len(ips)], headers, max_bytes)
            network_error = r["status"] is None and r["error"] != "too large"
            if not (network_error or r["status"] == 429 or (r["status"] or 0) >= 500):
                return r
            retry_after = r.get("retry_after")
            if retry_after is not None and retry_after > 60:
                return r   # longer than that: give up for this run
            if attempt < 3:
                time.sleep(retry_after if retry_after is not None else 2 ** attempt)
        return r

    def _get_once(self, url, ip, headers, max_bytes):
        s = urlsplit(url)
        netloc = f"[{ip}]" if ":" in ip else ip
        if s.port:
            netloc += f":{s.port}"
        target = urlunsplit((s.scheme, netloc, s.path or "/", s.query, ""))
        session = self.session_factory()
        if s.scheme == "https":
            session.mount("https://", HostAdapter(s.hostname))
        try:
            with session.get(target, headers={**headers, "Host": s.netloc}, timeout=cfg()["timeout_s"],
                             allow_redirects=False, stream=True) as resp:
                out = result("direct", status=resp.status_code, final_url=url,
                             content_type=resp.headers.get("Content-Type", ""), location=resp.headers.get("Location"))
                ra = resp.headers.get("Retry-After")
                out["retry_after"] = int(ra) if ra and ra.isdigit() else None
                length = (resp.headers.get("Content-Length") or "").strip()
                if length.isdigit() and int(length) > max_bytes:   # a malformed one counts as absent
                    return {**out, "error": "too large"}
                body = bytearray()
                for chunk in resp.iter_content(65536):
                    body += chunk
                    if len(body) > max_bytes:
                        return {**out, "error": "too large"}
                return {**out, "body": bytes(body)}
        except requests.RequestException as e:
            return result("direct", final_url=url, error=f"{type(e).__name__}: {e}"[:300])
        finally:
            session.close()
