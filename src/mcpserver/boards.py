"""The tools for the dashboards: the list, one as it is stored, and the figures its modules show, which are the replies to
their questions; and preparing a change of one."""
from typing import Annotated

from pydantic import Field

import changes
import config
from dashboards import boards, edits, modules as modules_
from figures import inputs
from questions import scope
from questions.reply import Invalid, Link
from storage import dashboards


def get_dashboard(con, dashboard: Annotated[str | None, Field(description="its key. Default: the list of all")] = None,
                  figures: Annotated[bool, Field(description="also what each module shows, in short")] = False,
                  module: Annotated[int | None, Field(ge=1, description=(
                      "one module's figures in full, by its place in the dashboard, from 1"))] = None,
                  engines: scope.Engines = None, groups: scope.Groups = None, prompts: scope.Prompts = None,
                  weeks: Annotated[int | None, Field(ge=1, le=config.MAX_WEEKS, description=(
                      "window length in weeks. Default: the dashboard's"))] = None,
                  end: scope.End = None, provider: scope.Provider = None, perspective: scope.Perspective = None):
    if dashboard is None:
        return {"dashboards": dashboards.listed(con), "modules": {k.name: k.about for k in modules_.KINDS.values()},
                "link": Link("/dashboards"), "next": "dashboard: one with its modules"}
    board = boards.one(con, dashboard)
    view = {"weeks": weeks, "end": end, "provider": provider, "perspective": perspective, "engines": engines, "groups": groups,
            "prompts": prompts}
    link = Link(inputs.address(f"/dashboards/{dashboard}", **{**view, "weeks": weeks if weeks != board["weeks"] else None}))
    if module is not None:
        if module > len(board["modules"]):
            raise Invalid(f"no module {module}: {dashboard} has {len(board['modules'])}")
        [found] = boards.answers(con, {**board, "modules": [board["modules"][module - 1]]}, view)
        return {"dashboard": dashboard, "module": found.module, "link": link, **found.said()}
    out = {**{("dashboard" if k == "key" else k): v for k, v in board.items()}, "link": link}
    if not figures:
        return {**out, "next": "figures: what its modules show; module: one of them in full"}
    shown = dict(enumerate(boards.answers(con, board, view), 1))
    if gone := {f"module_{i}": a.gone for i, a in shown.items() if a.gone}:
        out[modules_.GONE] = gone
    out |= boards.short(shown)
    out["next"] = "module: one of them in full, with its notes"
    return out


def edit_dashboard(con, who, dashboard: Annotated[str, Field(description=(
                       "its key: one that exists, or a new one in lowercase letters, digits and -"))],
                   title: str | None = None,
                   description: Annotated[str | None, Field(description="empty: none")] = None,
                   weeks: Annotated[int | None, Field(ge=1, le=config.MAX_WEEKS, description="the window it opens on")] = None,
                   pinned: Annotated[bool | None, Field(description="in the menu; the app opens on the first pinned")] = None,
                   position: Annotated[int | None, Field(ge=0, description="its place in the menu. A new one goes last")] = None,
                   modules: Annotated[list[dict] | None, Field(description=edits.DESCRIBED)] = None,
                   copy_from: Annotated[str | None, Field(description=(
                       "take title, description, weeks and modules from another, or from one the app comes with: "
                       "starter:overview, starter:sources, starter:actions"))] = None,
                   delete: bool = False):
    after = edits.asked(con, dashboard, copy_from, delete, title=title, description=description, weeks=weeks, pinned=pinned,
                        position=position, modules=modules)
    return changes.prepare(con, edits.KIND, dashboard, after, who)
