"""Configuration, to read: its sections with what needs attention in each (get_config), how the pipeline does (get_health),
who changed what (get_history), and for those who may configure, the output of the runs, which no tool gives. Nothing is
changed here: that is done in the settings app."""
import pandas as pd

from figures import basis, definitions, inputs, jsonify
from figures.fields import CannotAnswer
from operations import health, sections, setup, status
from storage import schedule
from web import address, reading

ROWS = 50            # a page of a list
LOG_PART = 50_000    # characters of a run's output shown at once
SHOW = ("values", "to_review")
VIEWS = {"status": "Status", "collection": "One collection", "failures": "Failed work", "analyses": "LLM analyses",
         "quality": "Data quality", "costs": "Costs"}


async def show(visit):
    address.read(visit.request)
    return await reading.show(visit, "configuration.html", read)


def read(con):
    s = status.status(con)
    return {"sections": {name: review(con)[0] for name, review in sections.REVIEW.items()}, "running": s["enabled"],
            "every": schedule.phrase(con), "next": s["next_collection"] and schedule.minute(s["next_collection"])}


# ---- One section -----------------------------------------------------------------------------------------------------

async def show_section(visit):
    section = visit.request.path_params["section"]
    if section not in sections.VALUES:
        return visit.not_found()
    asked = address.read(visit.request, "item", "from_row", show=SHOW)
    return await reading.show(visit, "section.html", read_section, asked, section)


def read_section(con, asked, section):
    item, start = asked.get("item"), asked.get("from_row", 0)
    said, found = sections.REVIEW[section](con)
    common = {"asked": asked, "section": section, "said": said, "has_list": bool(found)}
    if asked.get("show") == "to_review":
        if item:
            raise CannotAnswer("to_review is about a whole section: leave item out")
        return {**common, "values": {}, "list": None,
                "tables": {k: reading.part(v, start if k == "rows" else 0, ROWS if k == "rows" else len(v))
                           for k, v in found.items() if len(v)}}
    values = sections.values(con, section, item)
    rows = values.pop("rows", None)
    return {**common, "values": jsonify.value(values), "tables": {},
            "list": None if rows is None else reading.part(rows, start, ROWS)}


# ---- Health ----------------------------------------------------------------------------------------------------------

async def show_health(visit):
    asked = address.read(visit.request, "collection", "compare_to", "since", "from_row", view=tuple(VIEWS))
    return await reading.show(visit, "health.html", read_health, asked)


def read_health(con, asked):
    view = asked.get("view", "status")
    common = {"asked": asked, "view": view, "views": VIEWS, "dated": view in health.DATED}
    if view in ("collection", "quality") and not con.execute(
            "SELECT 1 FROM collections" + (" WHERE ended_at IS NOT NULL" if view == "quality" else "") + " LIMIT 1").fetchone():
        return {**common, "found": None}
    found = health.view(con, view, asked.get("collection"), asked.get("compare_to"), asked.get("since"))
    f, about, notes = found.pop("f", None), found.pop("rows_are", None), found.pop("notes", [])
    tables = {k: found.pop(k) for k in [k for k, v in found.items() if isinstance(v, pd.DataFrame)]}
    rows, latest = tables.pop("rows", None), tables.pop("latest_collection", None)
    return {**common, "f": f, "found": _readable(None, jsonify.value(found)), "about": about, "notes": notes,
            "latest": None if latest is None or latest.empty else jsonify.records(latest)[0],
            "tables": {k: _part(t, 0, len(t)) for k, t in tables.items()},
            "list": None if rows is None else _part(rows, asked.get("from_row", 0), ROWS)}


def _part(table, start, size):
    part = reading.part(table, start, size)
    return {**part, "rows": [_readable(None, r) for r in part["rows"]]}


