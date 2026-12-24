"""What ChatGPT puts in a reply, whoever scrapes it: its own answer stream, source chips and ad links. After a change
here, bump ChatGPT's number in every provider's VERSION.

The stream is the list of events ChatGPT sent the browser, each a JSON object. Two are read, by their shape: names and
ids are ChatGPT's and can change.
- The answer as a program: `code`, calls like jsx("text", null, …) nested as the page is, its texts in `constants`, and
  `componentResults`, {id: {"state": …}}, what each special component shows. A source mark is a component whose state
  has `items` with a `url`: every page behind the mark ("Site +2"). Its place in the code is its place in the text.
- `searchSources`: the pages the search found, cited or not."""
import json
import re
from dataclasses import dataclass

from common.urls import domain, url_key
from extraction.parsers import common

AD_URL = re.compile(r"[?&;](oppref|olref)=|utm_medium=(cpc|paid)")


def own_link(url):
    """A link in the text that is the answer's: not an ad's, nor OpenAI's own help."""
    return bool(url) and not AD_URL.search(url) and domain(url) != "help.openai.com"


@dataclass
class Mark:
    """A source mark: the pages behind it, as {url, title, source_name}, and the text it follows ('' when it stands
    outside a paragraph, e.g. under a whole list)."""
    pages: list[dict]
    text: str = ""


@dataclass
class Stream:
    """What the stream says; None for what it doesn't hold (or not in a shape we know)."""
    marks: list[Mark] | None = None     # in the order of the text
    found: list[dict] | None = None     # the search's pages, as {url, title}


def read_stream(events):
    out = Stream()
    for raw in events if isinstance(events, list) else []:
        if not isinstance(raw, str) or not ("componentResults" in raw or "searchSources" in raw):
            continue
        try:
            event = json.loads(raw)
            for program in _programs(event):
                # The last one is whole.
                out.marks = _marks(program["code"], program["constants"], program["components"])
        except ValueError:   # not JSON, or a text in the code we can't read
            continue
        for found in _values(event, "searchSources"):
            out.found = (out.found or []) + _pages(_values(found, "entries"))
    return out


def _values(o, key):
    """Every value of `key`, at any depth."""
    if isinstance(o, dict):
        for k, v in o.items():
            if k == key:
                yield v
            else:
                yield from _values(v, key)
    elif isinstance(o, list):
        for v in o:
            yield from _values(v, key)


def _pages(lists):
    return [x for items in lists if isinstance(items, list) for x in items
            if isinstance(x, dict) and isinstance(x.get("url"), str)]


def _programs(o):
    """The programs in an event: {code, constants, components}."""
    if isinstance(o, dict):
        if isinstance(o.get("code"), str) and isinstance(o.get("constants"), dict):
            components = next((c for c in _values(o.get("appData"), "componentResults") if isinstance(c, dict)), None)
            if components is not None:
                yield {"code": o["code"], "constants": o["constants"], "components": components}
                return
        o = list(o.values())
    for v in o if isinstance(o, list) else []:
        yield from _programs(v)


TOKEN = re.compile(r'\.jsx\(\s*(?:"(?P<tag>[^"]*)"|[\w.$]+)|\w*[cC]onstants\["(?P<constant>\w+)"\]'
                   r'|(?P<string>"(?:[^"\\]|\\.)*")|(?P<open>[({\[])|(?P<close>[)}\]])')
PARAGRAPHS = ("text", "title")   # the elements that hold one passage


