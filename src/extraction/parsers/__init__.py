"""One parser per provider, each returning an extraction.model.Answer. A provider's module has:
- parse(engine, raw) -> Answer: the only place that knows the shape of its replies;
- VERSION: {engine: number}, bumped after changing its parser (extraction/__init__.py);
- COVERS: {engine: {object: since}}, what its replies hold (extraction.model.OBJECTS) and the date of the first reply
  known to hold it, None when only its documentation says so. An object that isn't declared is never returned.
What belongs to an engine whoever scrapes it is shared: google.py, chatgpt.py. Helpers for any of them: common.py."""
from extraction.parsers import brightdata, oxylabs

PARSERS = {"oxylabs": oxylabs, "brightdata": brightdata}


def parse(provider, engine, raw):
    return PARSERS[provider].parse(engine, raw)
