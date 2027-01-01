"""How each kind of module is drawn: from the reply to its question to what its template, templates/modules/<kind>.html,
writes. A kind without a function here gives its template the reply as it is. Values are written as words here and in the
templates; the tools and the filters keep them as they are stored."""
from typing import NamedTuple

import config
from dashboards import modules
from figures import answers as listed, basis, definitions, fields, inputs, metrics, sources
from questions.findings import named
from storage import config_tables
from web import charts
from web.text import field_labels, in_words

SAME_FILTERS = ("weeks", "end", "provider", "perspective", "engines", "groups", "prompts", "site", "page", "brand", "fields")
# A split -> the filter of the list of answers that keeps one of its groups.
FILTER_OF = {"engine": "engines", "group": "groups", "prompt": "prompts", "brand": "brand", "site": "site"}
# A list of sources -> what its table shows of a row, before the analyses' columns asked for. The rest is on the page's
# record and in the tool.
SOURCE_COLUMNS = {"sites": ("site", "whose", "site_type", "answers", "share", "engines"),
                  "pages": ("address", "whose", "page_type", "answers", "brands_named", "names_us"),
                  "gaps": ("address", "site_type", "answers", "names_us", "brands")}


class To(NamedTuple):
    """A cell of a table that links: its text and where to."""
    text: str
    href: str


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
    return " ".join(said) or _unmet(con, answer, what)


def _unmet(con, answer, what):
    """That a measure is of none although there is something with these filters; None when there is nothing."""
    m = answer.asked
    if not m.get("measures"):
        return None
    if not _rows(answer):   # no row at all: are there answers to ask it of?
        given = {k: m.get(k) for k in SAME_FILTERS}
        if what != "answer" or not listed.ids(con, inputs.filters(con, branded=m.get("branded", "non-branded"), **given)):
            return None
    return f"No {what} with these filters meets this measure's condition."


def _rows(answer):
    return answer.found["rows"].rows


def _value(r):
    return r.get("rate", r.get("mean"))


def _words(column, v):
    """A value of a row as people read it: an engine by its name, what an analysis found without underscores."""
    if column == "engine":
        return basis.ENGINE_NAMES.get(v, v)
    return in_words(v) if column in ("value", "item") or "." in column else v


def _name(r, but=()):
    return named({k: _words(k, v) for k, v in r.items()}, but=but)


def _measure(name, among=()):
    """A measure as the head of a column."""
    if name in metrics.METRICS:
        return definitions.METRICS[name].name
    return field_labels([name, *(x for x in among if "." in x and x != name)])[name]


def _split(r, by):
    """Where a row stands among the values of its splits `by`: engines and prompts in their own order, an engine no longer
    collected last."""
    engines = {e: i for i, e in enumerate(config.ENGINES)}
    return tuple((engines.get(r[k], len(engines)), r[k]) if k == "engine" else int(r[k].split(":")[0]) if k == "prompt" else
                 str(r.get(k)) for k in by)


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
    return {"row": rows[0] if rows else None, "share": _is_share(rows),
            "links": _behind(con, answer, rows[0], {}) if rows else {}}


def _behind(con, answer, r, counted):
    """The lists of answers behind a row: {"k": of those it counts, "n": of all that were asked}, each only where the
    filters of the list say exactly that. None of a figure about cited pages, which have no list here, nor by week.
    counted: how many answers the lists asked of so far hold, by their address."""
    m = answer.asked
    measure, by = r.get("measure") or m["measures"][0], m.get("by") or []
    if m.get("about") == "pages" or "week" in by:
        return {}
    given, branded = {k: m.get(k) for k in SAME_FILTERS}, m.get("branded", "non-branded")
    if measure in metrics.METRICS:
        k, n = _of_metric(con, given, r, measure, by)
        if measure == "ai_answer_rate":
            branded = "both"   # it counts every prompt
    else:
        k, n = _of_field(con, given, r, measure, by)

    def link(filters, count, check):
        if filters is None or not count:
            return None
        found = inputs.address("/answers", branded=branded, **filters)
        if check:   # the filters may not say it: the list is counted
            if found not in counted:
                counted[found] = len(listed.ids(con, inputs.filters(con, branded=branded, **filters)))
            if counted[found] != count:
                return None
        return found
    links = {"k": link(k, r.get("k"), measure == "domain_citation_rate"),
             "n": link(n, r.get("n"), measure not in metrics.METRICS)}
    return {name: found for name, found in links.items() if found}


