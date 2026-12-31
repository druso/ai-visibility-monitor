"""Saved questions, the modules of the dashboards, against the configuration: what they name that isn't in it any more.
affected() is the one place that finds them: for what needs attention (operations/sections.py), before an import
(configuration.py) and for any other change that can be put as rows of a comparison. Read by the names of the questions'
inputs (inputs.py), so a new kind of module needs nothing here."""
import re
from dataclasses import dataclass

from figures import basis, fields
from storage import config_tables, dashboards

OF_FIELDS = ("measures", "by", "fields", "columns")   # the inputs that can name a field of an analysis


@dataclass(frozen=True)
class Known:
    """What a question can name of the configuration."""
    analyses: dict      # {analysis: {name: Field} of its version in use}
    brands: frozenset
    prompts: dict       # {number: whether it is asked}
    groups: dict        # {code: whether one of its prompts is asked}


def known(con, rows=()):
    """The configuration in use; with rows of a comparison (config_exchange.Row), as it would be with these written."""
    after = {what: {r.key: r.after for r in rows if r.what == what} for what in ("analysis", "brand", "prompt")}
    analyses = {r["name"]: fields.versions(con, r["name"])[r["version"]]
                for r in con.execute("SELECT name, version FROM current_analyses").fetchall()}
    prompts = {r["text"]: r for r in con.execute("SELECT text, number, group_code, active FROM prompts").fetchall()}
    prompts |= {text: {**p, "number": prompts[text]["number"]} if text in prompts else p for text, p in after["prompt"].items()}
    groups = {}
    for p in prompts.values():
        groups[p["group_code"]] = groups.get(p["group_code"], False) or bool(p["active"])
    return Known(analyses | {name: fields.read(a["schema"]) for name, a in after["analysis"].items()},
                 frozenset({*config_tables.brand_names(con), *after["brand"]}),
                 {p["number"]: bool(p["active"]) for p in prompts.values()}, groups)


def gone(question, known_):
    """What a question names that isn't there, a line each. A field or value that only earlier versions have still
    counts what they read, so it is answered, but nothing new comes in."""
    out = [said for name in OF_FIELDS for x in question.get(name) or [] if "." in x and (said := _field_gone(x, known_))]
    out += [f"brand {b} isn't tracked" for b in question.get("brand") or [] if b not in known_.brands and b != basis.US]
    for what, inputs, there in (("prompt group", "groups", known_.groups), ("prompt", "prompts", known_.prompts)):
        out += [f"{what} {x} " + ("is switched off" if x in there else "isn't there")
                for x in question.get(inputs) or [] if not there.get(x)]
    return list(dict.fromkeys(out))


def _field_gone(text, known_):
    name, op, value = re.fullmatch(r"(.*?)(?:(>=|<=|=|>|<)(.*))?", text, re.S).groups()
    analysis, _, rest = name.strip().partition(".")
    if analysis not in known_.analyses:
        return f"there is no analysis {analysis}"
    field = fields.named(known_.analyses[analysis], rest)
    if field is None:
        return f"{analysis} in use has no field {rest}"
    if op == "=" and field.values is not None and value.strip() not in field.values:
        return f"{analysis}.{rest} in use has no value {value.strip()}"
    return None


def affected(con, rows=()):
    """The modules that name something gone: [{dashboard, module (its place), title, gone}]. With rows of a comparison: as
    it would be with these written, dashboards among them."""
    there = known(con, rows)
    boards = dashboards.every(con) | {r.key: r.after for r in rows if r.what == "dashboard"}
    return [{"dashboard": key, "module": i, "title": m.get("title"), "gone": "; ".join(lines)}
            for key, board in boards.items() for i, m in enumerate(board["modules"], 1) if (lines := gone(m, there))]
