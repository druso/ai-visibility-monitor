"""Statistics for the dashboard's figures: rates with 95% Wilson intervals, the windows they are read over, and the
change test between two windows. Pure functions, no database, no Streamlit (definitions: figures/definitions.py).

A week is the ISO week (Monday to Sunday) of current_answers.collected_on. A window is `weeks` whole weeks ending with the week of
its end date; the previous window is as long, just before.
"""
import math
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

Z95 = 1.959963984540054   # two-sided 95%
ALPHA = 0.05              # the change test's threshold
MIN_N = 30                # below this a cell is greyed out and gets no arrow


# ---- Rates ---------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Rate:
    """k of n, with its 95% Wilson interval. rate, lo and hi are None when n is 0."""
    k: int
    n: int
    rate: float | None
    lo: float | None
    hi: float | None

    @property
    def small(self):
        return self.n < MIN_N


def wilson(k, n, z=Z95):
    """(rate, low, high) of k successes in n trials, Wilson score interval; (None, None, None) when n is 0."""
    if not n:
        return None, None, None
    if not 0 <= k <= n:
        raise ValueError(f"k={k} is not between 0 and n={n}")
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return p, max(0.0, centre - half), min(1.0, centre + half)


def rate(k, n):
    k, n = int(k), int(n)
    return Rate(k, n, *wilson(k, n))


def add_wilson(df, k="k", n="n"):
    """A copy of a DataFrame with columns rate, lo, hi computed from its k and n columns."""
    out = df.copy()
    vals = [wilson(int(a), int(b)) for a, b in zip(out[k], out[n])]
    out["rate"] = [v[0] for v in vals]
    out["lo"] = [v[1] for v in vals]
    out["hi"] = [v[2] for v in vals]
    return out


def means(df, column, by=()):
    """Per group of `by`, the average of a column: n, sum and sumsq (what a longer window adds up), mean, and its 95%
    interval (lo, hi; None under two values)."""
    by, x = list(by), df[column].astype(float)
    g = df.assign(n=1, sum=x, sumsq=x * x)[[*by, "n", "sum", "sumsq"]]
    if g.empty:
        return pd.DataFrame(columns=[*by, "n", "sum", "sumsq", "mean", "lo", "hi"])
    return add_mean(g.groupby(by).sum().reset_index() if by else g.sum().to_frame().T.astype({"n": int}))


def _variance(n, total, squares):
    return max(0.0, (squares - total * total / n) / (n - 1)) if n > 1 else None


def add_mean(df):
    """A copy of a DataFrame with mean, lo and hi computed from its n, sum and sumsq."""
    rows = []
    for n, total, squares in zip(df["n"], df["sum"], df["sumsq"]):
        var = _variance(n, total, squares)
        half = None if var is None else Z95 * math.sqrt(var / n)
        rows.append((total / n if n else None, None if half is None else total / n - half,
                     None if half is None else total / n + half))
    return df.assign(**{c: [r[i] for r in rows] for i, c in enumerate(("mean", "lo", "hi"))})


# ---- The change test -----------------------------------------------------------------------------------------------

def two_proportion_p(k1, n1, k2, n2):
    """Two-sided p-value of the pooled two-proportion z-test of k1/n1 against k2/n2; None if either n is 0 or the
    pooled rate is 0 or 1 (no variance)."""
    if not n1 or not n2:
        return None
    pooled = (k1 + k2) / (n1 + n2)
    var = pooled * (1 - pooled) * (1 / n1 + 1 / n2)
    if var <= 0:
        return None
    z = (k1 / n1 - k2 / n2) / math.sqrt(var)
    return math.erfc(abs(z) / math.sqrt(2))


def change(current, previous, alpha=ALPHA, min_n=MIN_N):
    """'up', 'down' or None: an arrow only when both windows have n >= min_n and the z-test gives p < alpha."""
    if previous is None or current.n < min_n or previous.n < min_n:
        return None
    p = two_proportion_p(current.k, current.n, previous.k, previous.n)
    if p is None or p >= alpha:
        return None
    return "up" if current.k / current.n > previous.k / previous.n else "down"


def mean_change(current, previous, alpha=ALPHA, min_n=MIN_N):
    """change() for two averages, each (n, sum, sumsq): Welch's test, read on the normal curve (both n >= min_n)."""
    if current[0] < min_n or previous[0] < min_n:
        return None
    (m1, v1), (m2, v2) = ((total / n, _variance(n, total, squares) / n) for n, total, squares in (current, previous))
    if m1 == m2 or v1 + v2 > 0 and math.erfc(abs(m1 - m2) / math.sqrt(2 * (v1 + v2))) >= alpha:
        return None
    return "up" if m1 > m2 else "down"


# ---- Weeks and windows ---------------------------------------------------------------------------------------------

def _date(d):
    return d if isinstance(d, date) else date.fromisoformat(str(d)[:10])


def week_start(d):
    """The Monday of d's ISO week."""
    d = _date(d)
    return d - timedelta(days=d.weekday())


def week_label(d):
    """'2026-W45' for any date of that ISO week."""
    y, w, _ = _date(d).isocalendar()
    return f"{y}-W{w:02d}"


@dataclass(frozen=True)
class Window:
    """Whole ISO weeks from start (a Monday) to end (a Sunday), inclusive; as ISO date strings for SQL."""
    start: str
    end: str
    weeks: int

    @property
    def label(self):
        return f"{self.weeks} wk to {week_label(self.end)}"


def window(end, weeks=4):
    """The window of `weeks` weeks ending with the ISO week of `end`."""
    if weeks < 1:
        raise ValueError("a window has at least one week")
    last_monday = week_start(end)
    start = last_monday - timedelta(weeks=weeks - 1)
    return Window(start.isoformat(), (last_monday + timedelta(days=6)).isoformat(), weeks)


def previous(w):
    """The window as long as w, just before it."""
    return window(_date(w.start) - timedelta(days=1), w.weeks)
