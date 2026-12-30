"""A whole dashboard: its settings checked, its modules answered."""
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from dashboards import modules
from figures.fields import CannotAnswer
from figures.inputs import MAX_WEEKS
from storage import dashboards

MAX_MODULES = 12
KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
VIEW = (*modules.PAGE, *modules.NARROWED)


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: Annotated[str, Field(min_length=1, max_length=80)]
    description: Annotated[str | None, Field(max_length=300)] = None
    weeks: Annotated[int, Field(ge=1, le=MAX_WEEKS)] = 4
    pinned: bool = False
    position: Annotated[int, Field(ge=0, le=999)] = 0
    modules: Annotated[list[dict], Field(min_length=1, max_length=MAX_MODULES)]


def problems(key, board):
    """What is wrong with the form of a dashboard, [] when nothing: what a module asks for is checked by asking it."""
    out = [] if KEY.fullmatch(key) else [f"dashboard is lowercase letters, digits and -, at most 40, not {key!r}"]
    try:
        Settings.model_validate(board)
    except ValidationError as e:
        out += [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]
    for i, module in enumerate(board.get("modules") or [], 1):
        try:
            modules.read(module)
        except CannotAnswer as e:
            out.append(f"module {i}: {e}")
    return out


def answers(con, board, view=None):
    """[modules.Answer] of its modules, in order. view: the inputs of the page, by name (VIEW)."""
    view = {"weeks": board["weeks"], **{k: v for k, v in (view or {}).items() if v is not None}}
    return [modules.answer(con, m, view) for m in board["modules"]]


def one(con, key):
    """The dashboard of this key. Raises CannotAnswer."""
    found = dashboards.one(con, key)
    if found is None:
        raise CannotAnswer(f"no dashboard {key!r}: {', '.join(d['key'] for d in dashboards.listed(con)) or 'there is none'}")
    return found
