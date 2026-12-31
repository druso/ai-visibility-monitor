"""Changing a dashboard: what is asked, turned into the whole dashboard it would become (asked()), and the Kind that
changes.py prepares, applies and undoes."""
from changes import Kind, Refused
from dashboards import boards, modules
from figures import basis, metrics
from questions.reply import Rows
from storage import dashboards, health

STARTER = "starter:"
PREVIEWED = 6   # rows of each module: enough to see that it asks the right thing
NEW = {k: v for k, v in dashboards.DEFAULTS.items() if k != "position"}


def read(con, key):
    """The dashboard without its key, or None."""
    return dashboards.every(con).get(key)


def asked(con, key, copy_from=None, delete=False, **given):
    """What the dashboard would become, None when deleted. given: the settings to change, None for those to leave as
    they are, "" for no description."""
    now, given = read(con, key), {k: v for k, v in given.items() if v is not None}
    if delete:
        if now is None:
            raise Refused(f"no dashboard {key!r} to delete: get_dashboard lists them")
        if given or copy_from:
            raise Refused("delete goes alone: leave the other settings out")
        return None
    after = now or {**NEW, "position": max((d["position"] for d in dashboards.listed(con)), default=0) + 1}
    if copy_from:
        after = after | {k: v for k, v in _source(con, copy_from).items() if k not in ("pinned", "position")}
    if not after.get("modules") and not given.get("modules"):
        raise Refused(f"no dashboard {key!r}: a new one needs a title and modules, or copy_from")
    if "description" in given:
        given["description"] = given["description"] or None
    return after | given


def _source(con, name):
    if name.startswith(STARTER):
        known = {STARTER + k: d for k, d in dashboards.starters().items()}
        if name not in known:
            raise Refused(f"no {name}: {', '.join(known)}")
        return known[name]
    return {k: v for k, v in boards.one(con, name).items() if k != "key"}


def preview(con, key, before, after, check):
    """What the modules that are new or changed would show, and what to be careful about. With check, raises for a
    dashboard that isn't one, or a module of those that can't be answered."""
    careful = _opening(con, key, after)
    if after is None:
        return {"be_careful": careful} if careful else {}
    if check and (wrong := boards.problems(key, after)):
        raise Refused("; ".join(wrong))
    if not health.any_ended(con):
        return {"be_careful": [*careful, "No collection has ended yet: only the form was checked, not that every metric, field "
                                         "and filter exists."]}
    same = [] if before is None or before["weeks"] != after["weeks"] else before["modules"]
    shown = {i: a for i, (m, a) in enumerate(zip(after["modules"], boards.answers(con, after, skip=same)), 1) if a}
    if check and (wrong := [f"{_called(i, a)}: {a.problem}" for i, a in shown.items() if a.problem]):
        raise Refused("; ".join(wrong))
    for i, a in shown.items():
        careful += [f"{_called(i, a)}: {said}" for said in _about(con, a)]
    return {**({"be_careful": careful} if careful else {}), **boards.short(shown, PREVIEWED),
            **({"modules_shown": "only those that are new or changed"} if len(shown) < len(after["modules"]) else {})}


def _called(i, answer):
    title = answer.module.get("title")
    return f"module {i}" + (f" ({title})" if title else "")


def _opening(con, key, after):
    """Said when the app would open on another page than now: it opens on the first pinned dashboard."""
    now = [d for d in dashboards.listed(con) if d["pinned"]]
    then = [d for d in now if d["key"] != key] + ([{**after, "key": key}] if after and after["pinned"] else [])
    first = [min(x, key=lambda d: (d["position"], d["title"]))["key"] if x else "About this project" for x in (now, then)]
    return [f"The web app would open on {first[1]} instead of {first[0]}."] if first[0] != first[1] else []


def _about(con, answer):
    """What is right but may surprise: nothing to show, few answers, something not in the configuration any more, an
    analysis or a site that some of our brands don't have."""
    if answer.problem:
        return [answer.problem]
    rows = (answer.found or {}).get("rows")
    out = []
    if isinstance(rows, Rows):
        few = sum(bool(r.get("small")) for r in rows.rows)
        if not rows.total:
            out.append("shows nothing with today's data")
        elif few:
            out.append(f"{few} of its {len(rows.rows)} figures rest on fewer than 30 answers")
    out += answer.gone
    if named := metrics.OF_OUR_SITES & set(answer.asked.get("measures") or []):
        if none := basis.without_a_site(con):
            out.append(f"{', '.join(sorted(named))} means nothing as seen from {', '.join(none)}: no site is labelled as theirs")
    ours = [p for p in basis.perspective_options(con)[0] if p]
    names = {n.split(".")[0] for k in ("measures", "by", "fields", "columns") for n in answer.asked.get(k) or [] if "." in n}
    for name in sorted(names):
        about = metrics.analysis_about(con, name)
        if about and set(ours) - set(about):
            out.append(f"{name} is about {', '.join(about)}: it can't be answered as seen from another of our brands")
    return out


KIND = Kind("dashboards", read, dashboards.put, preview,
            lambda key, after: f"/dashboards/{key}" if after else "/dashboards")
DESCRIBED = modules.described()