def _marks(code, constants, components):
    """The source marks of a program. The text a mark follows is that of its paragraph since the mark before it (two
    marks in a row share it)."""
    states = {k: v["state"] for k, v in components.items() if isinstance(v, dict) and isinstance(v.get("state"), dict)}
    pages = {k: p for k, s in states.items() if (p := _pages([s.get("items")]))}
    out, seen = [], set()
    stack = []   # open brackets: None, "props" (an object or a list), or a call as [tag, texts, component id]

    def paragraph():
        return next((c for c in reversed(stack) if isinstance(c, list) and c[0] in PARAGRAPHS), None)

    def add(text):
        call = next((c for c in reversed(stack) if isinstance(c, list)), None)
        if call and text:
            call[1].append(text)

    for m in TOKEN.finditer(code):
        if m.group().startswith(".jsx("):
            stack.append([m["tag"], [], None])
        elif m["open"]:
            stack.append(None if m["open"] == "(" else "props")
        elif m["close"]:
            closed = stack.pop() if stack else None
            if not isinstance(closed, list):
                continue
            tag, texts, component = closed
            if component in pages:
                p = paragraph()
                if component not in seen:
                    seen.add(component)
                    out.append(Mark(pages[component], _passage(p[1]) if p else ""))
                if p:
                    p[1].append(MARK)
            elif component:   # a name or a link, shown as its value or title
                state = states[component]
                add(next((state[k] for k in ("value", "title") if isinstance(state.get(k), str)), ""))
            elif tag not in PARAGRAPHS:
                add("".join(texts))
        else:
            value = constants.get(m["constant"]) if m["constant"] else json.loads(m["string"])
            if next((c for c in reversed(stack) if c is not None), None) == "props":
                call = next((c for c in reversed(stack) if isinstance(c, list)), None)
                if call and isinstance(value, str) and value in states:
                    call[2] = value
            elif isinstance(value, str):
                add(value)
    out += [Mark(p) for k, p in pages.items() if k not in seen]   # one the code doesn't show where
    return out


MARK = "\0"


def _passage(texts):
    parts = [re.sub(r"\s+", " ", t).strip() for t in "".join(texts).split(MARK)]
    return next((t for t in reversed(parts) if re.search(r"\w", t)), "")


LABEL = re.compile(r"[:·|–—-]$")


def _is_passage(text):
    """Whether the text before a mark can be a quote: a label ("Sources:", "Official website ·") says nothing."""
    return bool(text) and not LABEL.search(text.rstrip())


def mark_quotes(marks, sources, answer_md):
    """Give each source the texts its marks follow, as answer quotes: only a text that is in the answer word for word
    and once, so that its place is certain."""
    answer = common.plain(answer_md)
    by_page = {}
    for x in sources:
        if common.readable(x.url):
            by_page.setdefault(url_key(x.url), x)
    for mark in marks:
        if not _is_passage(mark.text) or answer.count(mark.text) != 1:
            continue
        for page in mark.pages:
            x = by_page.get(url_key(page["url"])) if common.readable(page["url"]) else None
            if x and mark.text not in x.answer_quotes:
                x.answer_quotes.append(mark.text)


def chip_quotes(blocks, sources):
    """Quotes from the answer's source chips, for a reply whose stream can't be read. A chip sits after the paragraph it
    backs and names one source's domain (plus "+N" others, unnamed). The paragraph becomes that source's answer quote,
    but only when exactly one marked page in the answer has that domain, so no quote is given to the wrong page.
    blocks: the answer in order, as ("text", paragraph) and ("chip", domain)."""
    sources = [x for x in sources if common.readable(x.url)]   # usable() drops the others later
    pages = {}
    for x in sources:
        pages.setdefault(domain(x.url), set()).add(url_key(x.url))
    last, skip = "", 0
    for kind, value in blocks:
        if kind == "chip":
            if _is_passage(last) and len(pages.get(value, ())) == 1:
                key = next(iter(pages[value]))
                x = next(x for x in sources if url_key(x.url) == key)
                if last not in x.answer_quotes:
                    x.answer_quotes.append(last)
            skip = 2           # the chip's source name, then maybe "+N"
        elif skip and (skip == 2 or re.fullmatch(r"\+\d+", value.strip())):
            skip -= 1
        else:
            skip = 0
            if value.strip():
                last = common.plain(value)
