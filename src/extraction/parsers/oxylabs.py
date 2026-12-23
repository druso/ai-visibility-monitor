"""Parser for Oxylabs replies: results[0].json of an async job, one shape per engine. Field notes:
docs/providers.md, "Oxylabs"."""
import re
from urllib.parse import unquote

from common.urls import domain
from extraction.parsers import common

# Bump an engine's number after changing its parser: its answers are then re-extracted (extraction/__init__.py).
VERSION = {"chatgpt": 2, "gemini": 3, "google_ai_overview": 4, "google_ai_mode": 5}


# Google's marks around the passage it highlights, in the markdown and the json text of both engines, each with a space
# of its own on both sides ("from  [Highlight start] **8 AM** [Highlight end]  on"); sometimes between two bold marks.
HIGHLIGHT_IN_BOLD = re.compile(r"\*\* ?\[Highlight (?:start|end)\] ?\*\*")
HIGHLIGHT = re.compile(r" ?\[Highlight (?:start|end)\] ?")


def _no_highlights(o):
    """A string, or every string of a nested block, without Google's highlight marks."""
    if isinstance(o, str):
        return HIGHLIGHT.sub("", HIGHLIGHT_IN_BOLD.sub("**", o)) if "[Highlight " in o else o
    if isinstance(o, dict):
        return {k: _no_highlights(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_no_highlights(v) for v in o]
    return o


def parsed(resp):
    """The parsed JSON block of the first result."""
    try:
        return resp["results"][0]["json"] or {}
    except (KeyError, IndexError, TypeError):
        return {}


def _find_aio(serp):
    """Locate the AI Overview block inside a parsed Google SERP."""
    results = serp.get("results", serp)
    if not isinstance(results, dict):
        return None
    for key in ("ai_overviews", "ai_overview", "aio"):
        if key in results:
            return results[key]
    for k, v in results.items():
        if "ai" in k.lower() and "overview" in k.lower():
            return v
    return None


def _flatten_text(o):
    """Pull all string leaves out of a nested block, skipping urls."""
    if isinstance(o, str):
        return [] if o.startswith("http") else [o]
    if isinstance(o, dict):
        return [t for k, v in o.items() if k not in ("url", "link", "favicon", "thumbnail", "pos") for t in _flatten_text(v)]
    if isinstance(o, list):
        return [t for v in o for t in _flatten_text(v)]
    return []


def _bullet_lists(aio):
    """An Oxylabs AI Overview's bullet lists as markdown, one string per list."""
    out = []
    for b in sorted(aio.get("bullet_list") or [], key=lambda b: b.get("pos", 0)):
        lines = [f"**{b['list_title']}**"] if b.get("list_title") else []
        lines += ["- " + common.strip_buttons(p["text"]) for p in b.get("points", []) if p.get("text")]
        out.append("\n".join(lines))
    return out


def _md_blocks(nodes):
    """Oxylabs ChatGPT markdown_json as a flat list of ('text', paragraph) and ('chip', domain), in order, plus
    the inline links as (url, anchor text). A source chip is a paragraph holding only a favicon image."""
    blocks, links = [], []

    def text_of(n):
        if isinstance(n, dict):
            if n.get("type") == "link":
                links.append(((n.get("attrs") or {}).get("url") or "", "".join(text_of(c) for c in n.get("children") or [])))
            return n.get("raw") or "".join(text_of(c) for c in n.get("children") or [])
        return "".join(text_of(c) for c in n) if isinstance(n, list) else ""

    def walk(n):
        if isinstance(n, list):
            for v in n:
                walk(v)
        elif isinstance(n, dict):
            if n.get("type") in ("paragraph", "block_text", "heading"):
                kids = n.get("children") or []
                fav = [k for k in kids if isinstance(k, dict) and k.get("type") == "image"
                       and "s2/favicons" in (k.get("attrs") or {}).get("url", "")]
                if fav:
                    m = re.search(r"domain=([^&]+)", fav[0]["attrs"]["url"])
                    blocks.append(("chip", domain(unquote(m.group(1))) if m else ""))
                else:
                    blocks.append(("text", text_of(n)))
            else:
                for v in n.values():
                    walk(v)
    walk(nodes)
    return blocks, links


# A Markdown link or image: [text](url), the url allowing one level of parentheses (Wikipedia's "Mercury_(planet)").
MD_LINK = re.compile(r"(!?)\[([^\]]*)\]\((https?://(?:[^()\s]|\([^()\s]*\))+)\)")


def _md_links(md):
    """Inline links of a Markdown answer (Oxylabs Gemini): anchor text as title, minus images and Google's own
    hosts (gstatic.com image thumbnails, Google Maps and search links)."""
    out = []
    for image, text, url in MD_LINK.findall(md):
        d = domain(url)
        if image or d == "google.com" or d.endswith((".google.com", "gstatic.com")):
            continue
        out.append(common.source(url, common.plain(text)))
    return out


# Gemini's markdown carries pictures and videos (database.md, "Gemini answer text"): an image whose alt text is the
# page's title, then a caption line "<caption>. Source: <site> / <page title>"; a video card: the platform's logo, the
# duration (not always), the video's title, "YouTube · <channel>". Neither is the answer naming a brand, so both are
# dropped, then every other image (its alt text).
GEMINI_IMAGE = r"!\[(?:[^\[\]\n]|\[[^\]\n]*\])*\]\([^)\n]*\)"   # alt text may hold "[REVIEW]"
GEMINI_BLANKS = r"[ \t]*\n(?:[ \t]*\n)*"
GEMINI_CAPTION = re.compile(rf"^[ \t]*{GEMINI_IMAGE}{GEMINI_BLANKS}[^\n]*\. Source: [^\n]*$", re.M)
GEMINI_VIDEO = re.compile(rf"^[ \t]*!\[\]\([^)\n]*\){GEMINI_BLANKS}(?:[ \t]*\d{{1,2}}:\d{{2}}(?::\d{{2}})?{GEMINI_BLANKS})?"
                          rf"[^\n]+\n(?:[ \t]*\n)*[ \t]*\S[^\n·]* · [^\n]*$", re.M)


def gemini_md_clean(md):
    """Gemini's answer markdown without image captions, video cards and images. An answer without images is returned
    as it is, so its text (and the LLM analyses keyed on it) stays the same."""
    if not re.search(GEMINI_IMAGE, md):
        return md
    md = GEMINI_VIDEO.sub("", GEMINI_CAPTION.sub("", md))
    md = re.sub(GEMINI_IMAGE, "", md)
    return re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", md).strip()


AD_URL = re.compile(r"[?&;](oppref|olref)=|utm_medium=(cpc|paid)")   # ChatGPT ad links not listed in ads[]

# Inline images embedded as data URIs (ChatGPT's product and transfer cards): up to ~23k characters each of base64,
# in over half of Oxylabs' ChatGPT answers. Dropped from answer_md.
DATA_IMAGE = re.compile(r"!\[[^\]]*\]\(data:[^)]*\)")


def _chatgpt_oxylabs(j):
    """Cited sources, inline links and answer quotes of an Oxylabs ChatGPT answer. Inline links are the answer's link
    nodes (anchor text as title), minus ads and OpenAI's own help links. links[] mixes inline links with a copy of the source list, so its
    entries that aren't inline are sources: added as cited when missing from citations[]."""
    cits = common.cits(j.get("citations"), name_field="text")   # citations[].text is the site's name, not a quote
    blocks, inline = _md_blocks(j.get("markdown_json") or [])
    ads = {a.get("url") for a in j.get("ads") or [] if isinstance(a, dict)}
    links = [common.source(u, t) for u, t in inline if u and u not in ads and not AD_URL.search(u)
             and domain(u) != "help.openai.com"]
    inline_urls, cited = {u for u, _ in inline}, {c["url"] for c in cits}
    for l in j.get("links") or []:
        u = l.get("url") or ""
        if u and l.get("text") and u not in inline_urls and u not in cited:
            cits.append(common.source(u, l.get("text")))
    if not j.get("markdown_json"):   # older replies: links[] entries that aren't sources
        links = [common.source(l["url"], l.get("text")) for l in j.get("links") or [] if l.get("url") and l["url"] not in cited]
    common.chip_quotes(blocks, cits)
    return cits, links


# Google's answer in the markdown output, for both Google engines (an expanded AI Overview renders like AI Mode):
# a heading "AI Mode reply for <query>" or "AI Mode replied:", then the answer, then (AI Mode) the copy button or
# (AI Overview) Google's follow-up quiz ("#### Which regions…?", options, "1 of 2") and the sources panel: a list
# item starting with an image ("* ![](…)"), a favicon or thumbnail alone on its line, or a video source
# ("YouTube·Channel"). In the answer, favicons are glued to a source chip ("![](…)Site +1"); place cards' images
# may be bare data URIs, so those don't end it.
GOOGLE_MD_START = re.compile(r"^#+ AI Mode repl(?:y for .*|ied:?)$", re.M)
GOOGLE_MD_END = re.compile(
    r"Copied to clipboard|^#$|^# \S"                                   # copy button, an h1 ("# Shared": sources)
    r"|^#{2,4} [^\n]*\?\n(?:[^\n]*\n){0,40}?\d+ of \d+$"              # follow-up quiz
    r"|^\* !\[\]\(|^!\[\]\(https://encrypted-tbn\d\.gstatic\.com/[^)]*\)\s*$"  # sources panel: an item
    r"|^\w[\w .'&-]*\w·\S"                                              # "YouTube·Channel", "Instagram·Author"
    r"|^Show all|^AI responses may include mistakes", re.M)
GOOGLE_MD_UNLOADED = re.compile(r"\s*(?:Loading\.\.\.|Show more)\s*\n")   # an AI Overview Google hadn't loaded
GOOGLE_MD_DROP = re.compile(
    r"^\s*(?:!\[[^\]]*\]\([^)]*\).*"            # images, and the source chips glued to them ("![](…)Site +1")
    r"|---+"                                     # separators between place cards
    r"|Call|\[(?:Directions|Website)\]\([^)]*\)"  # place-card buttons
    r"|(?:Open|Closed)[A-ZÀ-Þ][^\n]*"            # place-card opening state glued to its town ("OpenSpringfield, Illinois")
    r"|\[Learn more\]\([^)]*\)"                 # AI Overview's footer link
    r"|\d(?:\.\d)?|\(\d[\d.,]*K?\))\s*$")         # place-card rating and review count


# Google's product cards: a link to its product viewer whose text is the card, ending "Go to product viewer dialog for
# this item." In an AI Overview it is inline, the name glued to that phrase ("…MaskGo to product viewer…"); in AI Mode
# a block: image, name, price, merchant, phrase, one per line. Only the product name stays: price and merchant are
# shopping data, not the answer naming a brand (database.md, "Google answer text").
PRODUCT_VIEWER = r"Go to product viewer dialog for this item\.?"
GOOGLE_PRODUCT_CARD = re.compile(r"\[((?:!\[[^\]]*\]\([^)]*\)|[^\[\]])*?)" + PRODUCT_VIEWER + r"\]\([^)]*\)")
# Source chips in the answer: a word joiner (U+2060), the source's name, maybe a non-breaking space and "+N" (more
# sources), at the end of a line ("…renewal.\u2060Example Site +1"). The sources themselves come from the json.
GOOGLE_CHIP = re.compile(r"(?:\u2060[^\n\u2060]{1,80})+$", re.M)


def _product_name(card):
    """The product name in a product card's link text (images dropped, the first line left)."""
    lines = [l.strip() for l in re.sub(r"!\[[^\]]*\]\([^)]*\)", "", card).splitlines()]
    return next((l for l in lines if l), "")


def google_answer_clean(md):
    """Google's answer markdown without product-card extras and source chips."""
    md = GOOGLE_PRODUCT_CARD.sub(lambda m: _product_name(m.group(1)), md)
    md = re.sub(PRODUCT_VIEWER, "", md)
    return GOOGLE_CHIP.sub("", md)


GOOGLE_MD_PAA = re.compile(r"People also ask\n\s*\n[^\n]+\n\s*\n\*\*AI Overview\*\*\s*$")   # a question's own answer


def _google_md_sections(md):
    """The page's own "AI Mode reply…" sections (not those answering a "People also ask" question), in page order,
    each cut at its end marker; None for one Google hadn't loaded."""
    out = []
    for start in GOOGLE_MD_START.finditer(md):
        if GOOGLE_MD_PAA.search(md[max(0, start.start() - 400):start.start()]):
            continue
        body = md[start.end():]
        end = GOOGLE_MD_END.search(body)
        out.append(None if GOOGLE_MD_UNLOADED.match(body) else body[:end.start() if end else len(body)])
    return out


def google_md_unloaded(resp):
    """True when the markdown shows Google's AI answer but not loaded ("Loading...", or "Can't generate an AI overview
    right now. Try again later."): the json then shows no AI Overview, though Google had one."""
    sections = _google_md_sections(_markdown(resp))
    return bool(sections) and not any(sections)


GOOGLE_MD_STILL_LOADING = re.compile(r"^\s*Loading\.\.\.\s*$", re.M)
STILL_LOADING_WINDOW = 300   # characters after the answer's end marker; the sources panel comes later


def google_md_truncated(resp):
    """True when Google showed only part of its AI Overview: the answer stops on a title with nothing under it ("Top
    Day Spas in Springfield", then "AI responses may include mistakes"; or a
    one-sentence overview ending in ":"), or its first sentence loaded and the rest was still "Loading..." just after
    the answer's end marker (one sentence, "# Shared", "0 files", "Loading...")."""
    md = _google_md(resp)
    last = md.splitlines()[-1].strip() if md else ""
    if bool(last) and (last.endswith(":") or (len(last) < 80 and not re.search(r"[.!?)*]$", last)
                                              and not last.startswith(("*", "-", "|")))):
        return True
    return bool(md) and _google_md_still_loading(_markdown(resp))


def _google_md_still_loading(md):
    """True when the first loaded "AI Mode reply…" section is followed, right after its end marker, by "Loading..."."""
    for start in GOOGLE_MD_START.finditer(md):
        if GOOGLE_MD_PAA.search(md[max(0, start.start() - 400):start.start()]):
            continue
        body = md[start.end():]
        if GOOGLE_MD_UNLOADED.match(body):
            continue
        end = GOOGLE_MD_END.search(body)
        return bool(end) and bool(GOOGLE_MD_STILL_LOADING.search(body[end.start():end.start() + STILL_LOADING_WINDOW]))
    return False


def _markdown(resp):
    try:
        return _no_highlights(resp["results"][0].get("markdown") or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""


# Google's inline links: redirects, relative in the markdown ("[Orchard Hall](/goto?url=<token>)"). Only their text stays:
# the link leads nowhere outside Google's page, and the json lists the sources. Some are
# written as images ("![Site · 1 year ago](/goto?…)", the credit of a quoted post).
GOOGLE_INLINE_REDIRECT = re.compile(r"!?\[!?((?:[^\[\]]|\[[^\[\]]*\])*)\]\((?:https?://www\.google\.com)?/goto\?[^)\s]*\)")


def _google_md(resp):
    """Google's answer (AI Mode, or an expanded AI Overview) in Oxylabs' markdown output: the first loaded section
    after an "AI Mode reply…" heading, up to the copy button, follow-up quiz or sources panel, skipping the answers
    to "People also ask" questions further down the page (the json reads the same section). Unlike the json it keeps the place cards' names (Google's local cards: a
    title, then the description) and the lists and bold names. Images, chips, ratings, card buttons and product cards'
    price and merchant are dropped.
    None when the reply has no markdown (answers stored without the markdown output) or no loaded section."""
    for section in filter(None, _google_md_sections(_markdown(resp))):
        lines = [l for l in google_answer_clean(section).splitlines() if not GOOGLE_MD_DROP.match(l)]
        text = GOOGLE_INLINE_REDIRECT.sub(r"\1", re.sub(r"</?u>", "", "\n".join(lines)))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            return text
    return None


def parse(engine, resp):
    """One Oxylabs reply (an async job's JSON) in the shape every parser returns (parsers/common.py)."""
    j = parsed(resp)
    if engine in ("chatgpt", "gemini"):
        md = j.get("markdown_text") or j.get("response_text") or ""
        if engine == "chatgpt":
            md = DATA_IMAGE.sub("", md)
            cits, links, panel = *_chatgpt_oxylabs(j), []
        else:
            md = gemini_md_clean(md)
            # citations[].text is the answer sentence the source backs; sources_results is the Sources panel;
            # inline links are only in the Markdown.
            cits, links = common.cits(j.get("citations"), quote_field="text"), _md_links(j.get("markdown_text") or "")
            panel = common.cits((j.get("additional_results") or {}).get("sources_results"))
        return {"answer_md": md, "answer_text": j.get("response_text") or "", "model": j.get("model"),
                "has_answer": bool(md.strip()), "cited": common.usable(cits), "inline": common.usable(links),
                "listed": common.usable(panel), "organic": []}
    j = _no_highlights(j)
    if engine == "google_ai_mode":
        # Plain text; local-pack cards leave "Call Directions Website" in it. citations[].urls are the cited sources,
        # real URLs or google.com/goto redirects (common.is_redirect()); links[] names them (title, site). A citation's
        # text becomes the answer quote of its urls when the answer contains it.
        # The answer itself comes from the markdown output when the reply has it (_google_md: place-card names).
        text = re.sub(r"\s*(?:Call )?Directions Website\s*", " ", j.get("response_text") or "").strip()
        named = {l.get("url"): l for l in j.get("links") or []}
        cits = [common.source(u, named.get(u, {}).get("text"), named.get(u, {}).get("publisher"),
                              answer_quote=c["text"] if c.get("text") and c["text"].strip() in text else "")
                for c in j.get("citations") or [] for u in c.get("urls") or []]
        md = _google_md(resp)
        if md:
            text = common.plain(md)
        return {"answer_md": md or text, "answer_text": text, "model": None, "has_answer": bool(text.strip()),
                "cited": common.usable(cits), "inline": [], "listed": [], "organic": []}
    if engine == "google_ai_overview":
        aio = _find_aio(j)
        if isinstance(aio, list):
            aio = aio[0] if aio else None
        if isinstance(aio, dict) and "answer_text" in aio:
            # Known shape: answer_text[].fragments[].text, cited sources in source_panel.items
            paras = [" ".join(f.get("text", "") for f in a.get("fragments", [])) for a in aio["answer_text"]]
            # Most AI Overviews also have bullet lists (bullet_list[].points[].text), often where the brands are.
            # Their pos counts separately from answer_text's, so the true order is unknown: put them after the
            # intro paragraph, as Google usually lays them out.
            paras[1:1] = _bullet_lists(aio)
            paras = [common.strip_buttons(p) for p in paras]
            text = "\n\n".join(p for p in paras if p)
            # Sources: the source panel when there is one (rare), then every fragment's and bullet point's
            # references, each with that text as its answer quote.
            panel_items = [common.source(i["url"], i.get("title") or i.get("source"), i.get("source"))
                           for i in (aio.get("source_panel") or {}).get("items") or [] if i.get("url")]
            links = panel_items + common.collect_links({k: v for k, v in aio.items() if k != "source_panel"})
        else:
            text = "\n".join(_flatten_text(aio)) if aio else ""
            links = common.collect_links(aio)
        # The answer itself comes from the markdown output when the reply has it (database.md, "Google answer text"): the json drops the names
        # of the places Google shows as cards or links. Sources stay those of the json.
        md = _google_md(resp)
        if md:
            text = md
        serp = j.get("results") if isinstance(j.get("results"), dict) else {}
        organic = [{"title": o.get("title") or "", "url": o.get("url")} for o in serp.get("organic", [])]
        return {"answer_md": text, "answer_text": common.plain(md) if md else text, "model": None,
                "has_answer": bool(text.strip()), "cited": common.usable(links), "inline": [], "listed": [],
                "organic": common.dedupe(organic)}
    raise ValueError(f"unknown engine {engine}")
