"""URLs as the pipeline identifies them: a page's url_key, the cleaned URL the scraper fetches, the domain, and the
passages a #:~:text= fragment points at. url_key()'s rules are pinned by tests/test_urls.py; changing them needs a
step that remaps pages.url_key (docs/database.md, "Tracing a page back to its answers")."""
import re
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse, urlsplit, urlunsplit


def domain(url):
    try:
        return urlparse(url).netloc.lower().removeprefix("www.")
    except Exception:
        return ""


def in_domains(domain, names):
    """domain is one of names, or a subdomain of one."""
    return any(domain == n or domain.endswith("." + n) for n in names)


# ---- URLs --------------------------------------------------------------------------------------------------------

TRACKING = re.compile(r"(utm_.*|gclid|fbclid|srsltid|mc_.*|ref|ref_src)", re.I)


def clean_url(url):
    """The URL as cited, minus its fragment and tracking parameters: what the scraper fetches."""
    s = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(s.query, keep_blank_values=True) if not TRACKING.fullmatch(k)]
    return urlunsplit((s.scheme, s.netloc, s.path, urlencode(query, quote_via=quote), ""))


def url_key(url):
    """The normalised URL that identifies a page: https, lower-case host without www. and default port, no fragment
    or tracking parameters, the other parameters sorted, percent-encoding made uniform, no trailing / except on the
    root. The path keeps its case. Sources reach pages through it, so changing these rules needs a step that remaps
    pages.url_key (tests/test_urls.py pins them)."""
    s = urlsplit(url.strip())
    host = (s.hostname or "").lower().removeprefix("www.")
    if s.port and s.port not in (80, 443):
        host += f":{s.port}"
    path = quote(unquote(s.path), safe="/;:@&=+$,!~*'()")
    path = path.rstrip("/") or "/"
    query = sorted((k, v) for k, v in parse_qsl(s.query, keep_blank_values=True) if not TRACKING.fullmatch(k))
    return urlunsplit(("https", host, path, urlencode(query, quote_via=quote), ""))


def text_fragment(url):
    """The passages a #:~:text= fragment points at, decoded: [prefix-,]start[,end][,-suffix] -> "start … end"."""
    try:
        frag = urlsplit(url).fragment
    except ValueError:   # an unreadable URL (a broken IPv6 host): the parsers drop it (parsers.common.usable)
        return []
    if ":~:" not in frag:
        return []
    out = []
    for directive in frag.split(":~:", 1)[1].split("&"):
        if not directive.startswith("text="):
            continue
        parts = directive[5:].split(",")
        if len(parts) > 1 and parts[0].endswith("-"):
            parts = parts[1:]
        if len(parts) > 1 and parts[-1].startswith("-"):
            parts = parts[:-1]
        text = " … ".join(unquote(p).strip() for p in parts if p)
        if text:
            out.append(text)
    return out
