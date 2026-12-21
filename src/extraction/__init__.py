"""Extraction of collected answers (store.py) through one parser per provider (parsers/).

Extractor versions are bumped by hand, next to the code they version: an engine's number in its provider's parser
module when that parser changes, parsers/common.py's VERSION when shared code does (source(), usable(),
text_fragment(), the quote rules, store.by_page()). `python src/rebuild.py extract` re-extracts the answers written
by an older version. A change to url_key()'s rules bumps common/urls.py's VERSION: store.remap_pages() then brings
pages.url_key to them before re-extraction (collection/derived.py)."""
from extraction import parsers
from extraction.parsers import common


def extractor_version(provider, engine):
    return f"c{common.VERSION}.e{parsers.PARSERS[provider].VERSION[engine]}"


def all_versions():
    """Every provider × engine extractor version: what collection/derived.py's code version is built from."""
    return sorted(extractor_version(p, e) for p, mod in parsers.PARSERS.items() for e in mod.VERSION)


UNLOADED = "AI Overview not loaded"
TRUNCATED = "AI Overview truncated"


def incomplete(provider, engine, raw):
    """Why a finished reply should be collected again instead of stored, or None (database.md, "Google answer text"): an AI Overview Google had
    started but not loaded when Oxylabs captured the page (its json then shows no overview), or one Google showed
    only part of (it stops on a title)."""
    if provider == "oxylabs" and engine == "google_ai_overview":
        if parsers.oxylabs.google_md_unloaded(raw):
            return UNLOADED
        if parsers.oxylabs.google_md_truncated(raw):
            return TRUNCATED
    return None
