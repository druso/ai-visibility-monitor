"""Page type and URL facts of a page: pure rules, no database (analysis/light.py feeds them). The rules and their
order are in docs/database.md ("Light analyses"); the first that matches wins."""
import re
from urllib.parse import urlsplit

PAGE_TYPES = ("video", "social_post", "thread", "home", "product", "listing", "article", "other", "unknown")

LANG_ROOT = re.compile(r"^/(?:[a-z]{2}(?:[-_][a-z]{2})?|index\.(?:html?|php))/?$", re.I)
PRODUCT_SEGMENT = re.compile(r"^(?:tours?|tickets?|book|booking|bookings|products?|activity|activities|packages?|"
                             r"day-tours?)(?:-|$)", re.I)   # also "tickets-t1", "tours-from-the-city"
PRODUCT_TYPES = {"Product", "Offer", "AggregateOffer", "TouristTrip", "Event", "Hotel", "LodgingBusiness"}
ARTICLE_TYPES = {"Article", "NewsArticle", "BlogPosting", "og:article"}
VIDEO = re.compile(r"youtube\.com/(?:watch|shorts/|embed/)|youtu\.be/|tiktok\.com/@[^/]+/video/|"
                   r"instagram\.com/(?:reel|tv)/|facebook\.com/(?:watch|reel|[^/]+/videos/)|vimeo\.com/\d", re.I)
PLURAL = (r"(?:places|attractions|experiences|tours|trips|hotels|resorts|stays|retreats|gardens|parks|museums|"
          r"spas|pools|baths|springs|hot springs|lagoons|alternatives|picks)")
LISTING_TITLE = re.compile(r"\btop \d+\b|\b\d+ (?:best|top|most)\b|\b\d+ [\w\s'’&-]{0,40}?\bto (?:visit|see|do|try)\b|"
                           r"\bbest\b(?! (?:time|times|way|ways|month|months|season|seasons|price|prices|deal|deals)\b)|"
                           rf"\b(?:most|finest|greatest|top|\d+)\b[\w\s'’&-]{{0,40}}?\b{PLURAL}\b|"
                           r"\bvs\.?\s|\bversus\b|\bcompar|\balternatives\b", re.I)
MIN_ARTICLE_WORDS = 300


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
    home = is_home(url)
    if domain_type == "social":
        return ("video", "social:video") if VIDEO.search(url) else ("social_post", "social")
    if domain_type == "forum" and not home:
        return "thread", "forum"
    if home:
        return "home", "home"
    meta = set(version.get("meta_types") or []) if version else set()
    if any(PRODUCT_SEGMENT.match(s) for s in path(url).split("/")):
        return "product", "product:path"
    if meta & PRODUCT_TYPES and not meta & ARTICLE_TYPES:   # a Product nested in a blog post's JSON-LD is no shop
        return "product", "product:meta"
    if version is None:
        return "unknown", "no_version"
    if LISTING_TITLE.search(version.get("title") or ""):
        return "listing", "listing:title"
    if (version.get("heading_brands") or 0) >= 3:       # a section per place; not a review naming others in passing
        return "listing", "listing:brands"
    if meta & ARTICLE_TYPES:
        return "article", "article:meta"
    if version.get("published") and (version.get("words") or 0) >= MIN_ARTICLE_WORDS:
        return "article", "article:dated"
    return "other", "other"
