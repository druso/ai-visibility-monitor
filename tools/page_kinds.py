"""The kinds of page of the web app and the rules of each, as data (docs/design.md). The design pages show them and
tests/test_design.py holds every page to them."""
from html.parser import HTMLParser

KINDS = {   # kind: (name, what it is, its width, its parts in order)
    "dashboard": ("Dashboard", "A dashboard.", "full width", ["state", "title", "scope", "modules", "change"]),
    "list": ("List", "Many of one thing, or a view over them.", "full width",
             ["state", "title", "tabs", "search", "scope", "notices", "count", "rows", "pager", "how_to_read", "add"]),
    "record": ("Record", "One thing.", "reading width", ["state", "back", "title", "facts", "notices", "content"]),
    "custom": ("Custom", "Signing in and out, one's own account, a message: only the shared tokens and components.",
               "reading width; sign-in its card", []),
}
SAID = {   # what each part is
    "state": "The latest-collection line.", "title": "The title, with a description where there is one.",
    "tabs": "The page's tabs, and on a section the way back and its name.", "search": "The search box.",
    "scope": "What is shown, in one line, that folds open into the filters.", "notices": "What to read before the rest.",
    "count": "How many there are, and in what order.", "rows": "The rows, or the facts.", "pager": "The other pages of rows.",
    "how_to_read": "How to read this, folded.", "add": "A form that adds one.", "modules": "The dashboard's modules.",
    "change": "How to change it.", "back": "The link back to its list.", "facts": "One line of facts.",
    "content": "Its main content, then the rest.",
}
TEMPLATES = {   # the template of a page: its kind
    "dashboard.html": "dashboard",
    **dict.fromkeys(("answers.html", "pages.html", "prompts.html", "dashboards.html", "people.html", "configuration.html",
                     "section.html", "health.html", "history.html", "logs.html"), "list"),
    **dict.fromkeys(("answer.html", "page.html", "person.html", "change.html", "log.html"), "record"),
    **dict.fromkeys(("about.html", "account.html", "connect.html", "login.html", "message.html", "onward.html",
                     "password.html"), "custom"),
}
ROUTES = {   # every address that shows a page: the templates it can answer with, besides message.html
    "/": ("dashboard.html", "about.html"), "/about": ("about.html",), "/account": ("account.html",),
    "/account/disconnect": ("account.html",), "/answers": ("answers.html",), "/answers/{answer}": ("answer.html",),
    "/configuration": ("configuration.html",), "/configuration/health": ("health.html",),
    "/configuration/history": ("history.html", "change.html"), "/configuration/logs": ("logs.html",),
    "/configuration/logs/{log}": ("log.html",), "/configuration/{section}": ("section.html",),
    "/connect": ("connect.html", "onward.html"), "/dashboards": ("dashboards.html",),
    "/dashboards/{dashboard}": ("dashboard.html",), "/login": ("login.html", "onward.html"),
    "/login/google": ("onward.html",), "/login/google/callback": ("onward.html",), "/logout": ("onward.html",),
    "/pages": ("pages.html",), "/pages/{page}": ("page.html",), "/people": ("people.html", "password.html"),
    "/people/{username}": ("person.html",), "/people/{username}/change": ("person.html",),
    "/people/{username}/remove": ("people.html", "person.html"), "/people/{username}/reset": ("password.html", "person.html"),
    "/prompts": ("prompts.html",),
}
# Which part a child of <main> is, by its tag and a class of its: the first that fits. A form that filters (GET) is
# looked into.
_NOTICES = [*(("p", c, "notices") for c in ("note", "refused", "done", "intro", "hint")), ("details", "note", "notices")]
_PARTS = {
    "dashboard": [("p", "state", "state"), ("h1", None, "title"), ("p", "description", "title"),
                  ("details", "filters", "scope"), ("p", "scope", "scope"), ("div", "board", "modules"),
                  ("p", "empty", "modules"), ("p", "how-to-change", "change")],
    "list": [("p", "state", "state"), ("h1", None, "title"), ("p", "description", "title"), ("nav", "tabs", "tabs"),
             ("p", "back", "tabs"), ("h2", "section-title", "tabs"), ("div", "search", "search"),
             ("p", "search-hint", "search"), ("details", "filters", "scope"), ("p", "scope", "scope"),
             ("p", "count-line", "count"), ("p", "order", "count"), ("p", "legend", "rows"), *_NOTICES,
             ("table", None, "rows"), ("div", "wide", "rows"), ("div", "rows", "rows"), ("dl", "facts", "rows"),
             ("p", "empty", "rows"), ("h2", None, "rows"), ("h3", None, "rows"), ("p", "pager", "pager"),
             ("details", "about", "how_to_read"), ("section", "add", "add")],
    "record": [("p", "state", "state"), ("p", "back", "back"), ("h1", None, "title"), ("p", "record-line", "facts"),
               ("p", "note", "notices"), ("p", "refused", "notices"), ("p", "done", "notices")],
}
_VOID = {"br", "hr", "img", "input", "meta", "link"}


class _Main(HTMLParser):
    """The (tag, classes) of the children of <main>, and <main>'s own classes."""

    def __init__(self):
        super().__init__()
        self.children, self.classes, self._open = [], [], None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "main":
            self.classes, self._open = (attrs.get("class") or "").split(), []
            return
        if self._open is None:
            return
        looked_into = tag == "form" and attrs.get("method") == "get"
        if all(self._open) and not looked_into:
            self.children.append((tag, (attrs.get("class") or "").split()))
        if tag not in _VOID:
            self._open.append(looked_into)

    def handle_endtag(self, tag):
        if tag == "main":
            self._open = None
        elif self._open and tag not in _VOID:
            self._open.pop()


def read(page):
    """(the classes of <main>, [(tag, classes)] of its children)."""
    found = _Main()
    found.feed(page)
    return found.classes, found.children


def parts(page, kind):
    """The part each child of <main> is, in the order they stand; None for one that is no part of this kind."""
    out = []
    for tag, classes in read(page)[1]:
        part = next((part for t, c, part in _PARTS[kind] if t == tag and (c is None or c in classes)), None)
        if part is None and kind == "record" and "facts" in out:
            part = "content"   # all that follows a record's top
        out.append(part)
    return out
