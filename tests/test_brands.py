import re

from common.brands import brand_mentions
from storage import config_files, config_tables

BRANDS = [(i, name, [re.compile(p, re.I) for p in pats])
          for i, (name, (_, pats)) in enumerate(config_files.read_brands_file().items())]


def found(text):
    return [h["brand"] for h in brand_mentions(text, BRANDS)]


def test_orchard_hall_valdoria_matches():
    for text in ["The Orchard Hall is near Westbury.", "Orchard Hall Valdoria opens at 8.", "the orchard hall's roses",
                 "Book the Orchard Hall in advance.", "Orchard Hall on the Linden Peninsula"]:
        assert found(text) == ["Orchard Hall"], text


def test_orchard_hall_false_positives():
    for text in ["Dunmore's Orchard Hall is packed by noon.", "the Orchard Hall in the small village of Dunmore",
                 "Orchard Hall in Brackley", "Orchard Hall, Quenby", "Pour an Orchard Hall cider over ice.",
                 "The Orchard Hall (1974) is a period drama.", "A Night at the Orchard Hall (1988)"]:
        assert "Orchard Hall" not in found(text), text


def test_odd_whitespace_inside_a_name_matches():
    """Scraped text has non-breaking spaces, line breaks and double spaces where a pattern has a plain space."""
    for text in ["The Orchard Hall is near Westbury.", "The Orchard\nHall is near Westbury.", "The Orchard  Hall garden"]:
        assert found(text) == ["Orchard Hall"], repr(text)


def test_offsets_and_snippet_are_the_original_text():
    text = "Intro  text,\n\nthen the Orchard Hall."
    h = brand_mentions(text, BRANDS)[0]
    assert text[h["first_char"]:].startswith("Orchard Hall")
    assert "Orchard Hall" in h["snippet"]


def test_names_own_brand_ignores_odd_whitespace():
    patterns = config_files.read_brands_file()["Orchard Hall"][1]
    assert config_tables.names_own_brand("Is the Orchard Hall worth it?", patterns)
