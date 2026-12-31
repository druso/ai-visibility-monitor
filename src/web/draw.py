"""How each kind of module is drawn: from the reply to its question to what its template, templates/modules/<kind>.html,
writes. A kind without a function here gives its template the reply as it is. Values are written as words here and in the
templates; the tools and the filters keep them as they are stored."""
import config
from dashboards import modules
from figures import basis, definitions, fields, inputs, metrics
from questions.findings import named
from storage import config_tables
from web import charts
from web.text import in_words

SAME_FILTERS = ("weeks", "end", "provider", "perspective", "engines", "groups", "prompts", "site", "page", "brand", "fields")
# A split -> the filter of the list of answers that keeps one of its groups.
FILTER_OF = {"engine": "engines", "group": "groups", "prompt": "prompts", "brand": "brand", "site": "site"}


def drawn(con, answer):
    """What the template of an answered module takes. `nothing`: why it has nothing to show, None for no particular
    reason."""
    shows = answer.module["shows"]
    return {"nothing": _nothing(con, answer), **(DRAWN[shows](con, answer) if shows in DRAWN else {})}


def _nothing(con, answer):
    if not answer.found or any(r.get("n", 1) for r in _rows(answer)):
        return None
    what = "cited page" if answer.asked.get("about") == "pages" else "answer"
    said = [f"The analysis {name} hasn't read the only {what} there is with these filters." if n == 1 else
            f"The analysis {name} hasn't read any of the {n} {what}s there are with these filters."
            for name, n in modules.unread(con, answer).items()]
    return " ".join(said) or None


def _rows(answer):
    return answer.found["rows"].rows


def _value(r):
    return r.get("rate", r.get("mean"))


def _words(column, v):
    """A value of a row as people read it: an engine by its name, what an analysis found without underscores."""
    if column == "engine":
        return definitions.ENGINE_NAMES.get(v, v)
    return in_words(v) if column in ("value", "item") or "." in column else v


def _name(r, but=()):
    return named({k: _words(k, v) for k, v in r.items()}, but=but)


def _measure(name):
    """A measure as the head of a column."""
    if name in metrics.METRICS:
        return definitions.METRICS[name].name
    return in_words(name.partition(".")[2]).replace("=", ": ", 1)


def _split(r, by):
    """Where a row stands among the values of its splits `by`: engines and prompts in their own order."""
    return tuple(config.ENGINES.index(r[k]) if k == "engine" else int(r[k].split(":")[0]) if k == "prompt" else str(r.get(k))
                 for k in by)


def _is_share(rows):
    return not any("mean" in r for r in rows)


def _is_us(answer, r):
    return r.get("brand") == answer.found["us"]


def _ours(con, answer, rows):
    """The names that are ours among these rows' brands, when they differ: those to set apart from the competitors."""
    named = {r["brand"] for r in rows if "brand" in r}
    if len(named) < 2:
        return set()
    own = [b["name"] for b in config_tables.brands(con) if b["kind"] in config_tables.OWN_KINDS]
    return named & {basis.US, answer.found["us"], *own}


def _pooled(rows):
    """The share of several figures taken together, for the order of the columns of a table."""
    n = sum(r["n"] for r in rows)
    return sum(r["k"] if "k" in r else r.get("mean", 0) * r["n"] for r in rows) / n if n else 0


def _figure(con, answer):
    rows = _rows(answer)
    return {"row": rows[0] if rows else None, "share": _is_share(rows), "link": rows and _behind(con, answer, rows[0])}


def _behind(con, answer, r):
    """The list of the answers a row counts, where one has the same filters: of those naming us, or with what an analysis
    found. None for a figure about cited pages, which have no list here."""
    m = answer.asked
    measure, given = r.get("measure") or m["measures"][0], {k: m.get(k) for k in SAME_FILTERS}
    if m.get("about") == "pages" or not r.get("k"):
        return None
    if measure == "visibility" and not (m.get("fields") or m.get("brand") or m.get("by")):
        given["brand"] = [answer.found["us"]]
    elif measure in metrics.METRICS or not _narrow(con, given, r, measure, m.get("by") or []):
        return None
    return inputs.address("/answers", branded=m.get("branded", "non-branded"), **given)


def _narrow(con, given, r, measure, by):
    """Narrows the filters to the answers with the row's value, in its group of each split. False when no filter says
    that."""
    asked, found = fields.ask(con, measure), {}   # {field: the one value the answers must have}
    if asked.op:
        found[asked.field.full] = measure
    elif "value" in r:
        field = next(x for x in asked.field.items if x.name.split(".", 1)[1] == r["item"]) if "item" in r else asked.field
        found[field.full] = f"{field.full}={r['value']}"
    else:
        return False   # an average
    for name in by:
        if name in FILTER_OF:
            value = int(r[name].split(":")[0]) if name == "prompt" else r[name]
            if given[FILTER_OF[name]] and value not in given[FILTER_OF[name]]:   # in this group beside the one asked for
                return False
            given[FILTER_OF[name]] = [value]
        elif "." in name:
            full = fields.find(con, name).full
            found[full] = f"{full}={r[full]}"
        else:
            return False
    if any(text != text.strip() or text.endswith(f"={fields.NONE}") for text in found.values()):
        return False
    own = {}
    for text in given["fields"] or []:
        own.setdefault(fields.ask(con, text).field.full, []).append(fields.ask(con, text).name)
    if any(full in own and fields.ask(con, text).name not in own[full] for full, text in found.items()):
        return False   # an answer with both values: one filter's values are any of them
    given["fields"] = [*found.values(), *(text for full, texts in own.items() if full not in found for text in texts)]
    return True


