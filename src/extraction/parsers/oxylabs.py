"""Parser for Oxylabs replies: results[0].json of an async job, one shape per engine. Field notes:
docs/providers.md, "Oxylabs"."""
import re
from urllib.parse import unquote

from common.urls import domain, url_key
from extraction.model import ANSWER, CITED, LISTED, RESULTS_PAGE, Ad, Answer, Place, Product
from extraction.parsers import chatgpt, common, google

# Bump an engine's number after changing its parser: its answers are then re-extracted (extraction/__init__.py).
VERSION = {"chatgpt": 4, "gemini": 4, "google_ai_overview": 5, "google_ai_mode": 7}

FIRST = "2026-11-11"   # the first reply read
# Oxylabs leaves an empty field out, so a reply without one doesn't tell "none" from "not provided": these dates do.
COVERS = {"chatgpt": {"cited": FIRST, "listed": FIRST, "ads": FIRST, "places": "2026-12-09", "products": "2026-12-22",
                      "search_queries": "2026-12-22"},
          "gemini": {"cited": FIRST, "listed": FIRST},
          "google_ai_overview": {"cited": FIRST, "organic": FIRST, "ads": FIRST, "products": "2026-12-22"},
          "google_ai_mode": {"cited": FIRST, "ads": "2026-11-18", "places": "2026-12-02", "products": "2026-12-22"}}

UNLOADED = "AI Overview not loaded"
TRUNCATED = "AI Overview truncated"


def incomplete(engine, resp):
    """Why a finished reply should be collected again instead of stored, or None (database.md, "Google answer text"): an
    AI Overview Google had started but not loaded when Oxylabs captured the page (its json then shows no overview), or
    one Google showed only part of (it stops on a title)."""
    if engine != "google_ai_overview":
        return None
    page = _markdown(resp)
    return UNLOADED if google.unloaded(page) else TRUNCATED if google.truncated(page) else None


