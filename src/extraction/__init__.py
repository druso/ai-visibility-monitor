"""Extraction of collected answers (store.py) through one parser per provider (parsers/).

Extractor versions are bumped by hand, next to the code they version: an engine's number in its provider's parser module
when that parser changes (or google.py or chatgpt.py, which it uses), parsers/common.py's VERSION when shared code does
(source(), usable(), text_fragment(), the quote rules, model.py, store.by_page()). `python src/rebuild.py extract`
re-extracts the answers written by an older version. A change to url_key()'s rules bumps common/urls.py's VERSION:
store.remap_pages() then brings pages.url_key to them before re-extraction (collection/derived.py)."""
from extraction import parsers
from extraction.parsers import common


def extractor_version(provider, engine):
    return f"c{common.VERSION}.e{parsers.PARSERS[provider].VERSION[engine]}"


def declared():
    """What every parser's COVERS says, as sorted (provider, engine, object, since)."""
    return sorted((p, e, obj, since) for p, mod in parsers.PARSERS.items() for e, covers in mod.COVERS.items()
                  for obj, since in covers.items())


def all_versions():
    """Every provider × engine extractor version: what collection/derived.py's code version is built from."""
    return sorted(extractor_version(p, e) for p, mod in parsers.PARSERS.items() for e in mod.VERSION)
