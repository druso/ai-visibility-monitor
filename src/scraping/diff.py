"""How two versions of a page's text differ, for a person deciding whether a later fetch changed anything that matters
(scraper.py --versions). Pure: texts in, numbers and lines out."""
import difflib


def compare(old, new, context=0, max_lines=40):
    """{similarity (0-1, on characters), added / removed (lines), lines (a unified diff of the changed lines, cut
    at max_lines)}."""
    old, new = old or "", new or ""
    a, b = old.splitlines(), new.splitlines()
    diff = [d for d in difflib.unified_diff(a, b, lineterm="", n=context) if not d.startswith(("---", "+++"))]
    changed = [d for d in diff if d[:1] in "+-"]
    return {"similarity": round(difflib.SequenceMatcher(None, old, new, autojunk=False).ratio(), 3),
            "added": sum(d.startswith("+") for d in changed), "removed": sum(d.startswith("-") for d in changed),
            "lines": diff[:max_lines] + ([f"... {len(diff) - max_lines} more lines"] if len(diff) > max_lines else [])}
