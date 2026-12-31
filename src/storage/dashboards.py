"""The dashboards as they are stored: a row each, its modules as JSON. What a module may be is dashboards/modules.py's to
say; here they are data."""
import json
import re
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import config
from storage import db

STARTERS = Path(__file__).parent.parent / "dashboards" / "starters"   # <key>.yaml each, the form of starters()
DEFAULTS = {"description": None, "weeks": 4, "pinned": False, "position": 0}
MAX_MODULES = 12
KEY = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: Annotated[str, Field(min_length=1, max_length=80)]
    description: Annotated[str | None, Field(max_length=300)] = None
    weeks: Annotated[int, Field(ge=1, le=config.MAX_WEEKS)] = 4
    pinned: bool = False
    position: Annotated[int, Field(ge=0, le=999)] = 0
    modules: Annotated[list[dict], Field(min_length=1, max_length=MAX_MODULES)]


def problems(key, board):
    """What keeps a dashboard from being stored, [] when nothing. dashboards.boards.problems() reads its modules too."""
    out = [] if KEY.fullmatch(key) else [f"dashboard is lowercase letters, digits and -, at most 40, not {key!r}"]
    try:
        Settings.model_validate(board)
    except ValidationError as e:
        out += [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]
    return out


def starters():
    """{key: dashboard} of those the core ships, in their order."""
    found = {p.stem: DEFAULTS | yaml.safe_load(p.read_text(encoding="utf-8")) for p in STARTERS.glob("*.yaml")}
    return dict(sorted(found.items(), key=lambda x: x[1]["position"]))


def add_starters(con):
    """Writes them. The caller commits."""
    for key, dashboard in starters().items():
        put(con, key, dashboard)


def put(con, key, dashboard):
    """Writes one whole, in place of the one with this key; None deletes it. The caller commits, and logs it."""
    con.execute("DELETE FROM dashboards WHERE key = ?", (key,))
    if dashboard is not None:
        d = dashboard
        con.execute("INSERT INTO dashboards (key, title, description, weeks, pinned, position, modules) VALUES (?,?,?,?,?,?,?)",
                    (key, d["title"], d["description"], d["weeks"], int(d["pinned"]), d["position"],
                     json.dumps(d["modules"], ensure_ascii=False)))


def listed(con):
    """Every dashboard without its modules, the pinned ones first: [{key, title, description, weeks, pinned, position}]."""
    return [{**dict(r), "pinned": bool(r["pinned"])} for r in con.execute(
        "SELECT key, title, description, weeks, pinned, position FROM dashboards ORDER BY pinned DESC, position, title")]


def every(con):
    """{key: the dashboard without its key}, by key; {} in a database of an earlier schema."""
    keys = sorted(d["key"] for d in listed(con)) if db.has_table(con, "dashboards") else []
    return {key: {k: v for k, v in one(con, key).items() if k != "key"} for key in keys}


def one(con, key):
    """A dashboard with its modules, or None."""
    r = con.execute("SELECT key, title, description, weeks, pinned, position, modules FROM dashboards WHERE key = ?",
                    (key,)).fetchone()
    return r and {**dict(r), "pinned": bool(r["pinned"]), "modules": json.loads(r["modules"])}
