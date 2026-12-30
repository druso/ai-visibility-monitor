"""The pages that show the data: each reads on one connection that can only read, of the few it shares with the MCP tools
(storage/readers.py), and says above everything how fresh the data is and what is wrong with it."""
import anyio.to_thread

import config
from figures import basis, definitions, inputs, jsonify
from figures.fields import CannotAnswer
from storage import config_tables, dashboards, health, readers, retries, schedule
from web import address

WEEKS = (1, 2, 4, 8, 12)


async def show(visit, template, read, *args):
    """The page `template` with what read(con, *args) returns, a dict; None: there is no such thing."""
    def work():
        with readers.connection(visit.site.connect) as con:
            found = read(con, *args)
            return found and {**found, "state": state(con)}
    found = await anyio.to_thread.run_sync(work)
    return visit.render(template, **found) if found else visit.not_found()


async def pinned(connect):
    """The dashboards of the menu, which every page has."""
    def work():
        with readers.connection(connect) as con:
            return tuple(d for d in dashboards.listed(con) if d["pinned"])
    return await anyio.to_thread.run_sync(work)


def state(con):
    """What a reader must know before any figure: the latest collection, one under way, the engines whose sources were lost
    in their latest one, and how much work failed for good."""
    last = con.execute("SELECT MAX(due_at) FROM collections WHERE ended_at IS NOT NULL").fetchone()[0]
    return {"latest": last and schedule.shown(con)(last), "under_way": health.under_way_line(con),
            "lost": [f"{definitions.ENGINE_NAMES.get(r['engine'], r['engine'])}: {r['state']}" for r in health.alerts(con)],
            "failed": len(retries.failed(con))}


def part(rows, start, size):
    """A page of a list (dicts or a DataFrame), as plain values: what the template `table` takes."""
    if start and start >= len(rows):
        raise CannotAnswer(f"from_row {start} is past the end: there are {len(rows)} rows, counted from 0")
    shown = rows[start:start + size] if isinstance(rows, list) else rows.iloc[start:start + size]
    return {"rows": jsonify.value(shown), "start": start, "size": size, "total": len(rows)}


def ended(con):
    """Whether there is anything to show a figure of."""
    return con.execute("SELECT 1 FROM collections WHERE ended_at IS NOT NULL LIMIT 1").fetchone() is not None


def choices(con, f, asked):
    """What the filter form of a list offers beside what is chosen."""
    options, default = basis.perspective_options(con)
    every = schedule.rhythm(con).every
    prompts = con.execute("SELECT number, text FROM prompts ORDER BY number").fetchall()
    return {
        "weeks": sorted({w for w in WEEKS if w * 7 >= every / schedule.DAY} | {f.weeks}),
        "providers": [r[0] for r in con.execute("SELECT DISTINCT provider FROM collections WHERE ended_at IS NOT NULL "
                                                "ORDER BY provider")],
        "perspectives": [o or basis.US for o in options], "default_perspective": default or basis.US,
        "engines": config.ENGINES,
        "groups": [tuple(r) for r in con.execute("SELECT group_code, MIN(group_name) FROM prompts GROUP BY group_code "
                                                 "ORDER BY group_code")],
        "prompts": [tuple(r) for r in prompts], "brands": [*([] if f.perspective else [basis.US]),
                                                           *config_tables.brand_names(con)]}


def filters(con, asked, branded):
    """The Filters asked for, `branded` when the address doesn't say."""
    return inputs.filters(con, **{"branded": branded, **address.view(asked)})
