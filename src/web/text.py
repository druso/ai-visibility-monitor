"""Words from outside as HTML: an answer's Markdown, a search's snippet. Nothing of theirs is ever markup of ours: HTML in
them is shown as text, images aren't loaded, and only http and https addresses become links."""
import re

from markdown_it import MarkdownIt
from markdown_it.token import Token
from markupsafe import Markup, escape

from figures import answers, basis, definitions

TOP = 3   # an answer's first heading level: the page's own come before


def _is_web(address):
    return re.match(r"https?://", address or "", re.I) is not None


def _ours(state):
    """Headings below the page's, links that don't say where they were followed from, and the brands marked."""
    for block in state.tokens:
        if block.type in ("heading_open", "heading_close"):
            block.tag = f"h{min(6, int(block.tag[1]) + TOP - 1)}"
        if block.children:
            for token in block.children:
                if token.type == "link_open":
                    token.attrSet("rel", "noreferrer noopener nofollow")
            block.children = [t for child in block.children for t in _marked(child, state.env.get("brands", ()))]


def _marked(token, brands):
    if token.type != "text":
        return [token]
    out, pos = [], 0
    for start, end, name in answers.brand_spans(token.content, brands):
        css = next(b["is"] for b in brands if b["name"] == name)
        out += [_text(token.content[pos:start]), Token("brand", "", 0, content=token.content[start:end],
                                                       meta={"name": name, "is": css})]
        pos = end
    return [*out, _text(token.content[pos:])]


def _text(content):
    return Token("text", "", 0, content=content)


def _brand(renderer, tokens, i, options, env):
    t = tokens[i]
    return str(Markup('<mark class="{}" title="{}">{}</mark>').format(t.meta["is"], t.meta["name"], t.content))


_md = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"]).disable("image")
_md.validateLink = _is_web
_md.core.ruler.push("ours", _ours)
_md.add_render_rule("brand", _brand)


def markdown(text, brands=()):
    """An answer's text; `brands`: those to mark, as [{name, patterns, is: the mark's class}]."""
    return Markup(_md.render(text or "", {"brands": brands}))   # noqa: S704: what _md writes is escaped


def snippet(text):
    """A text with its **words** strong."""
    parts = re.split(r"\*\*(.+?)\*\*", text or "")
    return Markup("").join(Markup("<strong>{}</strong>").format(p) if i % 2 else escape(p) for i, p in enumerate(parts))


CODE = re.compile(r"(?<![\w/.:=?&%#-])[a-z0-9]+(?:_[a-z0-9]+)+(?![\w/.=?&%#-])")   # too_dear, not in an address


def in_words(value):
    """What an analysis found or a rule says, with its codes as words: `too_dear` as "too dear", an engine by its name. A
    quote after a value stays as it is."""
    if isinstance(value, list):
        return [in_words(v) for v in value]
    if not isinstance(value, str):
        return value
    said, dash, quote = value.partition(' — "')
    return CODE.sub(lambda m: definitions.ENGINE_NAMES.get(m[0], m[0].replace("_", " ")), said) + dash + quote


def in_sentence(us):
    """Whose view it is, as written inside a sentence."""
    return "our brands" if us == basis.US else us


def field_labels(names):
    """{an analysis field: its name in words}, with the analysis where two of these would read the same."""
    short = {n: in_words(n.partition(".")[2] or n).replace(".", " ").replace("_", " ").replace("=", ": ") for n in names}
    said = list(short.values())
    return {n: f"{n.partition('.')[0].replace('_', ' ')}: {s}" if said.count(s) > 1 else s for n, s in short.items()}


def timed(value):
    """when(), a date or time kept on one line."""
    said = when(value)
    if isinstance(said, str) and re.fullmatch(r"\d{4}-\d\d-\d\d( \d\d:\d\d)?", said):
        return Markup("<time>{}</time>").format(said)
    return said


def when(value):
    """A stored time (ISO 8601, UTC) to the minute, as people read it; anything else as it is."""
    found = isinstance(value, str) and re.fullmatch(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d)(:[\d.]+)?(\+00:00|Z)?", value)
    return f"{found[1]} {found[2]}" if found else value


def is_web(address):
    """Whether a value is an address to link to."""
    return isinstance(address, str) and _is_web(address)
