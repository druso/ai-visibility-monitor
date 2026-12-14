"""The tracked documentation stands on its own (docs/development.md, "Documentation"): every relative link and
anchor in tracked Markdown resolves, and nothing tracked points at local-only material (the old task and analysis
folders, CLAUDE.md) or at the old docs folders."""
import re
import subprocess
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = re.compile(r"(^|/)(cases|fixtures|noise)/")   # answer and page texts kept as test data, not docs
FORBIDDEN = re.compile(r"project_docs|development_docs|insights_docs|CLAUDE\.md|docs/insights|docs/developments|archivedocs")
LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE = re.compile(r"^```.*?^```", re.S | re.M)
INLINE_CODE = re.compile(r"`[^`\n]*`")


UNTRACKED = {".git", ".venv", "data", "temp", ".claude", ".pytest_cache", "__pycache__", "node_modules"}


def tracked(*patterns):
    """The files git tracks; in a folder that isn't a git repository yet, every file outside the git-ignored folders."""
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=ROOT, capture_output=True, text=True)
    if top.returncode == 0 and Path(top.stdout.strip()).resolve() == ROOT:
        out = subprocess.run(["git", "ls-files", "-z", *patterns], cwd=ROOT, capture_output=True, text=True,
                             check=True)
        return [p for p in out.stdout.split("\0") if p and (ROOT / p).is_file()]
    files = [p.relative_to(ROOT) for p in ROOT.rglob("*") if p.is_file() and not p.is_symlink()
             and not UNTRACKED & set(p.relative_to(ROOT).parts) and p.name != "CLAUDE.md"]
    return [str(p) for p in files if not patterns or any(p.match(pat) for pat in patterns)]


def prose(text):
    """The text without code blocks and inline code, where links are not links."""
    return INLINE_CODE.sub("", FENCE.sub("", text))


def slug(heading):
    """GitHub's anchor for a heading."""
    s = unicodedata.normalize("NFKC", heading).strip().lower()
    s = re.sub(r"[`*~]|\[|\]\([^)]*\)", "", s)
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


def anchors(path):
    seen, out = {}, set()
    for line in prose(path.read_text(encoding="utf-8")).splitlines():
        m = re.match(r"#{1,6}\s+(.*?)\s*#*\s*$", line)
        if m:
            base = slug(m.group(1))
            n = seen.get(base, 0)
            seen[base] = n + 1
            out.add(base if n == 0 else f"{base}-{n}")
    return out


def broken_links(rel):
    src = ROOT / rel
    bad = []
    for target in LINK.findall(prose(src.read_text(encoding="utf-8"))):
        if re.match(r"[a-z][a-z0-9+.-]*:|/", target, re.I):        # http:, mailto:, file:, site-absolute
            continue
        path, _, anchor = target.partition("#")
        dest = (src.parent / path).resolve() if path else src
        if not dest.exists():
            bad.append(f"{rel}: {target} (no such file)")
        elif anchor and dest.suffix == ".md" and anchor not in anchors(dest):
            bad.append(f"{rel}: {target} (no such heading)")
    return bad


def test_links_resolve():
    bad = [b for rel in tracked("*.md") if not DATA.search(rel) for b in broken_links(rel)]
    assert not bad, "\n".join(bad)


def test_nothing_tracked_points_at_local_material():
    skip = {".gitignore", "tests/test_docs.py"}
    bad = []
    for rel in tracked():
        if rel in skip:
            continue
        try:
            text = (ROOT / rel).read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        bad += [f"{rel}:{n}: {line.strip()[:100]}" for n, line in enumerate(text.splitlines(), 1)
                if FORBIDDEN.search(line)]
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize("heading,expected", [
    ("The tick", "the-tick"),
    ("What agrees and what doesn't", "what-agrees-and-what-doesnt"),
    ("`analyse_answer` / `analyse_page`", "analyse_answer--analyse_page"),
])
def test_slug(heading, expected):
    assert slug(heading) == expected
