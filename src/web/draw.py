"""How each kind of module is drawn: from the reply to its question to what its template, templates/modules/<kind>.html,
writes. A kind without a function here gives its template the reply as it is."""
from figures import definitions, inputs, metrics
from questions.findings import named
from web import charts

SAME_FILTERS = ("weeks", "end", "provider", "perspective", "engines", "groups", "prompts", "site", "page")


def drawn(answer):
    """What the template of an answered module takes."""
    shows = answer.module["shows"]
    return DRAWN[shows](answer) if shows in DRAWN else {}


def _rows(answer):
    return answer.found["rows"].rows


def _value(r):
    return r.get("rate", r.get("mean"))


def _words(v):
    return definitions.ENGINE_NAMES.get(v, v)


def _is_share(rows):
    return not any("mean" in r for r in rows)


def _is_us(answer, r):
    return r.get("brand") == answer.found["us"]


def _figure(answer):
    rows = _rows(answer)
    return {"row": rows[0] if rows else None, "share": _is_share(rows), "link": rows and _behind(answer)}


def _behind(answer):
    """The list of the answers a figure counts, where one has the same filters: of those naming us, or saying something."""
    m = answer.asked
    measure, given = m["measures"][0], {k: m.get(k) for k in SAME_FILTERS}
    if m.get("about") == "pages" or m.get("fields") or m.get("brand"):
        return None
    if measure == "visibility":
        given["brand"] = [answer.found["us"]]
    elif measure not in metrics.METRICS and "=" in measure and not any(x in measure for x in "<>"):
        given["fields"] = [measure]
    else:
        return None
    return inputs.address("/answers", branded=m.get("branded", "non-branded"), **given)


def _trend(answer):
    rows, series = _rows(answer), {}
    for r in rows:
        name = named({k: _words(v) for k, v in r.items()}, but=("week",)) or answer.module["title"]
        s = series.setdefault(name, {"name": name, "us": _is_us(answer, r), "points": []})
        s["points"].append((r["week"], _value(r) if r["n"] else None))
    lines = sorted(series.values(), key=lambda s: (not s["us"], -(s["points"][-1][1] or 0)))
    has_any = any(v is not None for s in lines for _, v in s["points"])
    weeks = sorted({r["week"] for r in rows}, reverse=True)
    return {"chart": charts.lines(lines, answer.found["marks"]) if has_any else None, "share": _is_share(rows),
            "table": {"head": [s["name"] for s in lines],
                      "rows": [(w, [dict(s["points"]).get(w) for s in lines]) for w in weeks]}}


def _breakdown(answer):
    """One split: a bar per row. Two, several measures or a field with all its values: a table with a column for each value of
    the second split, for each measure or for each value of the field."""
    rows, by = _rows(answer), answer.module["by"]
    several = len(answer.module["measures"]) > 1
    across = "measure" if several else by[1] if len(by) > 1 else "value" if len({r.get("value") for r in rows}) > 1 else None
    if across is None:
        return {"bars": _bars(rows, answer), "share": _is_share(rows), "form": answer.module.get("draw", "bars")}
    heads, lines = {}, {}
    for r in rows:
        head = r.get(across, "")
        heads[head] = definitions.METRICS[head].name if several and head in definitions.METRICS else _words(head)
        lines.setdefault(named({k: _words(v) for k, v in r.items()}, but=(across, *(("brand",) if "brand" not in by and
                                                                                  _is_us(answer, r) else ()))), {})[head] = r
    return {"table": {"by": by[0].replace("_", " "), "heads": heads, "rows": lines}, "share": _is_share(rows)}


def _bars(rows, answer):
    """The rows with the length of their bar: a share as it is, an average against the largest."""
    top = 1 if _is_share(rows) else max((_value(r) or 0 for r in rows), default=1) or 1
    out = []
    for r in rows:
        us = _is_us(answer, r)
        label = named({k: _words(v) for k, v in r.items()}, but=("brand",) if us and "brand" not in answer.module.get("by", ())
                      else ()) or answer.module["title"]
        out.append({"label": label, "us": us, "row": r, "length": round(100 * (_value(r) or 0) / top, 2)})
    return out


def _distribution(answer):
    """A bar per value; with a split, a group of them for each of its values, and of a stance per item, for each item. Not
    stacked: the shares of a field with several values pass 100% together."""
    by = (answer.module.get("by") or ["item" if any("item" in r for r in _rows(answer)) else None])[0]
    groups = {}
    for r in _rows(answer):
        groups.setdefault(_words(r.get(by)) if by else None, []).append(
            {"label": named({k: _words(v) for k, v in r.items()}, but=(by,)), "us": False, "row": r,
             "length": round(100 * (_value(r) or 0), 2)})
    return {"groups": {g: sorted(bars, key=lambda b: -b["length"]) for g, bars in groups.items()}, "share": True}


OWNERS = {"ours": "ours", "competitor": "a competitor's", "our_other_brands": "another brand of ours",
          "third_party": "others'"}


def _sources(answer):
    """The rows in words; the mix with a column per engine."""
    said = {"owner": lambda v: OWNERS.get(v, v), "engines": lambda v: ", ".join(_words(e) for e in v.split(", ")),
            "age_days": round}
    rows = [{k: said[k](v) if k in said and v is not None else v for k, v in r.items()} for r in _rows(answer)]
    if answer.module.get("view") != "mix":
        return {"rows": rows}
    engines, lines = dict.fromkeys(r["engine"] for r in rows), {}
    for r in rows:
        lines.setdefault((r["owner"], r["site_type"]), {})[r["engine"]] = r["share"]
    return {"rows": [{"whose": owner, "site_type": kind, **{_words(e): f"{100 * shares.get(e, 0):.0f}%" for e in engines}}
                     for (owner, kind), shares in sorted(lines.items(), key=lambda x: -sum(x[1].values()))]}


DRAWN = {"figure": _figure, "trend": _trend, "breakdown": _breakdown, "distribution": _distribution, "sources": _sources}
