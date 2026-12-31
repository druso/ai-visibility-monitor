"""The design pages, in design/ (git-ignored): the components (src/web/templates/components/) shown live with their
examples, and every page of the app with sample content (design_samples.py), at desktop and phone width, light and dark.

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

from web import address, app, charts, text

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
COMPONENTS = ROOT / "src" / "web" / "templates" / "components"
GROUPS = ("Page", "Lists", "Facts and words", "Figures", "Forms")
VIEWER = "pages.html"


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
            "six_table": {"head": names, "rows": [(w, [dict(line["points"])[w] for line in lines]) for w in weeks]}}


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
    parts = [_bar("Design system"), f'<p><a data-page="{VIEWER}" href="{VIEWER}">Every page</a>, with sample content</p>']
    for group in GROUPS:
        rows = "".join(f'<li><a data-page="{_slug(group)}#{c.name}" href="{_slug(group)}#{c.name}">{escape(c.title)}</a>: '
                       f"{escape(c.purpose)}</li>" for c in found if c.group == group)
        parts.append(f'<h2><a data-page="{_slug(group)}" href="{_slug(group)}">{group}</a></h2>\n<ul>{rows}</ul>')
    return _document("Index", "\n".join(parts))


def _sample_pages(out):
    """Writes the app's pages with sample content into out/pages/ and out/empty/. Returns [(folder, name, address)]."""
    written = []
    for folder, empty in (("pages", False), ("empty", True)):
        (out / folder).mkdir()
        with tempfile.TemporaryDirectory() as tmp, design_samples.instance(tmp, empty) as (get, paths):
            for name, path in paths.items():
                page = get(path, signed=name != "login").text
                page = page.replace('<link rel="stylesheet" href="/static/style.css">',
                                    '<link rel="stylesheet" href="../style.css">\n<script src="../design.js"></script>')
                (out / folder / f"{name}.html").write_text(page, encoding="utf-8")
                written.append((folder, name, path))
    return written


def _viewer(written):
    parts = [_bar("Every page")]
    for folder, name, path in written:
        src = f"{folder}/{name}.html"
        frames = "".join(f'<figure class="ds-{width}"><iframe data-src="{src}" title="{name}, {width}" loading="lazy"></iframe>'
                         "</figure>" for width in ("desktop", "phone"))
        label = f"{name}{' (empty instance)' if folder == 'empty' else ''}"
        parts.append(f'<h2 id="{folder}-{name}"><a data-page="{src}" href="{src}">{label}</a></h2>\n'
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
    (out / VIEWER).write_text(_viewer(_sample_pages(out)), encoding="utf-8")


if __name__ == "__main__":
    generate(ROOT / "design")
    print(f"Written: {ROOT / 'design' / 'index.html'}")
