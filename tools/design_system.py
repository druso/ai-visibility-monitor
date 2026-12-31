"""The design pages, in design/ (git-ignored): the components (src/web/templates/components/) shown live with their
examples, the rules of each kind of page (page_kinds.py), and every page of the app with sample content
(design_samples.py), by kind, at desktop and phone width, light and dark.

    .venv/bin/python tools/design_system.py

They open from disk: design/index.html. They use the app's own templates and stylesheet; design.css and design.js, their
own layout and theme switch, are never served by the app. What a component is: docs/design.md."""
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from html import escape
from pathlib import Path

import design_samples   # first: it puts src/ and tests/ on the path, on the test configuration
import page_kinds
import pytest

from web import address, app, charts, text

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
COMPONENTS = ROOT / "src" / "web" / "templates" / "components"
GROUPS = ("Page", "Lists", "Facts and words", "Figures", "Forms")
VIEWER = "pages.html"
RULES = "page-rules.html"


@dataclass(frozen=True)
class Component:
    name: str
    title: str
    group: str
    purpose: str
    examples: list   # [(what it shows, its markup)]


def samples():
    """What the examples are given beside the components."""
    weeks = [f"2026-09-{d:02}" for d in (7, 14, 21, 28)] + ["2026-10-05", "2026-10-12"]
    names = ["Orchard Hall", "Rosewood Gardens", "Hidden Garden", "Ashby Botanic Park", "Cliffside", "Timber Maze"]
    lines = [{"name": name, "us": i == 0, "points": [(w, (.6 - .08 * i) + .02 * ((n + i) % 3)) for n, w in enumerate(weeks)]}
             for i, name in enumerate(names)]
    return {"asked": address.Asked("/answers", {"engines": ["chatgpt"], "prompts": [1]}),
            "formatted": text.markdown("## Gardens\n\n**Orchard Hall** is the largest, [open daily](https://orchardhall.com).",
                                       [{"name": "Orchard Hall", "patterns": ["orchard hall"], "is": "us"}]),
            "six_lines": charts.lines(lines, [{"date": "2026-09-21", "text": "The gate was repainted."}]),
            "six_table": {"head": names, "rows": [(w, [dict(line["points"])[w] for line in lines]) for w in weeks]},
            "one_line": charts.lines(lines[:1]),
            "one_table": {"head": names[:1], "rows": [(w, [dict(lines[0]["points"])[w]]) for w in weeks]}}


def components():
    """Every component, by name."""
    out = []
    for folder in sorted(p for p in COMPONENTS.iterdir() if p.is_dir()):
        said = app._templates.get_template(f"components/{folder.name}/examples.html").make_module(samples())
        out.append(Component(folder.name, said.title, said.group, said.purpose,
                             [(label, str(markup)) for label, markup in said.examples]))
    return out


def _document(title, body, up=""):
    return (f'<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{escape(title)} · design</title>\n'
            f'<link rel="stylesheet" href="{up}style.css">\n<link rel="stylesheet" href="{up}design.css">\n'
            f'<script src="{up}design.js"></script>\n</head>\n<body>\n<div class="ds">\n{body}\n</div>\n</body>\n</html>\n')


def _bar(title):
    themes = "".join(f'<a href="#{t}">{said}</a>' for t, said in (("", "Device"), ("light", "Light"), ("dark", "Dark")))
    return (f'<div class="ds-bar"><a data-page="index.html" href="index.html">All</a> {themes}</div>\n'
            f'<h1>{escape(title)}</h1>')


def _slug(group):
    return group.lower().replace(" ", "-") + ".html"


def _group(name, found):
    parts = [_bar(name)]
    for c in found:
        parts.append(f'<h2 id="{c.name}">{escape(c.title)}</h2>\n<p>{escape(c.purpose)} <small>components/{c.name}/</small></p>')
        parts += [f'<h3>{escape(label)}</h3>\n<div class="ds-example">{markup}</div>' for label, markup in c.examples]
    return _document(name, "\n".join(parts))


