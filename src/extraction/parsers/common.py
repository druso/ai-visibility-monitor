"""What every parser returns, and the helpers the providers' parsers share.

A parser's output (one answer): answer_md, answer_text, model, has_answer, its sources by type (SOURCE_TYPES, defined
in docs/database.md): cited (the engine's source list), inline (links in the answer text), listed
(Gemini's Sources panel); plus organic (Google organic results, SEO, not a source). Each source is a source() dict;
extraction/store.py merges them per page.
"""
import re
from urllib.parse import urlsplit

from common.urls import domain, text_fragment, url_key

# Bump after changing anything here (source(), usable(), the quote rules) or extraction/store.py's by_page():
# every answer is then re-extracted (see extraction/__init__.py).
VERSION = 5


def source(url, title="", source_name="", description="", answer_quote=""):
    """One source as the parsers return it. Page quotes come from the URL's #:~:text= fragment."""
    return {"url": url, "title": (title or "").strip(), "source_name": (source_name or "").strip(),
            "description": (description or "").strip(), "page_quotes": text_fragment(url),
            "answer_quotes": [answer_quote.strip()] if answer_quote and answer_quote.strip() else []}


def cits(items, quote_field=None, name_field="source"):
    """Sources from a list of {url, title, ...}. quote_field: the field holding the answer sentence, if any;
    name_field: the one holding the source's name."""
    out = []
    for c in items or []:
        if isinstance(c, dict) and c.get("url"):
            out.append(source(c["url"], c.get("title") or c.get("source"), c.get(name_field) or "",
                              c.get("description") or "", plain(c.get(quote_field) or "") if quote_field else ""))
    return out


# Google local-pack cards put their button labels before the text ("Call Directions Website Best for…",
# "CallDirectionsWebsiteGrand Hotel"). A label is stripped only before a capitalised word, so a sentence starting
# with the word ("Call ahead to book", "Directions from the airport") keeps it.
_BUTTONS = re.compile(r"^(?:(?:Call|Directions|Website)\s*(?=[A-Z]))+")


def strip_buttons(text):
    return _BUTTONS.sub("", text)


def collect_links(o, answer_quote=""):
    """Pull every {url, title} pair out of a nested block. A block with both `text` and `references` (an AI
    Overview fragment or bullet point) is the answer text its references back."""
    out = []
    if isinstance(o, dict):
        if isinstance(o.get("references"), list) and isinstance(o.get("text"), str):
            answer_quote = strip_buttons(o["text"])
        url = o.get("url") or o.get("link")
        if isinstance(url, str) and url.startswith("http"):
            out.append(source(url, o.get("title") or o.get("source"), o.get("source") or "", "", answer_quote))
        for v in o.values():
            out += collect_links(v, answer_quote)
    elif isinstance(o, list):
        for v in o:
            out += collect_links(v, answer_quote)
    return out


def readable(url):
    """url_key() can read the URL (it raises on a bad port or a broken IPv6 host, which an engine may cite)."""
    try:
        url_key(url)
        return True
    except ValueError:
        return False


def dedupe(links):
    """Organic results: drop repeats, unreadable URLs and google.com links."""
    seen, out = set(), []
    for l in links:
        url = l.get("url")
        if url and isinstance(url, str) and url not in seen and readable(url) and domain(url) != "google.com":
            seen.add(url)
            out.append({"title": l.get("title") or "", "url": url, "domain": domain(url)})
    return out


def is_redirect(url):
    """Google's redirect to a source's page (google.com/goto?url=<opaque token>)."""
    return domain(url) == "google.com" and urlsplit(url).path == "/goto"


def usable(sources):
    """Drop sources without an http(s) URL, URLs url_key() can't read and google.com links (searches, map links),
    except Google's redirects to a page: extraction/store.py swaps those for the page."""
    return [x for x in sources if x["url"].startswith("http") and readable(x["url"])
            and (domain(x["url"]) != "google.com" or is_redirect(x["url"]))]


def follow(sources, targets):
    """The sources with each redirect swapped for its page ({redirect: page URL}); one not resolved is left out."""
    out = []
    for x in sources:
        if is_redirect(x["url"]):
            if x["url"] not in targets:
                continue
            x = {**x, "url": targets[x["url"]], "page_quotes": text_fragment(targets[x["url"]])}
        out.append(x)
    return out


def plain(md):
    """A markdown paragraph as plain text: no list/heading markers, emphasis or link targets."""
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)
    md = re.sub(r"^\s*(?:[*+-]|\d+\.|#+)\s+", "", md.strip(), flags=re.M)
    return re.sub(r"\s+", " ", md.replace("**", "")).strip()


def chip_quotes(blocks, sources):
    """ChatGPT's source chips sit after the paragraph they back and name one source's domain (plus "+N" others,
    unnamed). The paragraph becomes that source's answer quote, but only when exactly one cited page in the answer
    has that domain, so no quote is given to the wrong page."""
    sources = [x for x in sources if readable(x["url"])]   # usable() drops the others later
    pages = {}
    for x in sources:
        pages.setdefault(domain(x["url"]), set()).add(url_key(x["url"]))
    last, skip = "", 0
    for kind, value in blocks:
        if kind == "chip":
            if last and len(pages.get(value, ())) == 1:
                key = next(iter(pages[value]))
                for x in sources:
                    if url_key(x["url"]) == key and last not in x["answer_quotes"]:
                        x["answer_quotes"].append(last)
                        break
            skip = 2           # the chip's source name, then maybe "+N"
        elif skip and (skip == 2 or re.fullmatch(r"\+\d+", value.strip())):
            skip -= 1
        else:
            skip = 0
            if value.strip():
                last = plain(value)


SOURCE_TYPES = ("cited", "inline", "listed")   # how an answer uses a page; defined in docs/database.md