def _markdown(resp):
    """The page as Markdown, "" when the reply has none."""
    try:
        return google.no_highlights(resp["results"][0].get("markdown") or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        return ""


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
        lines += ["- " + google.strip_buttons(p["text"]) for p in b.get("points", []) if p.get("text")]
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
        out.append(common.source(url, common.LINKED, common.plain(text)))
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


# Inline images embedded as data URIs (ChatGPT's product and transfer cards): up to ~23k characters each of base64,
# in over half of Oxylabs' ChatGPT answers. Dropped from answer_md.
DATA_IMAGE = re.compile(r"!\[[^\]]*\]\(data:[^)]*\)")


def _chatgpt(j):
    """A ChatGPT answer. Its cited pages can be read twice: the source marks of ChatGPT's own stream (raw_response), and
    citations[] with the origin "text". Used when they agree, or when only one can be read. When they disagree, or the
    text shows source chips and neither names a page, the roles of the whole answer are unknown: better no figure than a
    list of everything the search found counted as cited.
    citations[].source is where Oxylabs found the page: text (a source mark), search (found, not cited), images,
    shopping, offers. The last three alone make no source. Replies without it list all of them alike."""
    md = DATA_IMAGE.sub("", j.get("markdown_text") or j.get("response_text") or "")
    stream = chatgpt.read_stream(j.get("raw_response"))
    blocks, text_links = _md_blocks(j.get("markdown_json") or [])
    items = [c for c in j.get("citations") or [] if isinstance(c, dict) and common.readable(c.get("url") or "")]
    labelled = any(c.get("source") for c in items)
    pages = {}   # url_key: the citations[] entries of the page
    for c in items:
        pages.setdefault(url_key(c["url"]), []).append(c)

    def keys(entries):
        return list(dict.fromkeys(url_key(x["url"]) for x in entries if common.readable(x["url"])))

    def of_origin(origin):
        return keys(c for c in items if c.get("source") == origin)

    marks = None if stream.marks is None else keys(p for m in stream.marks for p in m.pages)
    label = of_origin("text") if labelled else None
    shown = any(kind == "chip" for kind, _ in blocks)
    if marks is None and label is None:
        cited = None if items or shown else []
    elif marks is not None and label is not None and set(marks) != set(label):
        cited = None
    else:
        cited = marks or label or (None if shown else [])
    found = None if stream.found is None and not labelled else \
        list(dict.fromkeys([*of_origin("search"), *keys(stream.found or [])]))

    names = {}   # what the stream calls a page that citations[] lacks
    for p in [p for m in stream.marks or [] for p in m.pages] + (stream.found or []):
        if common.readable(p["url"]):
            names.setdefault(url_key(p["url"]), p)

    def sources(page_keys, how):
        out = []
        for k in page_keys:
            out += common.cits(pages[k], how, name_field="text") if k in pages else \
                [common.source(names[k]["url"], how, names[k].get("title"), names[k].get("source_name"))]
        return out

    ads = {common.text(a.get("url")) for a in common.cards(j.get("ads"))}
    links = [common.source(u, common.LINKED, t) for u, t in text_links if u not in ads and chatgpt.own_link(u)]
    if cited is None:
        everything = [k for k, entries in pages.items()
                      if not labelled or any(c.get("source") in ("text", "search") for c in entries)]
        used = sources(dict.fromkeys([*(marks or []), *everything]), common.UNKNOWN)
        used += [common.source(x.url, common.UNKNOWN, x.title) for x in links]
        not_told = [CITED, LISTED]
    else:
        marked = sources(cited, common.MARKED)
        if stream.marks is None:
            chatgpt.chip_quotes(blocks, marked)
        else:
            chatgpt.mark_quotes(stream.marks, marked, md)
        used = marked + links + sources(found or [], common.IN_LIST)
        not_told = [LISTED] if found is None else []
    return Answer(md, j.get("response_text") or "", j.get("llm_model"), common.usable(used), not_told=not_told,
                  products=_chatgpt_products(j), ads=_chatgpt_ads(j), places=_places(j),
                  search_queries=common.texts(j.get("search_queries")))


def _chatgpt_products(j):
    """A card repeats its first offer (with the shop's name where the offer has the seller's), so its own merchant and
    price count only when it has no offers."""
    def offer(x):
        return common.offer(x.get("merchant"), x.get("url"), (x.get("price"), x.get("price_str")), (None, None),
                            x.get("currency"))
    return [Product(name, ANSWER, common.text(p.get("description")), common.amount(p.get("rating")),
                    common.count(p.get("reviews_count")), common.text(p.get("badge")),
                    [o for x in common.cards(p.get("offers")) for o in offer(x)] or offer(p))
            for p in common.cards(j.get("shopping_products")) if (name := common.text(p.get("title")))]


def _chatgpt_ads(j):
    out = []
    for a in common.cards(j.get("ads")):
        n, currency = common.price(a.get("price"), a.get("price_str"), a.get("currency"))
        before, _ = common.price(a.get("price_strikethrough"), a.get("price_strikethrough_str"), None)
        info = a.get("advertiser_info")
        out.append(Ad(ANSWER, common.text(a.get("ad_type")),
                      common.text(info.get("name")) if isinstance(info, dict) else None, common.text(a.get("title")),
                      common.text(a.get("description")), n, before, currency, common.text(a.get("url"))))
    return [a for a in out if a.advertiser or a.title]


def _places(j):
    """The places of a ChatGPT or an AI Mode answer; AI Mode gives no listing URL."""
    return [Place(name, ANSWER, common.text(p.get("category")), common.amount(p.get("rating")),
                  common.count(p.get("rating_count")), common.text(p.get("price")), common.text(p.get("address")),
                  common.text(p.get("website")), common.text(p.get("url")))
            for p in common.cards(j.get("places")) if (name := common.text(p.get("title")))]


def _gemini(j):
    """A Gemini answer: citations[].text is the answer sentence the source backs; links are only in the Markdown;
    sources_results is the Sources panel."""
    raw = j.get("markdown_text") or j.get("response_text") or ""
    used = common.cits(j.get("citations"), common.MARKED, quote_field="text") \
        + _md_links(j.get("markdown_text") or "") \
        + common.cits((j.get("additional_results") or {}).get("sources_results"), common.IN_LIST)
    return Answer(gemini_md_clean(raw), j.get("response_text") or "", j.get("model"), common.usable(used))


def _ai_mode(j, page):
    """An AI Mode answer: from the page's markdown (it keeps the place cards' names), else the plain text of the json,
    where local-pack cards leave "Call Directions Website". citations[].urls are the cited pages, real URLs or redirects
    (google.is_redirect()); links[] names them (title, site). A citation's text becomes the answer quote of its urls
    when the answer contains it."""
    text = re.sub(r"\s*(?:Call )?Directions Website\s*", " ", j.get("response_text") or "").strip()
    named = {l.get("url"): l for l in j.get("links") or []}
    used = [common.source(u, common.MARKED, named.get(u, {}).get("text"), named.get(u, {}).get("publisher"),
                          answer_quote=c["text"] if c.get("text") and c["text"].strip() in text else "")
            for c in j.get("citations") or [] for u in c.get("urls") or []]
    md = google.answer_md(page)
    products = [Product(name, ANSWER, common.text(p.get("description")), common.amount(p.get("rating")),
                        common.count(p.get("reviews_count")),
                        offers=common.offer(p.get("merchant"), p.get("url"), (p.get("price"), p.get("price_str")),
                                            (p.get("price_old"), p.get("price_old_str")), p.get("currency")))
                for p in common.cards(j.get("products")) if (name := common.text(p.get("title")))]
    return Answer(md or text, common.plain(md) if md else text, sources=common.usable(used), products=products,
                  ads=_sponsored(j), places=_places(j))


def _sponsored(j):
    """The text ads under "Sponsored" in an AI Mode answer. Their links are Google's ad redirects, and they show no
    site."""
    out = []
    for a in common.cards(j.get("sponsored_results")):
        source = a.get("source") if isinstance(a.get("source"), dict) else {}
        url, site = common.ad_link(source.get("url"))
        out.append(Ad(ANSWER, "text", common.text(source.get("title")), common.text(a.get("title")),
                      common.text(a.get("description")), url=url, site=site))
    return [a for a in out if a.advertiser or a.title]


def _ai_overview(j, page):
    """An AI Overview, and the search's organic results, products and ads, which Google shows around it. The answer
    comes from the page's markdown when the reply has it: the json drops the names of the places Google shows as cards
    or links. The sources are always the json's: the source panel when there is one (rare), then every fragment's and
    bullet point's references, each with that text as its answer quote; in an unknown shape, every link."""
    aio = _find_aio(j)
    if isinstance(aio, list):
        aio = aio[0] if aio else None
    if isinstance(aio, dict) and "answer_text" in aio:
        paras = [" ".join(f.get("text", "") for f in a.get("fragments", [])) for a in aio["answer_text"]]
        # Most AI Overviews also have bullet lists (bullet_list[].points[].text), often where the brands are.
        # Their pos counts separately from answer_text's, so the true order is unknown: put them after the
        # intro paragraph, as Google usually lays them out.
        paras[1:1] = _bullet_lists(aio)
        paras = [google.strip_buttons(p) for p in paras]
        text = "\n\n".join(p for p in paras if p)
        used = [common.source(i["url"], common.MARKED, i.get("title") or i.get("source"), i.get("source"))
                for i in (aio.get("source_panel") or {}).get("items") or [] if i.get("url")] \
            + common.collect_links({k: v for k, v in aio.items() if k != "source_panel"}, common.MARKED)
    else:
        text = "\n".join(_flatten_text(aio)) if aio else ""
        used = common.collect_links(aio, common.MARKED)
    md = google.answer_md(page)
    serp = j.get("results") if isinstance(j.get("results"), dict) else {}
    return Answer(md or text, common.plain(md) if md else text, sources=common.usable(used),
                  organic=common.organic(serp.get("organic")), products=_popular_products(serp), ads=_paid(serp))


def _popular_products(serp):
    """The page's product carousels, in order. A card's link is Google's product viewer; a few give their seller's
    instead, as a redirect."""
    out = []
    for p in [p for block in common.cards(serp.get("popular_products")) for p in common.cards(block)]:
        offers = [o for s in common.cards(p.get("sellers")) for o in common.offer(
            s.get("seller_name"), s.get("url") or p.get("url"), (None, s.get("price_str")),
            (None, s.get("price_old_str")), p.get("currency"))]
        out.append(Product(common.text(p.get("title")), RESULTS_PAGE, common.text(p.get("description")),
                           common.amount(p.get("rating")), common.count(p.get("rating_count")), offers=offers))
    return [p for p in out if p.name]


def _paid(serp):
    """The page's text ads. They name no advertiser, only the site they show."""
    out = []
    for a in common.cards(serp.get("paid")):
        url, site = common.ad_link(a.get("url"), a.get("url_shown"))
        out.append(Ad(RESULTS_PAGE, "text", title=common.text(a.get("title")), description=common.text(a.get("desc")),
                      url=url, site=site))
    return [a for a in out if a.title]


def parse(engine, resp):
    """One Oxylabs reply (an async job's JSON) as an extraction.model.Answer."""
    j = parsed(resp)
    if engine == "chatgpt":
        return _chatgpt(j)
    if engine == "gemini":
        return _gemini(j)
    if engine == "google_ai_mode":
        return _ai_mode(google.no_highlights(j), _markdown(resp))
    if engine == "google_ai_overview":
        return _ai_overview(google.no_highlights(j), _markdown(resp))
    raise ValueError(f"unknown engine {engine}")
