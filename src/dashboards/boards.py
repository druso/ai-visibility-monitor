"""A whole dashboard: its settings checked, its modules answered."""
from dataclasses import replace

from dashboards import modules
from figures import saved
from figures.fields import CannotAnswer
from questions.reply import WEB_TEXT, carries_web_text
from storage import dashboards

VIEW = (*modules.PAGE, *modules.NARROWED)


def problems(key, board):
    """What is wrong with the form of a dashboard, [] when nothing: what a module asks for is checked by asking it."""
    out = dashboards.problems(key, board)
    modules_ = board.get("modules")
    for i, module in enumerate(modules_ if isinstance(modules_, list) else [], 1):
        try:
            modules.read(module)
        except CannotAnswer as e:
            out.append(f"module {i}: {e}")
    return out


def answers(con, board, view=None, skip=()):
    """[modules.Answer] of its modules, in order, None for one of `skip`. view: the inputs of the page, by name (VIEW)."""
    view = {"weeks": board["weeks"], **{k: v for k, v in (view or {}).items() if v is not None}}
    there = saved.known(con)
    out = [None if m in skip else modules.answer(con, m, view) for m in board["modules"]]
    for a in out:
        if a and not a.problem:
            a.gone = saved.gone(a.module, there)
    return out


def short(shown, most=None):
    """What modules show, in short, for a reply: {"module_1": rows or the problem} of {1: modules.Answer}; `most` rows of
    each."""
    out, web = {}, False
    for i, found in shown.items():
        said = found.said()
        web |= said.pop(WEB_TEXT, False)
        if "rows" in said:
            out[f"module_{i}"] = replace(said["rows"], rows=said["rows"].rows[:most])
        elif found.problem:
            out[f"module_{i}"] = said
    return carries_web_text(out) if web else out


def one(con, key):
    """The dashboard of this key. Raises CannotAnswer."""
    found = dashboards.one(con, key)
    if found is None:
        raise CannotAnswer(f"no dashboard {key!r}: {', '.join(d['key'] for d in dashboards.listed(con)) or 'there is none'}")
    return found
