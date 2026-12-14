"""One parser per provider; each returns the same shape (parsers/common.py)."""
from extraction.parsers import brightdata, oxylabs

PARSERS = {"oxylabs": oxylabs, "brightdata": brightdata}


def parse(provider, engine, raw):
    return PARSERS[provider].parse(engine, raw)
