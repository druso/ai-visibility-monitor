"""The kinds of module (KINDS). A module is a question of questions/ saved with its inputs, and a way to draw the answer: it
names metrics and analysis fields, never SQL, HTML or code. As stored, and as an assistant writes it:

    {"shows": "breakdown", "title": "Who is named where", "measures": ["visibility"], "by": ["engine"]}

A new kind is a Kind here, its drawing in web/draw.py and its template web/templates/modules/<name>.html; a test asks for
all three. Its inputs are those of the question, under the same names and with the same checks, less what the kind settles
itself. The window and the perspective are never a module's: they are the page's (PAGE)."""
import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, ValidationError, create_model

from dashboards import text
from figures import ask, basis, definitions, fields, inputs, jsonify, metrics, windows
from figures.fields import CannotAnswer
from questions import content, findings, scope
from questions.reply import Invalid, carries_web_text
from storage import config_tables

PAGE = ("weeks", "end", "provider", "perspective")
NARROWED = ("engines", "groups", "prompts")   # a module's own and the page's hold together
MAX_LINES = 6
GONE = "no_longer_there"   # in a reply: what a module names that the configuration doesn't have any more
EVERY_ROW = 500       # of a chart: it is drawn whole or refused

COMMON = {
    "shows": (str, ...),
    "title": (Annotated[str, Field(min_length=1, max_length=120)], ...),
    "note": (Annotated[str | None, Field(max_length=300, description="one line under the title")], None),
    "width": (Annotated[Literal["full", "half"], Field(description="of the page")], "full"),
}
ONE_MEASURE = (Annotated[list[str], Field(min_length=1, max_length=1, description="one metric or analysis field")], ...)


@dataclass(frozen=True)
class Kind:
    name: str
    about: str                       # one line, for whoever builds a dashboard
    asks: Callable | None = None     # the question; None: it asks nothing
    settled: dict = field(default_factory=dict)   # inputs of the question that the kind sets itself
    without: tuple = ()              # ... and those it doesn't take
    own: dict = field(default_factory=dict)       # its own inputs, or narrower than the question's: {name: (type, default)}
    prepare: Callable | None = None  # (con, filters, given) -> given, before asking
    after: Callable | None = None    # (con, filters, given, found) -> found; CannotAnswer when it can't be drawn

    def inputs(self):
        """{name: (type, default)} of what a module of this kind can be given."""
        out = {}
        if self.asks:
            taken = {"con", *PAGE, *self.settled, *self.without}
            out = {n: (p.annotation, ... if p.default is p.empty else p.default)
                   for n, p in inspect.signature(self.asks).parameters.items() if n not in taken}
        return {**out, **self.own}


@dataclass
class Answer:
    """What a module shows on a page: `found`, the reply to its question, or `problem`, why there is none."""
    module: dict
    found: dict | None = None
    problem: str | None = None
    asked: dict = field(default_factory=dict)       # the inputs its question was given, the page's among them
    explained: list = field(default_factory=list)   # [(name, text)]: what its measures mean
    gone: list = field(default_factory=list)        # what it names that isn't in the configuration any more (figures/saved.py)

    def said(self):
        """As a reply gives it."""
        return {"problem": self.problem} if self.problem else {**({GONE: self.gone} if self.gone else {}),
                                                                         **(self.found or {})}


# ---- What the kinds add to their question ------------------------------------------------------------------------------

def _one_figure(con, f, given, found):
    if found["rows"].total > 1:
        raise CannotAnswer(f"a figure is one number, and this gives {found['rows'].total}: name one value, "
                           "<analysis>.<field>=<value>, or show a distribution")
    return found


def _by_week(con, f, given):
    top, by = given.pop("top", None), given.get("by") or []
    if "week" in by:
        raise CannotAnswer("a trend is by week already: `by` is what else to split it by")
    if top is not None:
        fn = metrics.METRICS.get(given["measures"][0])
        if fn is None or fn.unit != metrics.BRAND or by or given.get("brand"):
            raise CannotAnswer("top is for a metric of brands (visibility, first_mention, share_of_voice), without `by` or "
                               "`brand`")
        given["brand"], by = [basis.us(f), *metrics.top_competitors(con, f, top)], ["brand"]
    return {**given, "by": ["week", *by]}


