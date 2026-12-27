"""Helpers the providers' parsers share, to build the objects of extraction/model.py."""
import math
import re
import unicodedata

from common.urls import domain, text_fragment, url_key
from extraction.model import CITED, LISTED, Offer, Organic, Source
from extraction.parsers import google

# Bump after changing anything here (source(), usable(), price(), the quote rules), extraction/model.py or
# extraction/store.py's by_page(). What is read already stays as it is (see extraction/__init__.py).
VERSION = 7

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


# ---- Cards: products, ads, places ----------------------------------------------------------------------------------
# A field that is missing, empty or of another type than expected is None: a half-empty card never fails an answer.

def cards(o):
    """The cards in a list, or in a block that holds them as `items`."""
    if isinstance(o, dict):
        o = o.get("items")
    return [x for x in o if isinstance(x, dict)] if isinstance(o, list) else []


def text(o):
    """A text, or the one of a block {"text": …}."""
    if isinstance(o, dict):
        o = o.get("text")
    return (o.strip() or None) if isinstance(o, str) else None


def texts(o):
    return [t for x in o if (t := text(x))] if isinstance(o, list) else []


# A number as shown: 1,187.30 or 1.187,30. "1.187" with three decimals can be either of two numbers: not read.
_NUMBER = (r"(?P<us>[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]{1,2})?|[0-9]+(?:\.[0-9]{1,2})?)"
           r"|(?P<eu>[0-9]{1,3}(?:\.[0-9]{3})+,[0-9]{1,2}|[0-9]+,[0-9]{1,2})")
# A price as shown: one number with a currency symbol or a code before or after it, maybe "Was" for an old price. Any
# other text (a range, "from", "5 Mio") is not read. A cent sign counts hundredths, so it is no currency.
_SYMBOLS = "".join(c for c in map(chr, range(0x10000)) if unicodedata.category(c) == "Sc" and c not in "¢￠")
_SIGN = rf"(?:[{re.escape(_SYMBOLS)}]|[A-Z]{{3}})"
SHOWN = re.compile(rf"(?:Was\s+)?(?:(?P<before>{_SIGN})\s*)?(?:{_NUMBER})(?:\s*(?P<after>{_SIGN}))?")
INTEGER_MAX = 2**31 - 1   # Postgres: a larger one doesn't fit its column


def _read(match):
    n = float(match["us"].replace(",", "") if match["us"] else match["eu"].replace(".", "").replace(",", "."))
    return n if math.isfinite(n) else None


def amount(value):
    """A number, or a text that is one: not negative, else None."""
    if isinstance(value, str):
        m = re.fullmatch(_NUMBER, value.strip())
        return _read(m) if m else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) and value >= 0 else None
    except OverflowError:   # an integer beyond every float
        return None


def count(value):
    """A whole number, or a text of digits, maybe with commas between the thousands."""
    if isinstance(value, str) and not re.fullmatch(r"[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+", value.strip()):
        return None
    n = amount(value)
    return int(n) if n is not None and n == int(n) and n <= INTEGER_MAX else None


def price(value, shown, code):
    """(amount, currency): the amount as the reply's number, else read from the text it shows; the currency as the code
    the reply gives, else the sign shown, as it is: several currencies share "$", so it is never made a code."""
    n = amount(value)
    m = SHOWN.fullmatch(shown.strip()) if isinstance(shown, str) else None
    if m and (m["before"] and m["after"] or _read(m) is None):
        m = None
    if n is None and m:
        n = _read(m)
    return n, text(code) or (m and (m["before"] or m["after"])) or None


def ad_link(url, shown=None):
    """(url, site) of one of Google's ads: its link as the reply gives it, often Google's own redirect, and the domain
    the ad shows ("https://shop.example › gardens", with or without the scheme), None when it shows none."""
    host = (text(shown) or "").split("›")[0].strip()
    site = domain(host if "://" in host else f"https://{host}")
    return google.absolute(text(url)), site if re.fullmatch(r"(?:[\w-]+\.)+[\w-]+", site) else None


def offer(merchant, url, now, before, code):
    """A list of one Offer, or none when there is neither a merchant nor a price. now, before: (number, text shown)."""
    n, currency = price(*now, code)
    o = Offer(text(merchant), n, price(*before, code)[0], currency, google.absolute(text(url)))
    return [o] if o.merchant or o.price is not None else []