def _trend(con, answer):
    rows, series = _rows(answer), {}
    same_brand = len({r.get("brand") for r in rows}) == 1
    split = [k for k in answer.asked.get("by") or () if k != "week"]
    ranks = {v: i for i, v in enumerate(sorted({_split(r, split) for r in rows}))}
    for r in rows:
        name = _name(r, but=("week", "brand") if same_brand else ("week",))
        s = series.setdefault(name, {"name": name, "us": _is_us(answer, r), "rank": ranks[_split(r, split)], "points": []})
        s["points"].append((r["week"], _value(r) if r["n"] else None))
    lines = sorted(series.values(), key=lambda s: (not s["us"], -(s["points"][-1][1] or 0)))
    if len(lines) == 1:
        lines[0]["name"] = answer.module["title"]
    has_any = any(v is not None for s in lines for _, v in s["points"])
    weeks = sorted({r["week"] for r in rows}, reverse=True)
    return {"chart": charts.lines(lines, answer.found["marks"]) if has_any else None, "share": _is_share(rows),
            "table": {"head": [s["name"] for s in lines],
                      "rows": [(w, [dict(s["points"]).get(w) for s in lines]) for w in weeks]}}


def _breakdown(con, answer):
    """One split: a bar per row. Two, several measures or a field with all its values: a table with a column for each value of
    the second split, for each measure or for each value of the field."""
    rows, by = _rows(answer), answer.module["by"]
    several = len(answer.module["measures"]) > 1
    across = "measure" if several else by[1] if len(by) > 1 else "value" if len({r.get("value") for r in rows}) > 1 else None
    if across is None:
        return {"bars": _bars(con, rows, answer), "share": _is_share(rows), "form": answer.module.get("draw", "bars")}
    heads, lines, marked, ours = {}, {}, {}, _ours(con, answer, rows)
    for r in rows:
        head = r.get(across, "")
        heads[head] = _measure(head) if several else _words(across, head)
        us = ("brand",) if "brand" not in by and _is_us(answer, r) else ()
        name = _name(r, but=(across, *us))
        lines.setdefault(name, {})[head] = r
        if across != "brand" and r.get("brand") in ours:
            marked[name] = r["brand"]
    if not (several or across in ("engine", "group", "prompt", "week")):   # by their value, our brands as one first
        of = {head: [r for r in rows if r.get(across, "") == head] for head in heads}
        heads = {head: heads[head] for head in sorted(heads, key=lambda h: (h != basis.US, -_pooled(of[h])))}
    return {"table": {"by": by[0].rpartition(".")[2].replace("_", " "), "heads": heads, "rows": lines,
                      "ours": set(marked) | (ours if across == "brand" else set()),
                      "total": {name for name, brand in marked.items() if brand == basis.US}}, "share": _is_share(rows)}


def _bars(con, rows, answer):
    """The rows with the length of their bar: a share as it is, an average against the largest."""
    top = 1 if _is_share(rows) else max((_value(r) or 0 for r in rows), default=1) or 1
    out, ours = [], _ours(con, answer, rows)
    for r in rows:
        us = _is_us(answer, r)
        label = _name(r, but=("brand",) if us and "brand" not in answer.module.get("by", ()) else ()) or answer.module["title"]
        out.append({"label": label, "us": us or r.get("brand") in ours, "marked": r.get("brand") in ours,
                    "total": r.get("brand") in ours and r["brand"] == basis.US, "row": r, "link": _behind(con, answer, r),
                    "length": round(100 * (_value(r) or 0) / top, 2)})
    return out


def _distribution(con, answer):
    """A bar per value; with a split, a group of them for each of its values, and of a stance per item, for each item. Not
    stacked: the shares of a field with several values pass 100% together."""
    by = (answer.module.get("by") or ["item" if any("item" in r for r in _rows(answer)) else None])[0]
    groups, ours = {}, _ours(con, answer, _rows(answer)) if by == "brand" else set()
    for r in _rows(answer):
        groups.setdefault(_words(by, r.get(by)) if by else None, []).append(
            {"label": _name(r, but=(by,)), "us": r.get("brand") in ours, "row": r, "link": _behind(con, answer, r),
             "length": round(100 * (_value(r) or 0), 2)})
    return {"groups": groups, "share": True}


def _sources(con, answer):
    """The rows in words; the mix with a column per engine."""
    said = {"owner": lambda v: definitions.OWNERS.get(v, v), "engines": lambda v: ", ".join(_words("engine", e) for e in v.split(", ")),
            "age_days": round}
    rows = [{k: said[k](v) if k in said and v is not None else _words(k, v) for k, v in r.items()} for r in _rows(answer)]
    if answer.module.get("view") != "mix":
        return {"rows": rows}
    engines, lines = dict.fromkeys(r["engine"] for r in rows), {}
    for r in rows:
        lines.setdefault((r["owner"], r["site_type"]), {})[r["engine"]] = r["share"]
    return {"rows": [{"whose": owner, "site_type": kind, **{_words("engine", e): f"{100 * shares.get(e, 0):.0f}%" for e in engines}}
                     for (owner, kind), shares in sorted(lines.items(), key=lambda x: -sum(x[1].values()))]}


DRAWN = {"figure": _figure, "trend": _trend, "breakdown": _breakdown, "distribution": _distribution, "sources": _sources}