def _of_metric(con, given, r, measure, by):
    """(the filters of the answers a metric's row counts, those of the answers it was asked of), None where the list has
    none."""
    if measure == "visibility":
        # The brand asked for chooses which rows there are, and narrows no answer.
        given["brand"] = None
        if "brand" not in r or not _split_by(con, given, r, [name for name in by if name != "brand"]):
            return None, None
        return {**given, "brand": [r["brand"]]}, given
    if measure == "ai_answer_rate":
        return (given if _split_by(con, given, r, by) else None), None
    if measure == "domain_citation_rate" and not given["site"] and _split_by(con, given, r, by):
        f = inputs.filters(con, **{k: v for k, v in given.items() if k in ("weeks", "end", "provider", "perspective")})
        ours = sources.top_domains(con, f, limit=None)
        ours = ours.loc[ours["owner"] == "ours", "domain"].tolist()
        return ({**given, "site": sorted(ours)} if ours else None), None
    if measure in ("site_citation_rate", "page_citation_rate"):
        name, key = ("site", "site") if measure == "site_citation_rate" else ("page", "page_id")
        given[name] = None   # which of them the rows are of, and narrows no answer
        if key in r and _split_by(con, given, r, [b for b in by if b != name]):
            return {**given, name: [r[key]]}, None
    return None, None


def _of_field(con, given, r, measure, by):
    """_of_metric() of an analysis field: all asked are those in the row's groups, and counted those with its value."""
    asked, found = fields.ask(con, measure), {}   # {field: the one value the answers must have}
    if not _split_by(con, given, r, by):
        return None, None
    if asked.op:
        found[asked.field.full] = measure
    elif "value" in r:
        field = next(x for x in asked.field.items if x.name.split(".", 1)[1] == r["item"]) if "item" in r else asked.field
        found[field.full] = f"{field.full}={r['value']}"
    else:
        return None, given   # an average
    return _with_values(con, given, found), given


def _split_by(con, given, r, by):
    """Narrows the filters to the row's group of each split. False when no filter says that."""
    found = {}
    for name in by:
        if name in FILTER_OF:
            value = int(r[name].split(":")[0]) if name == "prompt" else r[name]
            if name == "engine" and value not in config.ENGINES:   # no longer collected: the list has no such filter
                return False
            if given[FILTER_OF[name]] and value not in given[FILTER_OF[name]]:   # in this group beside the one asked for
                return False
            given[FILTER_OF[name]] = [value]
        elif "." in name:
            full = fields.find(con, name).full
            found[full] = f"{full}={r[full]}"
        else:
            return False
    narrowed = _with_values(con, given, found)
    if narrowed is None:
        return False
    given.update(narrowed)
    return True


def _with_values(con, given, found):
    """The filters narrowed to the answers with these values too ({field: <field>=<value>}), None when no filter says that."""
    if not found:
        return given
    if any(text != text.strip() or text.endswith(f"={fields.NONE}") for text in found.values()):
        return None
    own = {}
    for text in given["fields"] or []:
        own.setdefault(fields.ask(con, text).field.full, []).append(fields.ask(con, text).name)
    if any(full in own and fields.ask(con, text).name not in own[full] for full, text in found.items()):
        return None   # an answer with both values: one filter's values are any of them
    return {**given, "fields": [*found.values(), *(text for full, texts in own.items() if full not in found for text in texts)]}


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
    heads, lines, marked, ours, counted = {}, {}, {}, _ours(con, answer, rows), {}
    for r in rows:
        head = r.get(across, "")
        heads[head] = _measure(head, answer.module["measures"]) if several else _words(across, head)
        us = ("brand",) if "brand" not in by and _is_us(answer, r) else ()
        name = _name(r, but=(across, *us))
        lines.setdefault(name, {})[head] = {"row": r, "links": _behind(con, answer, r, counted)}
        if across != "brand" and r.get("brand") in ours:
            marked[name] = r["brand"]
    if not (several or across in ("engine", "group", "prompt", "week")):   # by their value, our brands as one first
        of = {head: [r for r in rows if r.get(across, "") == head] for head in heads}
        heads = {head: heads[head] for head in sorted(heads, key=lambda h: (h != basis.US, -_pooled(of[h])))}
    return {"table": {"by": by[0].rpartition(".")[2].replace("_", " "), "heads": heads, "rows": lines,
                      "ours": set(marked) | (ours if across == "brand" else set()),
                      "total": {name for name in list(lines)[:1] if marked.get(name) == basis.US}}, "share": _is_share(rows)}


