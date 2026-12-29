"""The words of a search, the same for answers and pages: all must be there, `a OR b` either, `-word` not, `"a phrase"` as
written. parse() reads them; how each is looked for is the reader's (figures/answers.py, figures/sources.py)."""
import re
from dataclasses import dataclass


class BadSearch(ValueError):
    """Words that can't be looked for: the message says how to write them."""


@dataclass(frozen=True)
class Term:
    any: tuple          # one of these words or phrases
    without: bool = False


def parse(text):
    """The Terms of a search, those to leave out last."""
    out, joined = [], False
    for token in re.findall(r'-?"[^"]*"|[^\s"]+', text or ""):
        if token == "OR":
            if not out or joined:
                raise BadSearch("OR goes between two words: roses OR tulips")
            joined = True
            continue
        without = token.startswith("-") and len(token) > 1
        word = token[without:].strip('"').strip()
        if not re.search(r"\w", word):
            continue
        if joined:
            if without or out[-1].without:
                raise BadSearch("OR joins words to find, not words to leave out")
            out[-1] = Term((*out[-1].any, word))
        else:
            out.append(Term((word,), without))
        joined = False
    if joined:
        raise BadSearch("OR goes between two words: roses OR tulips")
    if not any(not t.without for t in out):
        raise BadSearch("name at least one word to find")
    return sorted(out, key=lambda t: t.without)
