"""What the light analyses count in a text (analysis/text.py), on synthetic answers (tests/fixtures/answers, written in
the engines' styles) and on edge cases. Expected values counted by hand.
Run with:  .venv/bin/pytest"""
from pathlib import Path

import pytest

from analysis.text import FIELDS, plain, text_facts

FIXTURES = Path(__file__).parent / "fixtures"


def facts(name):
    return text_facts((FIXTURES / "answers" / f"{name}.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name, words, question_headings", [
    ("chatgpt_prices", 177, 1),      # one of its two headings is a question; a table, a link
    ("chatgpt_planting", 149, 1),    # bold lines are not headings
    ("gemini_hours", 101, 0),        # "### **…**" headings
    ("ai_overview_lists", 102, 0),
])
def test_answers(name, words, question_headings):
    assert facts(name) == {"words": words, "question_headings": question_headings}


def test_empty_text():
    assert text_facts(None) == text_facts("") == dict.fromkeys(FIELDS, 0)


def test_what_is_no_word():
    md = ("# Title\n\n![logo](https://a.eu/logo.png)\n[Official site](https://a.eu/) and [b](https://b.eu/x_(y))\n\n"
          "* * *\n\n- one\n3. three\n\n| a | b |\n|---|:---:|\nhttps://x.com/2031/guide\n")
    assert plain(md).split() == ["Title", "Official", "site", "and", "b", "one", "three", "a", "b"]


def test_a_question_heading_ends_in_a_question_mark():
    md = "## Is it worth it?\n### **When to go?** ###\n## Why? Because\nWhere?\n"
    assert text_facts(md)["question_headings"] == 2
