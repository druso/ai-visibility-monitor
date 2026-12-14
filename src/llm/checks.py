"""Checks on a reply before it is stored. Each raises ValueError with a reason the model can act on (fed back on the
retry).

- clean_nul(): repairs NUL characters a model sometimes writes (Postgres text can't hold them);
- validate(): the JSON schema again (the API's strict mode already enforces it; this is a safety net);
- check_quotes(): every value at the analysis's `quote_fields` is the content's own words. A quote's words
  (lowercased; Markdown link targets and punctuation dropped) are matched in order against the content's
  (difflib matching blocks), each piece between ellipses ("..." or "…", where the model joins passages) on its own.
  At least QUOTE_MIN_COVERAGE of its words must be found, and at least QUOTE_MIN_IN_RUNS of them in runs of
  QUOTE_MIN_RUN or more consecutive words (a piece shorter than that: found whole). The second condition stops common
  words scattered through a long content from adding up to a match; it is loose because faithful quotes often carry
  a glitch (a broken character, a split number, a word added in brackets) that cuts their runs. Empty quotes are
  skipped.
"""
import difflib
import re

import jsonschema

QUOTE_MIN_COVERAGE = 0.8
QUOTE_MIN_IN_RUNS = 0.5
QUOTE_MIN_RUN = 3
_ELLIPSIS = re.compile(r"\.{3,}|…")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_WORD = re.compile(r"\d+|[^\W\d_]+")   # digits and letters apart: scraped text glues them ("$153per person")


def words(text):
    return _WORD.findall(_LINK.sub(r"\1", text or "").lower())


# A model sometimes writes a JSON escape with its leading zeros as a NUL: "Mus\\u0000e9e" for "Musée" (seen in
# a page reply). Postgres text cannot hold NUL, so a reply is cleaned before it is checked and stored.
_BROKEN_ESCAPE = re.compile("\x00([0-9a-fA-F]{2})")


def clean_nul(value):
    """The reply with NUL characters repaired or removed, in every string (keys included): NUL + two hex digits
    becomes that character (the escape the model meant), any other NUL goes."""
    if isinstance(value, str):
        return _BROKEN_ESCAPE.sub(lambda m: chr(int(m.group(1), 16)), value).replace("\x00", "")
    if isinstance(value, list):
        return [clean_nul(v) for v in value]
    if isinstance(value, dict):
        return {clean_nul(k): clean_nul(v) for k, v in value.items()}
    return value


def validate(data, schema):
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as e:
        where = ".".join(str(p) for p in e.absolute_path)
        raise ValueError(f"the reply does not match the schema{f' at {where}' if where else ''}: {e.message}")


def values_at(data, path):
    """(location, value) for every value at a quote path: dots between levels, a list is gone through item by item,
    `*` stands for every key of an object. E.g. `risks.quote`, `values.*.quote`."""
    out = []

    def walk(node, parts, where):
        if isinstance(node, list):
            for i, x in enumerate(node):
                walk(x, parts, f"{where}[{i}]")
            return
        if not parts:
            out.append((where, node))
            return
        head, rest = parts[0], parts[1:]
        if not isinstance(node, dict):
            return
        keys = list(node) if head == "*" else ([head] if head in node else [])
        for k in keys:
            walk(node[k], rest, f"{where}.{k}" if where else k)

    walk(data, path.split("."), "")
    return out


class QuoteMatcher:
    """Matches quotes against one content; the content's word index is built once."""

    def __init__(self, content):
        self.matcher = difflib.SequenceMatcher(None, autojunk=False)
        self.matcher.set_seq2(words(content))

    def coverage(self, quote, run=1):
        """The share of the quote's words found, counting only runs of `run` or more words (see the module doc)."""
        found = total = 0
        for piece in _ELLIPSIS.split(quote):
            q = words(piece)
            if not q:
                continue
            self.matcher.set_seq1(q)
            least = min(run, len(q))
            found += sum(b.size for b in self.matcher.get_matching_blocks() if b.size >= least)
            total += len(q)
        return found / total if total else 1.0

    def problem(self, quote):
        """Why the quote isn't the content's own words, or None (see the module doc)."""
        cov = self.coverage(quote)
        if cov < QUOTE_MIN_COVERAGE:
            return f"only {cov:.0%} of its words are found in order"
        if self.coverage(quote, QUOTE_MIN_RUN) < QUOTE_MIN_IN_RUNS:
            return "its words are found only scattered, not as runs of consecutive words"
        return None

    def passes(self, quote):
        return self.problem(quote) is None


def check_quotes(data, quote_fields, content):
    matcher = QuoteMatcher(content)
    for path in quote_fields:
        for where, quote in values_at(data, path):
            if not isinstance(quote, str) or not quote.strip():
                continue
            why = matcher.problem(quote)
            if why:
                raise ValueError(f"the quote at {where} is not the content's own words ({why}): \"{quote[:200]}\". "
                                 f"Quote a passage of the content as it is written; shorten it or join passages "
                                 f"with '...', never paraphrase or add to it")
