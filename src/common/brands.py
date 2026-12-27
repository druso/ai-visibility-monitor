"""Tracked brands (the brands table) and matching them in a text: answers, page
versions, LLM inputs."""
import json
import re


def load_brands(con):
    """[(id, name, compiled patterns)] of the brands looked for: a deleted one isn't."""
    return compiled((r["id"], r["name"], json.loads(r["patterns"])) for r in con.execute(
        "SELECT id, name, patterns FROM brands WHERE deleted_at IS NULL ORDER BY id"))


def compiled(brands):
    """load_brands()' rows, of (id, name, patterns)."""
    return [(id_, name, [re.compile(p, re.I) for p in patterns]) for id_, name, patterns in brands]


_SPACES = re.compile(r"\s+")
_ODD_SPACE = re.compile(r"[^\S ]| {2,}")


def squeeze(text):
    """text with every run of whitespace (non-breaking spaces, line breaks, double spaces) as one space, and for each
    character of it the offset of the character it came from in text. Patterns are written with plain spaces."""
    if not _ODD_SPACE.search(text):
        return text, None
    out, pos, last = [], [], 0
    for m in _SPACES.finditer(text):
        out.append(text[last:m.start()] + " ")
        pos.extend(range(last, m.start() + 1))
        last = m.end()
    out.append(text[last:])
    pos.extend(range(last, len(text)))
    return "".join(out), pos


def brand_mentions(text, brands):
    """Tracked brands named in text, in order of first appearance. Matched on squeeze(text); offsets are text's."""
    flat, pos = squeeze(text)
    hits = []
    for brand_id, name, pats in brands:
        idx = sorted(m.start() for p in pats for m in p.finditer(flat))
        if idx:
            s = idx[0] if pos is None else pos[idx[0]]
            snippet = text[max(0, s - 80): s + 120].replace("\n", " ")
            hits.append({"brand_id": brand_id, "brand": name, "first_char": s, "count": len(idx), "snippet": snippet})
    hits.sort(key=lambda h: h["first_char"])
    for i, h in enumerate(hits, 1):
        h["first_pos"] = i
    return hits