def _with_notes(con, f, given, found):
    """The lines a chart can hold, and the notes that concern its engines and analysis."""
    if (n := len({findings.named(r, but=("week",)) for r in found["rows"].rows})) > MAX_LINES:
        raise CannotAnswer(f"{n} lines, and a trend holds {MAX_LINES}: keep some with the filters, or take a breakdown")
    notes = jsonify.value(windows.annotations(con, end=f.window.end))
    analysis = given["measures"][0].split(".")[0]
    found["marks"] = [{"date": n["date"], "text": n["text"]} for n in notes
                      if (n["engine"] is None or not f.engines or n["engine"] in f.engines)
                      and (n["kind"] == "note" or n["text"].startswith(f"analysis {analysis} "))]
    return found


def _measures_or_splits(con, f, given):
    if len(given["measures"]) > 1 and len(given["by"]) > 1:
        raise CannotAnswer("several measures take one split: their columns are the measures")
    return given


def _every_value(con, f, given):
    asked = given["measures"][0]
    if asked in metrics.METRICS or fields.ask(con, asked).op:
        raise CannotAnswer("a distribution is of an analysis field with all its values: <analysis>.<field>")
    return given


_figures = findings.get_figures
KINDS = {k.name: k for k in (
    Kind("figure", "one figure, with its range and its change", _figures,
         without=("by", "sort", "limit", "from_row", "compare"),
         own={"measures": ONE_MEASURE}, after=_one_figure),
    Kind("trend", "one measure over time, as lines", _figures, {"compare": False, "limit": EVERY_ROW},
         ("sort", "from_row", "about"),
         {"measures": ONE_MEASURE,
          "by": (Annotated[list[str] | None, Field(max_length=1, description="one more split, a line for each")], None),
          "top": (Annotated[int | None, Field(ge=1, le=MAX_LINES - 1, description=(
              "of a brand metric: us and this many competitors, those named most"))], None)},
         _by_week, _with_notes),
    Kind("breakdown", "one measure by one or two splits, or several measures by one", _figures, without=("from_row",),
         own={"by": (Annotated[list[str], Field(min_length=1, max_length=2, description="as in get_figures")], ...)},
         prepare=_measures_or_splits),
    Kind("distribution", "the share of every value of an analysis field", _figures,
         {"compare": False, "limit": EVERY_ROW}, ("sort", "from_row"),
         {"measures": ONE_MEASURE,
          "by": (Annotated[list[str] | None, Field(max_length=1, description="one split, a bar for each")], None)}, _every_value),
    Kind("answers", "a list of answers, with what an analysis found in them and its quotes", content.find_answers,
         without=("from_row",), own={"limit": (Annotated[int, Field(ge=1, le=20)], 5)},
         after=lambda con, f, given, found: carries_web_text(found)),
    Kind("sources", "a list of the sites or pages cited, whose they are, or which name competitors and not us",
         findings.get_sources, without=("from_row",)),
    Kind("actions", "what to do next, with the evidence", findings.get_actions, without=("from_row",)),
    Kind("text", "a note of yours", own={"text": (Annotated[str, Field(min_length=1, max_length=4000, description=(
        "Markdown; links only to pages of this app"))], ...)}),
)}


# ---- One module --------------------------------------------------------------------------------------------------------

def _form(kind):
    return create_model(kind.name, __config__=ConfigDict(extra="forbid"), **COMMON, **kind.inputs())


FORMS = {name: _form(kind) for name, kind in KINDS.items()}


