"""Parser for Bright Data Scraper API records (one record per answer). Field notes:
docs/providers.md, "Bright Data"."""
import re
from urllib.parse import unquote

from common.urls import domain
from extraction.parsers import common

# Bump an engine's number after changing its parser: its answers are then re-extracted (extraction/__init__.py).
VERSION = {"chatgpt": 1, "gemini": 1, "google_ai_overview": 1, "google_ai_mode": 1}


CHIP_MD = re.compile(r"!\[\]\(https://www\.google\.com/s2/favicons\?domain=([^&)]+)[^)]*\)")


def _bd_blocks(md):
    """Bright Data ChatGPT answer_text_markdown as the same ('text' | 'chip', value) list as _md_blocks()."""
    blocks = []
    for para in re.split(r"\n\s*\n", md):
        m = CHIP_MD.search(para)
        blocks.append(("chip", domain(unquote(m.group(1)))) if m else ("text", common.plain(para)))
    return blocks


def clean_md(md):
    """Drop images and ChatGPT's source chips (favicon, source name, "+1") from Bright Data markdown, so brand
    names in image captions or chips don't count as mentions; also the AI Overview header lines."""
    md = re.sub(r"!\[\]\(https://www\.google\.com/s2/favicons[^)]*\)\s*\n(?:\s*\n)*[^\n]*\n(?:\s*\n)*(?:\s*\+\d+\s*\n)?", "", md + "\n")
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)
    md = re.sub(r"^\s*(\*\*AI Overview\*\*|#+ AI Mode replied:)\s*$", "", md, flags=re.M)
    return re.sub(r"\n\s*\n(\s*\n)+", "\n\n", md).strip()


def parse(engine, rec):
    """One Bright Data Scraper API record in the shape every parser returns (parsers/common.py)."""
    if engine == "google_ai_overview":
        text = clean_md(rec.get("aio_markdown") or rec.get("aio_text") or "")
        # organic[].url is the Google search page; the result itself is in link.
        organic = [{"title": o.get("title") or "", "url": o.get("link") or o.get("url")} for o in rec.get("organic") or []]
        return {"answer_md": text, "answer_text": rec.get("aio_text") or text, "model": None,
                "has_answer": bool(text.strip()), "cited": common.usable(common.collect_links(rec.get("aio_citations"))),
                "inline": [], "listed": [], "organic": common.dedupe(organic)}
    if engine in ("chatgpt", "gemini", "google_ai_mode"):
        raw_md = rec.get("answer_text_markdown") or rec.get("answer_text") or ""
        md = clean_md(raw_md)
        cits = common.cits(rec.get("citations"))
        links = [common.source(l["url"], l.get("text")) for l in rec.get("links_attached") or [] if l.get("url")]
        if engine == "chatgpt":
            common.chip_quotes(_bd_blocks(raw_md), cits)
        return {"answer_md": md, "answer_text": rec.get("answer_text") or "", "model": rec.get("model"),
                "has_answer": bool(md.strip()), "cited": common.usable(cits), "inline": common.usable(links), "listed": [],
                "organic": []}
    raise ValueError(f"unknown engine {engine}")
