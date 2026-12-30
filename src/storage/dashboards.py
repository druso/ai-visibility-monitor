"""The dashboards as they are stored: a row each, its modules as JSON. What a module may be is dashboards/modules.py's to
say; here they are data."""
import json
from pathlib import Path

import yaml

STARTERS = Path(__file__).parent.parent / "dashboards" / "starters"   # <key>.yaml each, the form of starters()
DEFAULTS = {"description": None, "weeks": 4, "pinned": False, "position": 0}


def starters():
    """{key: dashboard} of those the core ships, in their order."""
    found = {p.stem: DEFAULTS | yaml.safe_load(p.read_text(encoding="utf-8")) for p in STARTERS.glob("*.yaml")}
    return dict(sorted(found.items(), key=lambda x: x[1]["position"]))


def add_starters(con):
    """Writes them. The caller commits."""
    con.executemany("INSERT INTO dashboards (key, title, description, weeks, pinned, position, modules) VALUES (?,?,?,?,?,?,?)",
                    [(key, d["title"], d["description"], d["weeks"], int(d["pinned"]), d["position"],
                      json.dumps(d["modules"], ensure_ascii=False)) for key, d in starters().items()])


def listed(con):
    """Every dashboard without its modules, the pinned ones first: [{key, title, description, weeks, pinned, position}]."""
    return [{**dict(r), "pinned": bool(r["pinned"])} for r in con.execute(
        "SELECT key, title, description, weeks, pinned, position FROM dashboards ORDER BY pinned DESC, position, title")]


def one(con, key):
    """A dashboard with its modules, or None."""
    r = con.execute("SELECT key, title, description, weeks, pinned, position, modules FROM dashboards WHERE key = ?",
                    (key,)).fetchone()
    return r and {**dict(r), "pinned": bool(r["pinned"]), "modules": json.loads(r["modules"])}
