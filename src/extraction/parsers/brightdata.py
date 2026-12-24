"""Parser for Bright Data Scraper API records (one record per answer). Field notes:
docs/providers.md, "Bright Data"."""
import re
from urllib.parse import unquote

from common.urls import domain
from extraction.model import CITED, LISTED, Answer
from extraction.parsers import chatgpt, common

# Bump an engine's number after changing its parser: its answers are then re-extracted (extraction/__init__.py).
VERSION = {"chatgpt": 2, "gemini": 2, "google_ai_overview": 1, "google_ai_mode": 1}

# From Bright Data's documentation: no reply has been read with these.
COVERS = {"chatgpt": {"cited": None, "listed": None}, "gemini": {"cited": None, "listed": None},
          "google_ai_overview": {"cited": None, "organic": None}, "google_ai_mode": {"cited": None}}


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


def _organic(rec):
    return common.organic(rec.get("organic"), url_field="link")   # organic[].url is the Google search page


def _chatgpt(rec):
    """citations[] are the pages the answer references, links_attached[] the links in its text, search_sources[] and
    search_sources_more[] what the search found."""
    raw_md = rec.get("answer_text_markdown") or rec.get("answer_text") or ""
    marked = common.cits(rec.get("citations"), common.MARKED)
    chatgpt.chip_quotes(_bd_blocks(raw_md), marked)
    links = [x for x in _links(rec) if chatgpt.own_link(x.url)]
    found = [rec.get(k) for k in ("search_sources", "search_sources_more")]
    listed = [x for items in found for x in common.cits(items, common.IN_LIST)]
    return Answer(clean_md(raw_md), rec.get("answer_text") or "", rec.get("model"),
                  common.usable(marked + links + listed), not_told=[LISTED] if found == [None, None] else [])


def _gemini(rec):
    """citations[].cited says whether the answer cites the page or only lists it. Without it on every citation, the
    roles are unknown."""
    citations = [c for c in rec.get("citations") or [] if isinstance(c, dict)]
    told = all(isinstance(c.get("cited"), bool) for c in citations)
    links = _links(rec)
    if told:
        used = common.cits([c for c in citations if c["cited"]], common.MARKED) + links \
            + common.cits([c for c in citations if not c["cited"]], common.IN_LIST)
    else:
        used = common.cits(citations, common.UNKNOWN) + [common.source(x.url, common.UNKNOWN, x.title) for x in links]
    return _text_answer(rec, used, [] if told else [CITED, LISTED])


def _links(rec):
    return [common.source(l["url"], common.LINKED, l.get("text"))
            for l in rec.get("links_attached") or [] if l.get("url")]


def _text_answer(rec, used, not_told=()):
    text = rec.get("answer_text") or ""
    return Answer(clean_md(rec.get("answer_text_markdown") or text), text, rec.get("model"), common.usable(used),
                  not_told=list(not_told))


def parse(engine, rec):
    """One Bright Data Scraper API record as an extraction.model.Answer."""
    if engine == "google_ai_overview":
        text = clean_md(rec.get("aio_markdown") or rec.get("aio_text") or "")
        return Answer(text, rec.get("aio_text") or text, organic=_organic(rec),
                      sources=common.usable(common.collect_links(rec.get("aio_citations"), common.MARKED)))
    if engine == "chatgpt":
        return _chatgpt(rec)
    if engine == "gemini":
        return _gemini(rec)
    if engine == "google_ai_mode":
        return _text_answer(rec, common.cits(rec.get("citations"), common.MARKED) + _links(rec))
    raise ValueError(f"unknown engine {engine}")
