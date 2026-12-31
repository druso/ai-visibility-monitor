"""Charts as geometry: numbers in, positions out, drawn as SVG by the templates (no script and no inline style, which the
content policy refuses). Across, a place is a share of the plot's width, in %; down, it is in pixels: the plot is as wide as
the page lets it, while text, dots and lines keep their size. Colours are classes of the stylesheet, s1 to s6: s1 is us,
unless every line is ours and the colours tell them apart."""
from datetime import date

HEIGHT, TOP, BOTTOM = 320, 12, 28   # BOTTOM: the weeks
LABEL_GAP = 18
COLOURS = 6
STEPS = (.02, .05, .1, .2, .25, .5, 1, 2, 5, 10, 20, 50, 100, 1000)


def lines(series, marks=()):
    """series: [{name, us, points: [(ISO week, value or None)], rank: its place among the split's values, when the order
    of the lines isn't that}], at least one point in all; marks: [{date, text}]. None breaks a line."""
    weeks = sorted({w for s in series for w, _ in s["points"]})
    top, ticks = scale(max((v for s in series for _, v in s["points"] if v is not None), default=0))
    first, last = _day(weeks[0]), _day(weeks[-1])

    def x(day):
        return round(100 * ((_day(day) - first) / (last - first) if last > first else .5), 2)

    def y(v):
        return round(TOP + (HEIGHT - TOP - BOTTOM) * (1 - v / top), 1)
    out = []
    for s, css in zip(series, colours([s["us"] for s in series], [s.get("rank", i) for i, s in enumerate(series)])):
        dots = [{"x": x(w), "y": y(v), "week": w, "value": v} for w, v in s["points"] if v is not None]
        if dots:
            out.append({"name": s["name"], "css": css, "dots": dots, "segments": _segments(s["points"], x, y),
                        "end": dots[-1]})
    for s, place in zip(out, _apart([s["end"]["y"] for s in out])):
        s["label_y"] = place
    every = max(1, -(-len(weeks) // 6))
    return {"height": HEIGHT, "bottom": HEIGHT - BOTTOM, "top": TOP, "series": out,
            "ticks": [{"y": y(t), "value": t} for t in ticks],
            "weeks": [{"x": x(w), "week": w} for w in weeks[::every]],
            "marks": [{"x": x(m["date"]), **m} for m in marks if first <= _day(m["date"]) <= last]}


def colours(us, ranks):
    """A class per series, in order: ours s1, the others from s2 on; without any of ours, from s1 on. When all are ours,
    s1 on by their rank, so that a line keeps its colour wherever it stands."""
    if all(us):
        return [f"s{min(rank + 1, COLOURS)}" for rank in ranks]
    rest = iter([f"s{i}" for i in range(2 if any(us) else 1, COLOURS + 1)])
    return ["s1" if mine else next(rest, f"s{COLOURS}") for mine in us]


def scale(highest):
    """(the top of the axis, its ticks from 0): at most six, on round numbers."""
    step = next((s for s in STEPS if highest <= 5 * s), None) or highest / 5 or 1
    n = max(1, -(-round(highest / step, 9) // 1))
    ticks = [round(i * step, 4) for i in range(int(n) + 1)]
    return ticks[-1], ticks


def _segments(points, x, y):
    """A line's pieces, week to week: an SVG path takes no %."""
    return [{"x1": x(a), "y1": y(v), "x2": x(b), "y2": y(w)} for (a, v), (b, w) in zip(points, points[1:])
            if v is not None and w is not None]


def _apart(places):
    """The heights of the labels, moved until none covers another."""
    order, out = sorted(range(len(places)), key=lambda i: places[i]), [0] * len(places)
    floor = TOP
    for i in order:
        out[i] = floor = max(places[i], floor)
        floor += LABEL_GAP
    ceiling = HEIGHT - BOTTOM
    for i in reversed(order):
        out[i] = ceiling = min(out[i], ceiling)
        ceiling -= LABEL_GAP
    return [round(v, 1) for v in out]


def _day(iso):
    return date.fromisoformat(iso).toordinal()
