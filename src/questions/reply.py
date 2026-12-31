"""What every reply has in common: whose view, which prompts, which window and filters (head()), rows that go on from
`next_from` (Rows), long texts in parts (part()), and a length no reply passes (render(), which the server calls for
every tool, so that none can forget)."""
import json
from dataclasses import dataclass

from figures import basis, jsonify

MAX_CHARS = 15_000          # of a whole reply
PART, MAX_PART = 5_000, 12_000   # characters of a long text: by default, at most
MIN_PART = 500              # what is left of it at least when a reply is too long
CELL = 600                  # characters of a text in a row: the whole of it is in the tool that gives one item
WEB_TEXT = "web_text"       # the key a tool marks a reply with that carries words from outside (carries_web_text())
PROMPTS = {0: "non-branded", 1: "branded", None: "both"}


class Invalid(ValueError):
    """A question the assistant can correct: the message says what to ask instead."""


@dataclass
class Rows:
    """Rows as dicts, from number `start` of `total`. render() takes off the end what doesn't fit."""
    rows: list
    total: int
    start: int = 0

    def shown(self):
        end = self.start + len(self.rows)
        return {"rows": self.rows, "given": len(self.rows), "total": self.total,
                **({"next_from": end} if end < self.total else {})}


def rows(data, limit=None, start=0, total=None):
    """Rows of a frame or a list of dicts, `limit` of them after the first `start`: plain values, without the empty ones,
    long texts cut at CELL. total: given for data that is already cut to these rows."""
    if total is None:
        total = len(data)
        end = None if limit is None else start + limit
        data = data[start:end] if isinstance(data, list) else data.iloc[start:end]
    if total and start >= total:
        raise Invalid(f"from_row {start} is past the end: there are {total} rows, counted from 0")
    dicts = data if isinstance(data, list) else jsonify.records(data)[0]
    return Rows([{k: _cell(v) for k, v in jsonify.value(r).items() if v is not None} for r in dicts], total, start)


def _cell(v):
    if isinstance(v, str) and len(v) > CELL:
        return v[:CELL] + " […]"
    return [_cell(x) for x in v] if isinstance(v, list) else v


@dataclass
class Part:
    """A piece of a long text, from character `start` of `length`. render() shortens it when nothing else gives way."""
    text: str
    length: int
    start: int = 0

    def shown(self):
        end = self.start + len(self.text)
        return {"text": self.text, "length": self.length, **({"next_from_char": end} if end < self.length else {})}


def part(text, from_char=0, max_chars=PART):
    """The Part of a long text: at most MAX_PART characters from from_char on."""
    text = text or ""
    if from_char and from_char >= len(text):
        raise Invalid(f"from_char {from_char} is past the end: the text has {len(text)} characters")
    end = from_char + min(max_chars, MAX_PART)
    return Part(text[from_char:end], len(text), from_char)


def head(f, compared=False, which_prompts=True, **asked):
    """What a reply is about, first in it: the window (and the one it is set against), whose figures "us" are, which
    prompts, and the filters given (`asked`: as the caller wrote them)."""
    before = f.previous().window
    given = {k: v for k, v in asked.items() if v}
    return {"window": f"{f.window.start} to {f.window.end}",
            **({"compared_with": f"{before.start} to {before.end}"} if compared else {}),
            "us": basis.us(f), "provider": f.provider, **({"prompts": PROMPTS[f.branded]} if which_prompts else {}),
            **({"filters": given} if given else {})}


def carries_web_text(out):
    """Marks a reply that holds words of an answer or a web page, for the tools that sometimes do."""
    return {**out, WEB_TEXT: True}


def _text(out):
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)   # compact: fewer tokens


def render(out, site=None):
    """(the reply's text, whether its tool marked it as carrying web text). Rows under "rows" and the Part under "text"
    stand at the top level; Rows under any other name are {rows, given, total, next_from}. `site`: the web app's address, for
    a Link, of the reply or of a row. Over MAX_CHARS the longest rows
    lose their last ones, then the text its end, until it fits."""
    out = _linked(out, site)
    web = out.pop(WEB_TEXT, False)
    lists = [v for v in out.values() if isinstance(v, Rows)]
    for v in lists:
        v.rows = [_linked(r, site) for r in v.rows]
    while True:
        shown = {}
        for k, v in out.items():
            if not isinstance(v, (Rows, Part)):
                shown[k] = jsonify.value(v)
            elif k in ("rows", "text"):
                shown.update(v.shown())
            else:
                shown[k] = v.shown()
        over = len(text := _text(shown)) - MAX_CHARS
        if over <= 0:
            return text, web
        lengths = [(sum(len(_text(r)) + 1 for r in v.rows), v) for v in lists if len(v.rows) > 1]
        if not lengths:
            text_ = out.get("text")
            if isinstance(text_, Part) and len(text_.text) > over + MIN_PART:
                text_.text = text_.text[:-over]
                continue
            raise TooLong(f"{len(text)} characters, and no rows to leave out")
        _, longest = max(lengths, key=lambda x: x[0])
        while over > 0 and len(longest.rows) > 1:
            over -= len(_text(longest.rows.pop())) + 1


def _linked(said, site):
    """With each Link as the page's address, left out where there is no site."""
    return {k: site + v.path if isinstance(v, Link) else v for k, v in said.items() if site or not isinstance(v, Link)}


@dataclass
class Link:
    """The page of the web app that shows the same (figures.inputs.address()). render() leaves it out where the service
    has no pages."""
    path: str


class TooLong(RuntimeError):
    """A reply no row can be taken off: a fault of its tool, not of the question."""
