"""What the light analyses count in a Markdown text: an AI answer's (responses.answer_md) or a fetched page's
(page_versions.text_md). Pure: no database."""
import re

FIELDS = ("words", "question_headings")

HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$", re.M)
RULE_LINE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.M)                # "* * *", "---": not list items
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK = re.compile(r"(?<!!)\[([^\]]*)\]\((?:[^()\s]|\([^()\s]*\))+(?:\s+\"[^\"]*\")?\)")
URL = re.compile(r"(?:https?://|www\.)\S+")
CODE = re.compile(r"```.*?```", re.S)
MD_MARKS = re.compile(r"[*_`#>|~]|\\(?=\S)")


def plain(md):
    """The readable text: images, code and URLs dropped, links reduced to their text, Markdown marks removed."""
    text = CODE.sub(" ", md or "")
    text = IMAGE.sub(" ", text)
    text = LINK.sub(r"\1", text)
    text = URL.sub(" ", text)
    text = RULE_LINE.sub(" ", text)
    text = "\n".join(" " if TABLE_SEP.match(line) else line for line in text.split("\n"))
    text = re.sub(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+", " ", text, flags=re.M)
    return MD_MARKS.sub(" ", text)


def heading_text(md):
    """The headings of a Markdown text, one per line."""
    return "\n".join(h for _, h in HEADING.findall(md or ""))


def words(md):
    """How many words the readable text has."""
    return len(plain(md).split())


def text_facts(md):
    """FIELDS for a page's Markdown text (None or empty: zeros)."""
    headings = heading_text(md).split("\n")
    return {"words": words(md), "question_headings": sum(h.rstrip("*_ :").endswith("?") for h in headings)}
