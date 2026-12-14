"""Text facts: structure and signals of a Markdown text, the same for AI answers (responses.answer_md) and fetched
pages (page_versions.text_md), so both can be compared column for column. Pure: no database."""
import re

FIELDS = ("words", "headings", "question_headings", "list_items", "tables", "md_links", "prices", "max_year")

HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$", re.M)
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+\S", re.M)
RULE_LINE = re.compile(r"^\s*(?:[-*_]\s*){3,}$", re.M)                # "* * *", "---": not list items
TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK = re.compile(r"(?<!!)\[([^\]]*)\]\((?:[^()\s]|\([^()\s]*\))+(?:\s+\"[^\"]*\")?\)")
URL = re.compile(r"(?:https?://|www\.)\S+")
CODE = re.compile(r"```.*?```", re.S)
MD_MARKS = re.compile(r"[*_`#>|~]|\\(?=\S)")
CURRENCY = r"(?:USD|EUR|GBP|ISK|kr\.?|\$|€|£)"
AMOUNT = r"\d{1,3}(?:[,.\s]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?"
PRICE = re.compile(rf"(?<![\w$€£]){CURRENCY}\s?(?:{AMOUNT})(?![\d])|(?<![\w.,])(?:{AMOUNT})\s?{CURRENCY}(?![A-Za-z])")
YEAR = re.compile(r"(?<![\w/.:-])(20\d{2})(?![\w/])")   # not inside tokens like "esv=f2096b39"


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


def text_facts(md):
    """FIELDS for a Markdown text (None or empty: zeros, max_year None)."""
    md = md or ""
    lines = md.split("\n")
    headings = [h.strip("*_ ").rstrip() for _, h in HEADING.findall(md)]
    tables = sum(1 for prev, line in zip(lines, lines[1:]) if "|" in prev and "-" in line and TABLE_SEP.match(line))
    no_code = CODE.sub(" ", md)
    text = plain(md)
    years = [int(y) for y in YEAR.findall(text)]
    return {
        "words": len(text.split()),
        "headings": len(headings),
        "question_headings": sum(h.rstrip("*_ :").endswith("?") for h in headings),
        "list_items": len(LIST_ITEM.findall(RULE_LINE.sub("", no_code))),
        "tables": tables,
        "md_links": len(LINK.findall(IMAGE.sub(" ", no_code))),
        "prices": len(PRICE.findall(text)),
        "max_year": max(years) if years else None,
    }
