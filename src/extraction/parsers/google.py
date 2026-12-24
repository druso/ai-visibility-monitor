"""What Google's two engines (AI Overview, AI Mode) put in a reply, whoever scrapes it: redirects instead of page URLs,
highlight marks, the buttons and product cards inside the answer, and the answer itself in the page rendered as Markdown
(docs/database.md, "Google answer text"). After a change here, bump both engines' numbers in every provider's
VERSION."""
import re
from dataclasses import replace
from urllib.parse import urljoin, urlsplit

from common.urls import domain, text_fragment

# Google local-pack cards put their button labels before the text ("Call Directions Website Best for…",
# "CallDirectionsWebsiteGrand Hotel"). A label is stripped only before a capitalised word, so a sentence starting
# with the word ("Call ahead to book", "Directions from the airport") keeps it.
_BUTTONS = re.compile(r"^(?:(?:Call|Directions|Website)\s*(?=[A-Z]))+")


def strip_buttons(text):
    return _BUTTONS.sub("", text)


def is_redirect(url):
    """Google's redirect to a source's page (google.com/goto?url=<opaque token>)."""
    return domain(url) == "google.com" and urlsplit(url).path == "/goto"


def absolute(url):
    """A link of Google's page, which can be relative ("/goto?url=…"), as a whole URL."""
    return urljoin("https://www.google.com/", url) if url and url.startswith("/") else url


def follow(sources, targets):
    """The sources with each redirect swapped for its page ({redirect: page URL}); one not resolved is left out."""
    out = []
    for x in sources:
        if is_redirect(x.url):
            if x.url not in targets:
                continue
            x = replace(x, url=targets[x.url], page_quotes=text_fragment(targets[x.url]))
        out.append(x)
    return out


# Google's marks around the passage it highlights, in the markdown and the json text of both engines, each with a space
# of its own on both sides ("from  [Highlight start] **8 AM** [Highlight end]  on"); sometimes between two bold marks.
HIGHLIGHT_IN_BOLD = re.compile(r"\*\* ?\[Highlight (?:start|end)\] ?\*\*")
HIGHLIGHT = re.compile(r" ?\[Highlight (?:start|end)\] ?")


def no_highlights(o):
    """A string, or every string of a nested block, without Google's highlight marks."""
    if isinstance(o, str):
        return HIGHLIGHT.sub("", HIGHLIGHT_IN_BOLD.sub("**", o)) if "[Highlight " in o else o
    if isinstance(o, dict):
        return {k: no_highlights(v) for k, v in o.items()}
    if isinstance(o, list):
        return [no_highlights(v) for v in o]
    return o


# Google's answer in the page as Markdown, for both engines (an expanded AI Overview renders like AI Mode):
# a heading "AI Mode reply for <query>" or "AI Mode replied:", then the answer, then (AI Mode) the copy button or
# (AI Overview) Google's follow-up quiz ("#### Which regions…?", options, "1 of 2") and the sources panel: a list
# item starting with an image ("* ![](…)"), a favicon or thumbnail alone on its line, or a video source
# ("YouTube·Channel"). In the answer, favicons are glued to a source chip ("![](…)Site +1"); place cards' images
# may be bare data URIs, so those don't end it.
MD_START = re.compile(r"^#+ AI Mode repl(?:y for .*|ied:?)$", re.M)
MD_END = re.compile(
    r"Copied to clipboard|^#$|^# \S"                                   # copy button, an h1 ("# Shared": sources)
    r"|^#{2,4} [^\n]*\?\n(?:[^\n]*\n){0,40}?\d+ of \d+$"              # follow-up quiz
    r"|^\* !\[\]\(|^!\[\]\(https://encrypted-tbn\d\.gstatic\.com/[^)]*\)\s*$"  # sources panel: an item
    r"|^\w[\w .'&-]*\w·\S"                                              # "YouTube·Channel", "Instagram·Author"
    r"|^Show all|^AI responses may include mistakes", re.M)
MD_UNLOADED = re.compile(r"\s*(?:Loading\.\.\.|Show more)\s*\n")   # an AI Overview Google hadn't loaded
MD_DROP = re.compile(
    r"^\s*(?:!\[[^\]]*\]\([^)]*\).*"            # images, and the source chips glued to them ("![](…)Site +1")
    r"|---+"                                     # separators between place cards
    r"|Call|\[(?:Directions|Website)\]\([^)]*\)"  # place-card buttons
    r"|(?:Open|Closed)[A-ZÀ-Þ][^\n]*"            # place-card opening state glued to its town ("OpenEllerton")
    r"|\[Learn more\]\([^)]*\)"                 # AI Overview's footer link
    r"|\d(?:\.\d)?|\(\d[\d.,]*K?\))\s*$")         # place-card rating and review count


