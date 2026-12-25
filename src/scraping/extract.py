"""Extract a fetched HTML page: main text as Markdown (trafilatura, tables kept), metadata, outbound links, a
content hash and brand mentions. No database."""
import hashlib
import json
from urllib.parse import urljoin

import trafilatura
from htmldate import find_date
from trafilatura.utils import load_html

import config
from common.brands import brand_mentions

# The extraction rules' version, recorded on each page version (page_versions.extractor_version). Bump it when a
# change here or in a site method's reading (sites.py) would read stored pages differently: tasks/fetch_page.reextract()
# then reads them again.
VERSION = "2"


def extract(body, final_url, brands=()):
    """Main text (Markdown), metadata, outbound links, content hash and brand mentions of an HTML page."""
    tree = load_html(body)
    text = main_text(body, final_url) if tree is not None else ""
    if tree is not None and len(text.split()) < config.SCRAPER["min_words"]:
        # Main-content detection found next to nothing (app-like layouts): fall back to all the visible text.
        alt = trafilatura.html2txt(body) or ""
        if len(alt.split()) > len(text.split()):
            text = alt
    out = {"text_md": text, "word_count": len(text.split()), "title": None, "description": None, "site_name": None,
           "lang": None, "published": None, "modified": None, "canonical": None, "links": [], "meta_types": []}
    if tree is None:
        return {**out, "content_hash": content_hash(text), "mentions": []}
    meta = trafilatura.extract_metadata(tree, default_url=final_url)
    if meta:
        out.update(title=meta.title, description=meta.description, site_name=meta.sitename, lang=meta.language)
    out["lang"] = tree.get("lang") or out["lang"]
    canonical = tree.xpath("//link[@rel='canonical']/@href")
    out["canonical"] = safe_join(final_url, canonical[0].strip()) if canonical else None
    for field, original in (("published", True), ("modified", False)):
        try:
            out[field] = find_date(tree, url=final_url, original_date=original, extensive_search=False)
        except Exception:
            pass
    seen = {}
    for a in tree.xpath("//a[@href]"):
        href = a.get("href", "").strip()
        if not href or href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        u = safe_join(final_url, href)   # against the page's own URL, after redirects
        if u and u.startswith("http") and u not in seen and len(seen) < 1000:
            seen[u] = " ".join(a.text_content().split())[:200]
    out["links"] = [{"url": u, "text": t} for u, t in seen.items()]
    out["meta_types"] = meta_types(tree)
    out["content_hash"] = content_hash(text)
    out["mentions"] = brand_mentions(text, brands) if brands else []
    return out


def main_text(body, final_url):
    """The main text as Markdown: trafilatura in recall mode and in its default mode, the longer of the two. Recall
    mode alone can settle on one small block (a review quote on a shop's product page) and miss the main copy that
    default mode finds; default mode is sometimes the shorter one (it leaves out more). Each run parses the HTML
    afresh: trafilatura.extract() changes the tree it is given."""
    texts = [trafilatura.extract(load_html(body), url=final_url, output_format="markdown", include_tables=True,
                                 include_links=False, include_comments=False, **mode) or ""
             for mode in ({"favor_recall": True}, {})]
    return max(texts, key=lambda t: len(t.split()))


def meta_types(tree):
    """What the page says it is: its og:type (as "og:<value>") and its JSON-LD @type values, including those inside
    @graph and nested objects, in order, without repeats (at most 20)."""
    found = [f"og:{v.strip()}" for v in tree.xpath("//meta[@property='og:type']/@content")[:1] if v.strip()]

    def walk(node, depth=0):
        if depth > 6 or len(found) >= 20:
            return
        if isinstance(node, list):
            for x in node:
                walk(x, depth + 1)
        elif isinstance(node, dict):
            types = node.get("@type")
            for t in types if isinstance(types, list) else [types]:
                if isinstance(t, str) and t.strip() and t.strip() not in found:
                    found.append(t.strip())
            for k, v in node.items():
                if k != "@type" and isinstance(v, (list, dict)):
                    walk(v, depth + 1)

    for script in tree.xpath("//script[@type='application/ld+json']/text()"):
        try:
            walk(json.loads(script))
        except (ValueError, RecursionError):
            continue
    return found[:20]


def safe_join(base, href):
    """urljoin, or None for a malformed link (e.g. an unbalanced [ in the host)."""
    try:
        return urljoin(base, href)
    except ValueError:
        return None


def content_hash(text):
    return hashlib.sha256(" ".join(text.split()).encode()).hexdigest()