def _readable(key, v):
    """A value of a health table as people read it: an engine by its name, whose a site is in words, a number rounded (a
    cost to the cent, or finer under one; a share is left for the cell to write as %)."""
    if isinstance(v, dict):
        return {k: _readable(k, x) for k, x in v.items()}
    if isinstance(v, list):
        return [_readable(key, x) for x in v]
    if key == "engine":
        return basis.ENGINE_NAMES.get(v, v)
    if key == "owner":
        return definitions.OWNERS.get(v, v)
    if not isinstance(v, float) or str(key).startswith("share") or key in ("rate", "citing_a_source"):
        return v
    if str(key).endswith(" USD"):
        return round(v, 2 if abs(v) >= 0.01 else 4)
    return int(v) if v.is_integer() else round(v, 1)


# ---- History ---------------------------------------------------------------------------------------------------------

async def show_history(visit):
    asked = address.read(visit.request, "item", "editor", "since", "change", "from_row",
                         section=(*setup.SECTIONS, setup.WORK))
    template = "history.html" if asked.get("change") is None else "change.html"
    return await reading.show(visit, template, read_history, asked)


def read_history(con, asked):
    number = asked.get("change")
    if number is not None:
        row = next((r for r in setup.history(con) if r["id"] == number), None)
        if row is None:
            return None
        before, after = setup.before_and_after(con, [number])[number]
        fields = [x for x in _side_by_side(before, after) if not (setup.empty(x[1]) and setup.empty(x[2]))]
        out = {"asked": asked, "one": row, "before": before, "after": after, "fields": fields, "changed": [], "whole": []}
        if before is None or after is None:
            return out
        differing = [x for x in fields if setup.differs(x[1], x[2])]
        # A list of titled things, such as a dashboard's modules, is said in words alone.
        return {**out, "changed": setup.what_changed(before, after), "whole": fields,
                "fields": [] if any(setup.titled(was, now) for _, was, now in differing) else differing}
    inputs.is_since(asked.get("since"))
    found = reading.part(setup.history(con, asked.get("section"), asked.get("item"), asked.get("editor"), asked.get("since")),
                         asked.get("from_row", 0), ROWS)
    values = setup.before_and_after(con, [r["id"] for r in found["rows"]])
    return {"asked": asked, "sections": (*setup.SECTIONS, setup.WORK),
            "editors": sorted({r["editor"] for r in setup.history(con)}),
            "list": {**found, "rows": [{**r, "changed": setup.what_changed(*values[r["id"]])} for r in found["rows"]]}}


def _side_by_side(before, after):
    """[(field or None, before, after)] of a change: a line per field of what is stored as a dict, else one line."""
    sides = [v for v in (before, after) if v is not None]
    if not all(isinstance(v, dict) for v in sides):
        return [(None, before, after)]
    return [(k, (before or {}).get(k), (after or {}).get(k)) for k in dict.fromkeys(k for v in sides for k in v)]


# ---- Run logs --------------------------------------------------------------------------------------------------------

async def show_logs(visit):
    return await reading.show(visit, "logs.html", read_logs, address.read(visit.request, "from_row"))


def read_logs(con, asked):
    start, total = asked.get("from_row", 0), con.execute("SELECT COUNT(*) FROM logs").fetchone()[0]
    if start and start >= total:
        raise CannotAnswer(f"from_row {start} is past the end: there are {total} runs")
    return {"asked": asked, "list": {"rows": jsonify.value(status.logs(con, ROWS, start)), "start": start, "size": ROWS,
                                     "total": total}}


async def show_log(visit):
    asked = address.read(visit.request, "from_char")
    return await reading.show(visit, "log.html", read_log, asked, address.number(visit.request.path_params["log"]))


def read_log(con, asked, number):
    row = number is not None and status.log(con, number)
    if not row:
        return None
    whole, start = row["text"] or "", asked.get("from_char", 0)
    if start and start >= len(whole):
        raise CannotAnswer(f"from_char {start} is past the end: the output has {len(whole)} characters")
    return {"asked": asked, "log": row, "text": whole[start:start + LOG_PART], "start": start, "part": LOG_PART,
            "length": len(whole)}
