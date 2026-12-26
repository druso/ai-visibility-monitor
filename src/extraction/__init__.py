"""Extraction of stored replies (store.py) through one parser per provider (parsers/).

Parser versions are bumped by hand, next to the code they version: an engine's number in its provider's parser module
when that parser changes (or google.py or chatgpt.py, which it uses), parsers/common.py's VERSION when shared code does
(source(), usable(), text_fragment(), the quote rules, model.py, store.by_page()). Nothing already read changes by it:
new replies are read with the new parser, and `python src/rebuild.py extract` reads the stored ones again. A change to
url_key()'s rules bumps common/urls.py's VERSION: store.remap_pages() then brings pages.url_key to them
(collection/reading.py, remap())."""
from extraction import parsers
from extraction.model import Unreadable
from extraction.parsers import common


def parser_version(provider, engine):
    return f"c{common.VERSION}.e{parsers.PARSERS[provider].VERSION[engine]}"


def declared():
    """What every parser's COVERS says, as sorted (provider, engine, object, since)."""
    return sorted((p, e, obj, since) for p, mod in parsers.PARSERS.items() for e, covers in mod.COVERS.items()
                  for obj, since in covers.items())


def read(provider, engine, raw):
    """The Answer a reply holds. Raises Unreadable when it can't be read: the parser fails on it, or it lacks the text
    it should have. Only an AI Overview can have none and be read: Google doesn't show one for every search, and its
    organic results tell that the page was there."""
    try:
        answer = parsers.parse(provider, engine, raw)
    except Unreadable:
        raise
    except Exception as e:
        raise Unreadable(f"parse: {type(e).__name__}: {e}"[:2000]) from e
    if not answer.has_answer:
        if engine != "google_ai_overview":
            raise Unreadable("the reply has no answer text")
        if not answer.organic:
            raise Unreadable("the reply has neither an AI Overview nor organic results")
    return answer
