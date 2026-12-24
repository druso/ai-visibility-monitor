"""Helpers the providers' parsers share, to build the objects of extraction/model.py."""
import re

from common.urls import domain, text_fragment, url_key
from extraction.model import CITED, LISTED, Organic, Source
from extraction.parsers import google

# Bump after changing anything here (source(), usable(), the quote rules), extraction/model.py or extraction/store.py's
# by_page(): every answer is then re-extracted (see extraction/__init__.py).
VERSION = 6

# How a reply uses a page: (role, marked, linked).
MARKED = (CITED, True, False)
LINKED = (CITED, False, True)
IN_LIST = (LISTED, False, False)
UNKNOWN = (None, None, None)


def source(url, how, title="", source_name="", description="", answer_quote=""):
    """One source, used as `how` says. Page quotes come from the URL's #:~:text= fragment."""
    role, marked, linked = how
    quote = (answer_quote or "").strip()
    return Source(url, role, marked, linked, (title or "").strip(), (source_name or "").strip(),
                  (description or "").strip(), text_fragment(url), [quote] if quote else [])


def cits(items, how, quote_field=None, name_field="source"):
    """Sources from a list of {url, title, ...}. quote_field: the field holding the answer sentence, if any;
    name_field: the one holding the source's name."""
    out = []
    for c in items or []:
        if isinstance(c, dict) and c.get("url"):
            out.append(source(c["url"], how, c.get("title") or c.get("source"), c.get(name_field) or "",
                              c.get("description") or "", plain(c.get(quote_field) or "") if quote_field else ""))
    return out


def collect_links(o, how, answer_quote=""):
    """Pull every {url, title} pair out of a nested block. A block with both `text` and `references` (an AI
    Overview fragment or bullet point) is the answer text its references back."""
    out = []
    if isinstance(o, dict):
        if isinstance(o.get("references"), list) and isinstance(o.get("text"), str):
            answer_quote = google.strip_buttons(o["text"])
        url = o.get("url") or o.get("link")
        if isinstance(url, str) and url.startswith("http"):
            out.append(source(url, how, o.get("title") or o.get("source"), o.get("source") or "", "", answer_quote))
        for v in o.values():
            out += collect_links(v, how, answer_quote)
    elif isinstance(o, list):
        for v in o:
            out += collect_links(v, how, answer_quote)
    return out


def readable(url):
    """url_key() can read the URL (it raises on a bad port or a broken IPv6 host, which an engine may cite)."""
    try:
        url_key(url)
        return True
    except ValueError:
        return False


def organic(items, url_field="url"):
    """Google's organic results: no repeats, unreadable URLs or google.com links."""
    seen, out = set(), []
    for o in items or []:
        url = o.get(url_field) or o.get("url")
        if url and isinstance(url, str) and url not in seen and readable(url) and domain(url) != "google.com":
            seen.add(url)
            out.append(Organic(url, o.get("title") or "", domain(url)))
    return out


def usable(sources):
    """Drop sources without an http(s) URL, URLs url_key() can't read and google.com links (searches, map links),
    except Google's redirects to a page: extraction/store.py swaps those for the page."""
    return [x for x in sources if x.url.startswith("http") and readable(x.url)
            and (domain(x.url) != "google.com" or google.is_redirect(x.url))]


def plain(md):
    """A markdown paragraph as plain text: no list/heading markers, emphasis or link targets."""
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    md = re.sub(r"^\s*(?:[*+-]|\d+\.|#+)\s+", "", md.strip(), flags=re.M)
    return re.sub(r"\s+", " ", md.replace("**", "")).strip()