def _bars(con, rows, answer):
    """The rows with the length of their bar: a share as it is, an average against the largest."""
    top = 1 if _is_share(rows) else max((_value(r) or 0 for r in rows), default=1) or 1
    out, ours, counted = [], _ours(con, answer, rows), {}
    for r in rows:
        us = _is_us(answer, r)
        label = _name(r, but=("brand",) if us and "brand" not in answer.module.get("by", ()) else ()) or answer.module["title"]
        out.append({"label": label, "us": us or r.get("brand") in ours, "marked": r.get("brand") in ours,
                    "total": not out and r.get("brand") in ours and r["brand"] == basis.US,
                    "row": r, "links": _behind(con, answer, r, counted), "length": round(100 * (_value(r) or 0) / top, 2)})
    return out


def _distribution(con, answer):
    """A bar per value; with a split, a group of them for each of its values, and of a stance per item, for each item. Not
    stacked: the shares of a field with several values pass 100% together."""
    by = (answer.module.get("by") or ["item" if any("item" in r for r in _rows(answer)) else None])[0]
    groups, ours, counted = {}, _ours(con, answer, _rows(answer)) if by == "brand" else set(), {}
    for r in _rows(answer):
        groups.setdefault(_words(by, r.get(by)) if by else None, []).append(
            {"label": _name(r, but=(by,)), "us": r.get("brand") in ours, "row": r, "links": _behind(con, answer, r, counted),
             "length": round(100 * (_value(r) or 0), 2)})
    return {"groups": groups, "share": True}


def _sources(con, answer):
    """The lists with the columns of their view, in words; the mix with a column per engine."""
    view = answer.module.get("view", "sites")
    if view != "mix":
        return {"rows": _source_rows(con, answer, view)}
    rows = _rows(answer)
    engines, lines = dict.fromkeys(_words("engine", r["engine"]) for r in rows), {}
    for r in rows:
        whose = definitions.OWNERS.get(r["owner"], r["owner"])
        lines.setdefault((whose, r["site_type"]), {})[_words("engine", r["engine"])] = r["share"]
    return {"rows": [{"whose": owner, "site_type": kind, **{e: f"{100 * shares.get(e, 0):.0f}%" for e in engines}}
                     for (owner, kind), shares in sorted(lines.items(), key=lambda x: -sum(x[1].values()))]}


def _source_rows(con, answer, view):
    """A page is named by its address and links to it as we read it; a site links to the answers that cite it. The engines
    are said where a row hasn't all of those read."""
    rows, m = _rows(answer), answer.asked
    if not rows:
        return []
    given, branded = {k: m.get(k) for k in SAME_FILTERS}, m.get("branded", "non-branded")
    every = set()
    if view == "sites":
        every = set(basis.answers(con, inputs.filters(con, branded=branded, **given))["engine"])
        every = every if any(set(r["engines"].split(", ")) != every for r in rows) else set()
    out = []
    for r in rows:
        said = {**r, "whose": definitions.OWNERS.get(r.get("owner"), r.get("owner"))}
        if view == "sites":
            of = {**given, "site": [r["site"]]}
            listing = len(listed.ids(con, inputs.filters(con, branded=branded, **of)))
            if listing == r["answers"]:
                said["site"] = To(r["site"], inputs.address("/answers", branded=branded, **of))
            engines = r["engines"].split(", ")
            said["engines"] = None if not every else "all" if set(engines) == every else ", ".join(
                _words("engine", e) for e in engines)
        else:
            said["address"] = To(r.get("url", "").removeprefix("https://"), f"/pages/{r['page_id']}")
            if r.get("brands_named") is not None:
                said["brands_named"] = int(r["brands_named"])
        fields_ = field_labels([k for k in r if "." in k])
        out.append({fields_.get(k, k): _words("value" if k in fields_ else k, said.get(k))
                    for k in (*SOURCE_COLUMNS[view], *fields_)})
    return out


DRAWN = {"figure": _figure, "trend": _trend, "breakdown": _breakdown, "distribution": _distribution, "sources": _sources}
