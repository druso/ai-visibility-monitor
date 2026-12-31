"""The design system of the web app (docs/design.md): the components and the design pages written from them by
tools/design_system.py."""
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "tools"))
import design_system  # noqa: E402

from web import app  # noqa: E402

TEMPLATES = design_system.COMPONENTS.parent
NAMES = sorted(p.name for p in design_system.COMPONENTS.iterdir() if p.is_dir())


def stylesheet(name):
    path = design_system.COMPONENTS / name / f"{name}.css"
    return re.sub(r"/\*.*?\*/", "", path.read_text(), flags=re.S) if path.exists() else ""


def typed(path):
    """The classes a template writes itself in `class="…"`, those an expression gives left out."""
    text = re.sub(r"\{#.*?#\}|\{%.*?%\}", " ", path.read_text(), flags=re.S)
    return {name for value in re.findall(r'class="([^"]*)"', text)
            for name in re.sub(r"\S*\{\{.*?\}\}\S*", " ", value).split()}


@pytest.fixture(scope="module")
def components():
    return {c.name: c for c in design_system.components()}


@pytest.mark.parametrize("name", NAMES)
def test_a_component_says_what_it_is_and_shows_it(components, name):
    files = {p.name for p in (design_system.COMPONENTS / name).iterdir()}
    assert {f"{name}.html", "examples.html"} <= files <= {f"{name}.html", f"{name}.css", "examples.html"}
    found = components[name]
    assert found.title and found.purpose and found.group in design_system.GROUPS and found.examples
    for label, markup in found.examples:
        assert label and "<" in markup, label


def test_a_components_markup_is_typed_only_in_its_component():
    """A component's classes: those it writes and its own stylesheet styles, but those of the base stylesheet."""
    base = set(re.findall(r"\.([a-zA-Z][\w-]*)", (design_system.COMPONENTS.parent.parent / "static" / "style.css").read_text()))
    own = {name: typed(design_system.COMPONENTS / name / f"{name}.html")
           & set(re.findall(r"\.([a-zA-Z][\w-]*)", stylesheet(name))) - base for name in NAMES}
    found = [(str(path.relative_to(TEMPLATES)), cls) for path in TEMPLATES.rglob("*.html") if path.name != "examples.html"
             for cls in typed(path) for name, classes in own.items()
             if cls in classes and path != design_system.COMPONENTS / name / f"{name}.html"]
    assert not found, "call the component's macro (docs/design.md)"


@pytest.mark.parametrize("name", NAMES)
def test_a_component_stands_on_components_and_tokens(name):
    html = (design_system.COMPONENTS / name / f"{name}.html").read_text()
    for target in re.findall(r'\{%-? (?:from|import|include|extends) "([^"]+)"', html):
        assert target.startswith("components/"), target
    assert not re.search(r":[^;{}]*(#[0-9a-fA-F]{3,8}\b|rgba?\(|light-dark)", stylesheet(name))
    assert stylesheet(name) in re.sub(r"/\*.*?\*/", "", app.STYLESHEET, flags=re.S)


def test_the_design_pages_are_written(tmp_path):
    """Both samples, the full one and the empty instance: every page opens, and nothing in them is left to the app."""
    out = tmp_path / "design"
    design_system.generate(out)
    assert {"index.html", "pages.html", "style.css", "design.css", "design.js"} <= {p.name for p in out.iterdir()}
    for folder in ("pages", "empty"):
        written = list((out / folder).glob("*.html"))
        assert written
        for path in written:
            page = path.read_text()
            assert '<link rel="stylesheet" href="../style.css">' in page and "Something went wrong" not in page, path.name
            assert "/static/" not in page and ("Not possible" in page) == (path.stem == "wrong-filter"), path.name
