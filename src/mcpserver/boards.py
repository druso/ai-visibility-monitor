"""The tool for the dashboards: the list, one as it is stored, and the figures its modules show, which are the replies to
their questions."""
from typing import Annotated

from pydantic import Field

from dashboards import boards, modules
from figures import inputs
from questions import scope
from questions.reply import WEB_TEXT, Invalid, Link, carries_web_text
from storage import dashboards


def get_dashboard(con, dashboard: Annotated[str | None, Field(description="its key. Default: the list of all")] = None,
                  figures: Annotated[bool, Field(description="also what each module shows, in short")] = False,
                  module: Annotated[int | None, Field(ge=1, description=(
                      "one module's figures in full, by its place in the dashboard, from 1"))] = None,
                  engines: scope.Engines = None, groups: scope.Groups = None, prompts: scope.Prompts = None,
                  weeks: Annotated[int | None, Field(ge=1, le=inputs.MAX_WEEKS, description=(
                      "window length in weeks. Default: the dashboard's"))] = None,
                  end: scope.End = None, provider: scope.Provider = None, perspective: scope.Perspective = None):
    if dashboard is None:
        return {"dashboards": dashboards.listed(con), "modules": {k.name: k.about for k in modules.KINDS.values()},
                "link": Link("/dashboards"), "next": "dashboard: one with its modules"}
    board = boards.one(con, dashboard)
    view = {"weeks": weeks, "end": end, "provider": provider, "perspective": perspective, "engines": engines, "groups": groups,
            "prompts": prompts}
    link = Link(inputs.address(f"/dashboards/{dashboard}", **{**view, "weeks": weeks if weeks != board["weeks"] else None}))
    if module is not None:
        if module > len(board["modules"]):
            raise Invalid(f"no module {module}: {dashboard} has {len(board['modules'])}")
        [found] = boards.answers(con, {**board, "modules": [board["modules"][module - 1]]}, view)
        return {"dashboard": dashboard, "module": found.module, "link": link, **_said(found)}
    out = {**{("dashboard" if k == "key" else k): v for k, v in board.items()}, "link": link}
    if not figures:
        return {**out, "next": "figures: what its modules show; module: one of them in full"}
    web = False
    for i, found in enumerate(boards.answers(con, board, view), 1):
        said = _said(found)
        web |= said.pop(WEB_TEXT, False)
        if "rows" in said:
            out[f"module_{i}"] = said["rows"]
        elif found.problem:
            out[f"module_{i}"] = said
    out["next"] = "module: one of them in full, with its notes"
    return carries_web_text(out) if web else out


def _said(found):
    return {"problem": found.problem} if found.problem else found.found or {}
