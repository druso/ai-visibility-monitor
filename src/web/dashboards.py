"""The dashboards: the list, and one with its modules answered for the window and the filters in the address
(get_dashboard). Nothing is changed here: that is done from an assistant."""
from dashboards import boards, text
from figures import basis
from questions.reply import PROMPTS
from storage import dashboards, health
from web import about, address, draw, reading


async def home(visit):
    """The first pinned dashboard, or what the project is about when there is none."""
    return await _show(visit, visit.pinned[0]["key"]) if visit.pinned else await about.show(visit)


async def show(visit):
    address.read(visit.request)
    return await reading.show(visit, "dashboards.html", lambda con: {"boards": dashboards.listed(con)})


async def show_one(visit):
    return await _show(visit, visit.request.path_params["dashboard"])


async def _show(visit, key):
    return await reading.show(visit, "dashboard.html", read, address.read(visit.request, *boards.VIEW), key)


def read(con, asked, key):
    board = dashboards.one(con, key)
    if board is None:
        return None
    common = {"asked": asked, "board": board}
    if not health.any_ended(con):
        return {**common, "f": None}
    f = reading.filters(con, {"weeks": board["weeks"], **asked}, "non-branded")
    return {**common, "f": f, "us": basis.us(f), "choices": reading.choices(con, f, asked), "prompts_read": PROMPTS,
            "modules": [{"answer": a, "is": a.module["shows"] if not a.problem else None,
                         **({} if a.problem else draw.drawn(con, a)),
                         **({"html": text.html(a.module["text"])} if "text" in a.module else {})}
                        for a in boards.answers(con, board, asked)]}