def described():
    """What each kind takes, for whoever writes a module: its question's inputs by name, and what it says of its own."""
    lines = []
    for name, kind in KINDS.items():
        fields = {n: f for n, f in FORMS[name].model_fields.items() if n not in COMMON}
        own = [f"{n}: {fields[n].description}" for n in kind.own if fields[n].description]
        lines.append(f"- {name}: {kind.about}" + (f"; as {kind.asks.__name__}" if kind.asks else "") + ". Takes "
                     + ", ".join(n + ("*" if f.is_required() else "") for n, f in fields.items())
                     + (f" ({'; '.join(own)})" if own else ""))
    return ("the whole list, in order: one left out is removed. Each is {shows, title, note, width: full or half, and what its "
            "kind takes, under the names and with the values of the tool it asks as} (* needed; the window and the perspective "
            "are the page's):\n" + "\n".join(lines))


def read(module):
    """The module with only what it was given, checked for its form. Raises CannotAnswer: which setting is wrong, and what
    it takes."""
    shows = module.get("shows") if isinstance(module, dict) else None
    if shows not in KINDS:
        raise CannotAnswer(f"shows is one of {', '.join(KINDS)}, not {shows!r}")
    try:
        given = FORMS[shows].model_validate(module).model_dump(exclude_unset=True)
    except ValidationError as e:
        said = [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]
        if any(x["type"] == "extra_forbidden" for x in e.errors()):
            said.append(f"a {shows} takes {', '.join(FORMS[shows].model_fields)}")
        raise CannotAnswer("; ".join(said)) from None
    if wrong := shows == "text" and text.problem(given["text"]):
        raise CannotAnswer(f"text {wrong}")
    return given


def answer(con, module, view):
    """The Answer of a module on a page with these inputs (`view`: PAGE and NARROWED). What can't be answered is said in
    its place, so that the rest of the page still shows."""
    try:
        given = read(module)
        kind = KINDS[given["shows"]]
        asked = {k: v for k, v in given.items() if k not in COMMON}
        if kind.asks is None:
            return Answer(given)
        asked |= {k: v for k, v in view.items() if k in PAGE and v is not None} | _narrowed(asked, view)
        f = inputs.filters(con, **{k: v for k, v in asked.items() if k in (*PAGE, *NARROWED)})
        asked = {**(kind.prepare(con, f, asked) if kind.prepare else asked), **kind.settled}
        found = kind.asks(con, **asked)
        found.pop("guide", None)   # the line to an assistant about advice: no part of what a module shows
        return Answer(given, kind.after(con, f, asked, found) if kind.after else found,
                      asked=asked, explained=_explained(con, asked.get("measures") or []))
    except (CannotAnswer, Invalid) as e:
        return Answer(module, problem=str(e))


def _narrowed(asked, view):
    out = {}
    for name in NARROWED:
        own, page = asked.get(name), view.get(name)
        if own and page and not (both := [x for x in own if x in page]):
            raise CannotAnswer(f"Nothing to show with these filters: this module reads only {name} {', '.join(map(str, own))}.")
        if own or page:
            out[name] = both if own and page else own or page
    return out


def unread(con, answer):
    """ask.unread() of the analyses that an answered module names, for its window and filters: why it may have nothing to
    show."""
    asked, takes = answer.asked, inspect.signature(KINDS[answer.module["shows"]].asks).parameters
    names = dict.fromkeys(n.split(".")[0] for k in ("measures", "by", "fields", "columns") for n in asked.get(k) or [] if "." in n)
    if not names:
        return {}
    given = {k: v for k, v in asked.items() if k in inspect.signature(inputs.filters).parameters}
    if "branded" in takes:
        given.setdefault("branded", takes["branded"].default)
    return ask.unread(con, inputs.filters(con, **given), names, asked.get("about") or "answers")


def _explained(con, measures):
    out = []
    for m in measures:
        if m in metrics.METRICS:
            d = definitions.METRICS[m]
            out.append((d.name, d.full))
            continue
        found = fields.find(con, m.split("=")[0].rstrip("<>"))
        said = config_tables.checked_setting(con, f"explain.{found.analysis}") or {}
        e = said.get(found.name) or said.get(found.name.split(".")[0]) or {}
        if e.get("text"):
            out.append((found.name.replace("_", " "), e["text"]))
    return out
