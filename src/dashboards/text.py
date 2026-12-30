"""The text of a note: Markdown of ours, with no HTML, image or address outside this app. A dashboard changes without
anybody's approval, and an assistant that has just read web pages may be the one to write it."""
import re

from markdown_it import MarkdownIt
from markupsafe import Markup

HTML = re.compile(r"<\s*/?\s*[a-z!]", re.I)


def is_ours(address):
    """Whether an address stays in this app: /prompts, not //elsewhere.example nor https://…"""
    return re.match(r"/(?![/\\])", address or "") is not None


_md = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")
_md.validateLink = is_ours
_every = MarkdownIt("commonmark", {"html": False})   # to find the addresses that _md leaves out
_every.validateLink = lambda address: True


def problem(text):
    """What a note may not hold, or None."""
    if HTML.search(text):
        return "holds HTML: write Markdown"
    for block in _every.parse(text):
        for token in block.children or []:
            if token.type == "image":
                return "holds an image: a note is text"
            if token.type == "link_open" and not is_ours(token.attrGet("href")):
                return f"links to {token.attrGet('href')}: only pages of this app can be linked, written /answers"
    return None


def html(text):
    """The note as HTML. Whatever problem() would refuse comes out as text."""
    return Markup(_md.render(text))   # noqa: S704: what _md writes is escaped