# Google's product cards: a link to its product viewer whose text is the card, ending "Go to product viewer dialog for
# this item." In an AI Overview it is inline, the name glued to that phrase ("…MaskGo to product viewer…"); in AI Mode
# a block: image, name, price, merchant, phrase, one per line. Only the product name stays: price and merchant are
# shopping data, not the answer naming a brand (database.md, "Google answer text").
PRODUCT_VIEWER = r"Go to product viewer dialog for this item\.?"
PRODUCT_CARD = re.compile(r"\[((?:!\[[^\]]*\]\([^)]*\)|[^\[\]])*?)" + PRODUCT_VIEWER + r"\]\([^)]*\)")
# Source chips in the answer: a word joiner (U+2060), the source's name, maybe a non-breaking space and "+N" (more
# sources), at the end of a line ("…renewal.\u2060Example Site +1"). The sources themselves come from the json.
CHIP = re.compile(r"(?:\u2060[^\n\u2060]{1,80})+$", re.M)


def _product_name(card):
    """The product name in a product card's link text (images dropped, the first line left)."""
    lines = [l.strip() for l in re.sub(r"!\[[^\]]*\]\([^)]*\)", "", card).splitlines()]
    return next((l for l in lines if l), "")


def clean(md):
    """Google's answer markdown without product-card extras and source chips."""
    md = PRODUCT_CARD.sub(lambda m: _product_name(m.group(1)), md)
    md = re.sub(PRODUCT_VIEWER, "", md)
    return CHIP.sub("", md)


MD_PAA = re.compile(r"People also ask\n\s*\n[^\n]+\n\s*\n\*\*AI Overview\*\*\s*$")   # a question's own answer


def _sections(md):
    """The page's own "AI Mode reply…" sections (not those answering a "People also ask" question), in page order,
    each cut at its end marker; None for one Google hadn't loaded."""
    out = []
    for start in MD_START.finditer(md):
        if MD_PAA.search(md[max(0, start.start() - 400):start.start()]):
            continue
        body = md[start.end():]
        end = MD_END.search(body)
        out.append(None if MD_UNLOADED.match(body) else body[:end.start() if end else len(body)])
    return out


def unloaded(page):
    """True when the markdown shows Google's AI answer but not loaded ("Loading...", or "Can't generate an AI overview
    right now. Try again later."): the json then shows no AI Overview, though Google had one."""
    sections = _sections(page)
    return bool(sections) and not any(sections)


MD_STILL_LOADING = re.compile(r"^\s*Loading\.\.\.\s*$", re.M)
STILL_LOADING_WINDOW = 300   # characters after the answer's end marker; the sources panel comes later


def truncated(page):
    """True when Google showed only part of its AI Overview: the answer stops on a title with nothing under it ("Top Day
    Spas in Springfield", then "AI responses may include mistakes"; or a one-sentence overview ending in ":"), or its
    first sentence loaded and the rest was still "Loading..." just after the answer's end marker (one sentence, "#
    Shared", "0 files", "Loading...")."""
    md = answer_md(page)
    last = md.splitlines()[-1].strip() if md else ""
    if bool(last) and (last.endswith(":") or (len(last) < 80 and not re.search(r"[.!?)*]$", last)
                                              and not last.startswith(("*", "-", "|")))):
        return True
    return bool(md) and _still_loading(page)


def _still_loading(md):
    """True when the first loaded "AI Mode reply…" section is followed, right after its end marker, by "Loading..."."""
    for start in MD_START.finditer(md):
        if MD_PAA.search(md[max(0, start.start() - 400):start.start()]):
            continue
        body = md[start.end():]
        if MD_UNLOADED.match(body):
            continue
        end = MD_END.search(body)
        return bool(end) and bool(MD_STILL_LOADING.search(body[end.start():end.start() + STILL_LOADING_WINDOW]))
    return False


# Google's inline links: redirects, relative in the markdown ("[Orchard Hall](/goto?url=<token>)"). Only their text
# stays: the link leads nowhere outside Google's page, and the json lists the sources. Some are written as images
# ("![Site · 1 year ago](/goto?…)", the credit of a quoted post).
INLINE_REDIRECT = re.compile(r"!?\[!?((?:[^\[\]]|\[[^\[\]]*\])*)\]\((?:https?://www\.google\.com)?/goto\?[^)\s]*\)")


def answer_md(page):
    """Google's answer (AI Mode, or an expanded AI Overview) in the results page as Markdown: the first loaded section
    after an "AI Mode reply…" heading, up to the copy button, follow-up quiz or sources panel, skipping the answers to
    "People also ask" questions further down the page (the json reads the same section). Unlike the json it keeps the
    place cards' names (Google's local cards: a title, then the description) and the lists and bold names. Images,
    chips, ratings, card buttons and product cards' price and merchant are dropped.
    None when the reply has no markdown (answers stored without the markdown output) or no loaded section."""
    for section in filter(None, _sections(page)):
        lines = [l for l in clean(section).splitlines() if not MD_DROP.match(l)]
        text = INLINE_REDIRECT.sub(r"\1", re.sub(r"</?u>", "", "\n".join(lines)))
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if text:
            return text
    return None
