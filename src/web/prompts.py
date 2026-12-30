"""Prompts: each question and engine, how many answers name us now and in the window before (get_figures, visibility by
prompt and engine). A prompt is "won" or "lost" only when the figures' own test finds a change."""
import config
from figures import answers, ask, basis, definitions, stats, windows
from storage import health
from web import address, reading

NON_BRANDED, BRANDED, _ = address.KINDS
SORTS = {"number": "number", "share": "share naming us", "difference": "difference, falls first"}
WORDS = {ask.UP: "won", ask.DOWN: "lost"}


async def show(visit):
    asked = address.read(visit.request, *address.VIEW, branded=(NON_BRANDED, BRANDED), sort=tuple(SORTS))
    return await reading.show(visit, "prompts.html", read, asked)


def read(con, asked):
    common = {"asked": asked, "sorts": SORTS, "branded": asked.get("branded", NON_BRANDED), "kinds": (NON_BRANDED, BRANDED)}
    if not health.any_ended(con):
        return {**common, "f": None}
    f = reading.filters(con, asked, NON_BRANDED)
    cells = _rows(ask.figures(con, f, ["visibility"], ["prompt", "engine"]))
    first = dict(answers.first_named(con, f, ["prompt_id"]).itertuples(index=False, name=None))
    texts = {r["prompt_id"]: r for r in answers.prompts(con, f).to_dict("records")}
    rows = [{**r, "first": first.get(r["prompt"]), "number": texts[r["prompt"]]["number"], "text": texts[r["prompt"]]["text"],
             "cells": {}} for r in _rows(ask.figures(con, f, ["visibility"], ["prompt"]))]
    by_prompt = {r["prompt"]: r for r in rows}
    for c in cells:
        by_prompt[c["prompt"]]["cells"][c["engine"]] = c
    changes = windows.setup_changes(con, f, "visibility")
    return {**common, "f": f, "us": basis.us(f), "choices": reading.choices(con, f, asked),
            "rows": sorted(rows, key=_order(asked.get("sort", "number"))),
            "engines": [e for e in config.ENGINES if any(e in r["cells"] for r in rows)],
            "tested": sum(r["change"] in ask.TESTED for r in rows), "least": stats.MIN_N,
            "note": changes and definitions.setup_text(changes, "visibility").replace("**", ""),
            "definition": definitions.METRICS["visibility"]}


def _rows(found):
    """The rows of a figure as dicts, each with the difference from the window before (None: nothing before) and its
    word."""
    rows = found["rows"].to_dict("records")
    return [{**r, "difference": r["rate"] - r["prev_k"] / r["prev_n"] if r["prev_n"] else None, "word": WORDS.get(r["change"])}
            for r in rows]


def _order(sort):
    if sort == "share":
        return lambda r: (-r["rate"], r["number"])
    if sort == "difference":
        return lambda r: (r["difference"] is None, r["difference"] or 0, r["number"])
    return lambda r: r["number"]