def _index(found):
    parts = [_bar("Design system"), f'<p><a data-page="{RULES}" href="{RULES}">The kinds of page</a> and their rules</p>\n'
             f'<p><a data-page="{VIEWER}" href="{VIEWER}">Every page</a>, with sample content</p>']
    for group in GROUPS:
        rows = "".join(f'<li><a data-page="{_slug(group)}#{c.name}" href="{_slug(group)}#{c.name}">{escape(c.title)}</a>: '
                       f"{escape(c.purpose)}</li>" for c in found if c.group == group)
        parts.append(f'<h2><a data-page="{_slug(group)}" href="{_slug(group)}">{group}</a></h2>\n<ul>{rows}</ul>')
    return _document("Index", "\n".join(parts))


def _rules():
    parts = [_bar("Kinds of page"), "<p>Every page is of one kind. A part that isn't needed is left out, never moved.</p>"]
    for kind, (name, what, width, order) in page_kinds.KINDS.items():
        rows = "".join(f"<li><strong>{part.replace('_', ' ')}</strong>: {escape(page_kinds.SAID[part])}</li>" for part in order)
        templates = ", ".join(t for t, k in page_kinds.TEMPLATES.items() if k == kind)
        parts.append(f'<h2 id="{kind}">{name}</h2>\n<p>{escape(what)} Width: {width}.</p>\n'
                     + (f"<ol>{rows}</ol>\n" if rows else "")
                     + f'<p><small>{templates}</small> · <a data-page="{VIEWER}#{kind}" href="{VIEWER}#{kind}">See them</a></p>')
    return _document("Kinds of page", "\n".join(parts))


def _sample_pages(out):
    """Writes the app's pages with sample content into out/pages/ and out/empty/. Returns [(folder, name, address,
    kind)]."""
    written, used = [], []
    render = app.Visit.render
    for folder, empty in (("pages", False), ("empty", True)):
        (out / folder).mkdir()
        with tempfile.TemporaryDirectory() as tmp, design_samples.instance(tmp, empty) as (get, paths), \
                pytest.MonkeyPatch.context() as mp:
            mp.setattr(app.Visit, "render", lambda visit, template, *a, **k: used.append(template)
                       or render(visit, template, *a, **k))
            for name, path in paths.items():
                page = get(path, signed=name != "login").text
                page = page.replace('<link rel="stylesheet" href="/static/style.css">',
                                    '<link rel="stylesheet" href="../style.css">\n<script src="../design.js"></script>')
                (out / folder / f"{name}.html").write_text(page, encoding="utf-8")
                written.append((folder, name, path, page_kinds.TEMPLATES[used[-1]]))
    return written


def _viewer(written):
    parts = [_bar("Every page")]
    for kind, (title, *_) in page_kinds.KINDS.items():
        parts.append(f'<h2 id="{kind}">{title}</h2>')
        for folder, name, path, found in written:
            if found != kind:
                continue
            src = f"{folder}/{name}.html"
            frames = "".join(f'<figure class="ds-{width}"><iframe data-src="{src}" title="{name}, {width}" loading="lazy">'
                             "</iframe></figure>" for width in ("desktop", "phone"))
            label = f"{name}{' (empty instance)' if folder == 'empty' else ''}"
            parts.append(f'<h3 id="{folder}-{name}"><a data-page="{src}" href="{src}">{label}</a></h3>\n'
                         f"<p><code>{escape(path)}</code></p>\n<div class=\"ds-frames\">{frames}</div>")
    return _document("Every page", "\n".join(parts))


def generate(out):
    """Writes the design pages into the folder `out`, replacing what was there."""
    found = components()
    if unknown := {c.group for c in found} - set(GROUPS):
        raise ValueError(f"no such group: {', '.join(unknown)}")
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    (out / "style.css").write_text(app.STYLESHEET, encoding="utf-8")
    for name in ("design.css", "design.js"):
        shutil.copy(TOOLS / name, out / name)
    for group in GROUPS:
        (out / _slug(group)).write_text(_group(group, [c for c in found if c.group == group]), encoding="utf-8")
    (out / "index.html").write_text(_index(found), encoding="utf-8")
    (out / RULES).write_text(_rules(), encoding="utf-8")
    (out / VIEWER).write_text(_viewer(_sample_pages(out)), encoding="utf-8")


if __name__ == "__main__":
    generate(ROOT / "design")
    print(f"Written: {ROOT / 'design' / 'index.html'}")
