"""Page type and URL facts of a page: pure rules, no database (analysis/light.py feeds them). The rules and their
order are in docs/database.md ("Light analyses"); the first that matches wins. The words here hold for any industry; an
instance adds those of its own (config.PAGE_WORDS)."""
import re
from functools import lru_cache
from urllib.parse import urlsplit

import config

PAGE_TYPES = ("video", "social_post", "thread", "home", "product", "listing", "article", "other", "unknown")

LANG_ROOT = re.compile(r"^/(?:[a-z]{2}(?:[-_][a-z]{2})?|index\.(?:html?|php))/?$", re.I)
PRODUCT_PATHS = ("product", "products")
PRODUCT_SCHEMAS = {"Product", "Offer", "AggregateOffer"}
ARTICLE_TYPES = {"Article", "NewsArticle", "BlogPosting", "og:article"}
VIDEO = re.compile(r"youtube\.com/(?:watch|shorts/|embed/)|youtu\.be/|tiktok\.com/@[^/]+/video/|"
                   r"instagram\.com/(?:reel|tv)/|facebook\.com/(?:watch|reel|[^/]+/videos/)|vimeo\.com/\d", re.I)
LISTING_NOUNS = ("alternatives", "picks")
LISTING_VERBS = ("try",)
MIN_ARTICLE_WORDS = 300


def _any(words):
    return "(?:" + "|".join(re.escape(w) for w in words) + ")"


@lru_cache(maxsize=8)
def _patterns(paths, nouns, verbs):
    """(a product page's path segment, a listing's title), for the instance's words added to the core's."""
    segment = re.compile(rf"^{_any((*PRODUCT_PATHS, *paths))}(?:-|$)", re.I)   # also "products-from-the-north"
    title = re.compile(
        r"\btop \d+\b|\b\d+ (?:best|top|most)\b|"
        rf"\b\d+ [\w\s'’&-]{{0,40}}?\bto {_any((*LISTING_VERBS, *verbs))}\b|"
        r"\bbest\b(?! (?:time|times|way|ways|month|months|season|seasons|price|prices|deal|deals)\b)|"
        rf"\b(?:most|finest|greatest|top|\d+)\b[\w\s'’&-]{{0,40}}?\b{_any((*LISTING_NOUNS, *nouns))}\b|"
        r"\bvs\.?\s|\bversus\b|\bcompar|\balternatives\b", re.I)
    return segment, title


def path(url):
    return urlsplit(url).path or "/"


def is_home(url):
    p = path(url)
    return p == "/" or bool(LANG_ROOT.match(p))


def path_depth(url):
    return len([s for s in path(url).split("/") if s])


def page_type(url, domain_type, version=None):
    """(page_type, rule). `version`: None when the page has no content, else a dict with title, meta_types (list),
    published, words and heading_brands (tracked brands named in its headings)."""
    words = config.PAGE_WORDS
    segment, listing_title = _patterns(*(tuple(words[k]) for k in ("product_paths", "listing_nouns", "listing_verbs")))
    role = config.role(domain_type)
    home = is_home(url)
    if role == "social":
        return ("video", "social:video") if VIDEO.search(url) else ("social_post", "social")
    if role == "forum" and not home:
        return "thread", "forum"
    if home:
        return "home", "home"
    meta = set(version.get("meta_types") or []) if version else set()
    if any(segment.match(s) for s in path(url).split("/")):
        return "product", "product:path"
    sold = PRODUCT_SCHEMAS.union(words["product_schemas"])
    if meta & sold and not meta & ARTICLE_TYPES:        # a Product nested in a blog post's JSON-LD is no shop
        return "product", "product:meta"
    if version is None:
        return "unknown", "no_version"
    if listing_title.search(version.get("title") or ""):
        return "listing", "listing:title"
    if (version.get("heading_brands") or 0) >= 3:       # a section per brand; not a review naming others in passing
        return "listing", "listing:brands"
    if meta & ARTICLE_TYPES:
        return "article", "article:meta"
    if version.get("published") and (version.get("words") or 0) >= MIN_ARTICLE_WORDS:
        return "article", "article:dated"
    return "other", "other"
