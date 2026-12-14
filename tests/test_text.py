"""Text facts (analysis/text.py) on synthetic answers (tests/fixtures/answers, written in the engines' styles) and
on edge cases. Expected values counted by hand.
Run with:  DATABASE_URL= .venv/bin/pytest"""
from pathlib import Path

import pytest

from analysis.text import FIELDS, text_facts

FIXTURES = Path(__file__).parent / "fixtures"


def facts(name):
    return text_facts((FIXTURES / "answers" / f"{name}.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name, expected", [
    # Ticket prices: 2 headings (one a question), 3 tickets of 4+4+3 items, one budget table, one link to
    # orchardhall.com, 16 amounts ($26–$45, EUR 24 (about $26) ×3, four $ ranges in the table), 2026.
    ("chatgpt_prices", dict(words=177, headings=2, question_headings=1, list_items=11, tables=1, md_links=1,
                            prices=16, max_year=2026)),
    # Replanting: bold lines are not headings; one "## …?" heading.
    ("chatgpt_planting", dict(words=149, headings=1, question_headings=1, list_items=0, tables=0, md_links=0, prices=0,
                           max_year=None)),
    # Opening hours: "### **…**" headings; times like 21:00 are not years.
    ("gemini_hours", dict(words=101, headings=2, question_headings=0, list_items=6, tables=0, md_links=0, prices=0,
                          max_year=None)),
    # AI Overview: lists only.
    ("ai_overview_lists", dict(words=102, headings=0, question_headings=0, list_items=6, tables=0, md_links=0,
                               prices=0, max_year=None)),
])
def test_answers(name, expected):
    assert facts(name) == expected


def test_empty_text():
    assert text_facts(None) == {f: 0 for f in FIELDS} | {"max_year": None}


@pytest.mark.parametrize("text, n", [
    ("From EUR 26 or 6 EUR", 2),
    ("kr. 5.990, 5990 kr and kr 600", 3),
    ("€45, £30, USD 100, 120 EUR, $1,200.50", 5),
    ("$90–$140 per adult", 2),
    ("Route 41, 3 km, 2026, Verdia 5, 40 minutes", 0),
])
def test_prices(text, n):
    assert text_facts(text)["prices"] == n


@pytest.mark.parametrize("text, year", [
    ("Best gardens in 2026, updated 2025", 2026),
    ("Opened 1999; see https://x.com/2031/guide and [the 2030 guide](https://y.eu/2032)", 2030),
    ("Open 08:00 to 20:00, from 4 EUR", None),
    ("Dated 2026-11-06", 2026),
    ("left over from a Google link: esv=f2096b3927 and id2031x", None),
    ("Opened in 2024. Best of 2025!", 2025),
])
def test_max_year_ignores_urls_times_and_amounts(text, year):
    assert text_facts(text)["max_year"] == year


def test_links_images_lists_and_rules():
    md = ("# Title\n\n![logo](https://a.eu/logo.png)\n[Official site](https://a.eu/) and [b](https://b.eu/x_(y))\n\n"
          "* * *\n\n- one\n* two\n3. three\n10) ten\n\n## Is it worth it?\n### FAQ: when to go? ###\n")
    f = text_facts(md)
    assert (f["md_links"], f["list_items"], f["headings"], f["question_headings"]) == (2, 4, 3, 2)


def test_a_table_needs_its_separator_line():
    assert text_facts("| a | b |\n|---|:---:|\n| 1 | 2 |\n\nx | y\n")["tables"] == 1
    assert text_facts("a | b\n--- | ---\n1 | 2")["tables"] == 1
    assert text_facts("| a | b |\n| 1 | 2 |")["tables"] == 0
