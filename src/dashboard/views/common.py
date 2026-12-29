"""What the dashboard's pages share: cached query calls, the sidebar filters, number formats, KPI tiles, and charts.

Queries run through q() / q_compare() / q_trend(): each opens its own connection (Streamlit reruns on other threads;
a connection is never cached) and caches the result for 10 minutes. Tooltips come from figures/definitions.py.
Colours: the reference categorical palette (dataviz skill), in fixed order; engines keep their slot, our brands are
slot 1, and the 7 competitors most named over all data hold slots 2-8 whatever the filters (colour follows the brand,
never its rank in a view); other competitors are grey.
"""
import hmac
import importlib

import altair as alt
import pandas as pd
import streamlit as st

import config
from figures import basis, definitions, metrics, stats, windows
from storage import config_tables, db, health, redo_requests, schedule

TTL = 600
ENGINE_COLORS = {"chatgpt": "#2a78d6", "gemini": "#eb6834", "google_ai_overview": "#1baf7a",
                 "google_ai_mode": "#eda100"}
ENGINE_SCALE = alt.Scale(domain=list(ENGINE_COLORS), range=list(ENGINE_COLORS.values()))
PALETTE = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
OTHER = "#8a8984"
OWNER_LABELS = {basis.OUR_OTHER_BRANDS: "our other brands"}   # the owners shown under another name than their value
SISTER = "#a9c9ef"   # our other brands' sites: a lighter tint of ours, no slot of the palette


# ---- Cached queries ------------------------------------------------------------------------------------------------

@st.cache_data(ttl=TTL, show_spinner=False)
def _call(module, name, args, kwargs):
    fn = getattr(importlib.import_module(module), name)
    con = db.connect()
    try:
        return fn(con, *args, **dict(kwargs))
    finally:
        con.close()


def q(fn, *args, **kwargs):
    """fn(con, *args, **kwargs) on a fresh connection, cached for 10 minutes."""
    return _call(fn.__module__, fn.__name__, args, tuple(sorted(kwargs.items())))


def group_colors():
    """{group: colour}: a site's owner, then the groups the instance declares, in its order; beyond the palette, and for
    `other`, grey."""
    groups = [g for g in q(config_tables.site_types).groups() if g != config.OTHER_GROUP]
    return {"ours": PALETTE[0], basis.OUR_OTHER_BRANDS: SISTER, **dict(zip(["competitor", *groups], PALETTE[1:]))}


@st.cache_data(ttl=TTL, show_spinner=False)
def _metric(kind, key, f, kwargs):
    con = db.connect()
    try:
        fn = metrics.METRICS[key]
        kw = dict(kwargs)
        if kind == "compare":
            keys = kw.pop("key_cols", ())
            return windows.compare(fn, con, f, key_cols=keys, **kw)
        return windows.trend(fn, con, f, **kw)
    finally:
        con.close()


def q_compare(key, f, **kwargs):
    """windows.compare() of metric `key` (this window and the previous one, change, small)."""
    return _metric("compare", key, f, tuple(sorted((k, tuple(v) if isinstance(v, list) else v)
                                                   for k, v in kwargs.items())))


def q_trend(key, f, **kwargs):
    """windows.trend() of metric `key` (rolling over the window's length)."""
    return _metric("trend", key, f, tuple(sorted((k, tuple(v) if isinstance(v, list) else v)
                                                 for k, v in kwargs.items())))


def _options(con):
    ended = con.execute("SELECT provider, substr(due_at, 1, 10) FROM collections WHERE ended_at IS NOT NULL "
                        "ORDER BY due_at").fetchall()
    groups = con.execute("SELECT DISTINCT group_code, group_name FROM prompts WHERE active = 1 "
                         "ORDER BY group_code").fetchall()
    return {"ended": [tuple(r) for r in ended], "groups": [tuple(g) for g in groups]}


def _brand_slots(con, f):
    """{brand: colour}: us (basis.is_ours()) and US slot 1; the 7 competitors most named over all data slots 2-8;
    under a brand, our other brands the colour of their sites."""
    rows = con.execute("SELECT b.name, b.kind, COUNT(a.answer_id) AS n FROM brands b "
                       "LEFT JOIN mentions m ON m.brand_id = b.id "
                       "LEFT JOIN current_answers a ON a.answer_id = m.answer_id GROUP BY b.name, b.kind "
                       "ORDER BY n DESC, b.name").fetchall()
    out = {basis.US: PALETTE[0]}
    comp = [r[0] for r in rows if r[1] == "competitor"]
    for i, name in enumerate(comp[:7], 1):
        out[name] = PALETTE[i]
    for r in rows:
        out.setdefault(r[0], PALETTE[0] if basis.is_ours(f, r[0], r[1]) else
                       OTHER if r[1] == "competitor" else SISTER)
    return out


def brand_scale(f, brands):
    colors = q(_brand_slots, f)
    return alt.Scale(domain=list(brands), range=[colors.get(b, OTHER) for b in brands])


# ---- Filters -------------------------------------------------------------------------------------------------------

def sidebar_filters():
    """The global filters (sidebar): provider, engines, prompt groups, window end and length, perspective (opening on
    the instance's default). Returns a Filters, None when no collection has ended yet, or the ConfigError of a bad default
    perspective (shown in the sidebar; the data pages show it instead of figures)."""
    opts = q(_options)
    if not opts["ended"]:
        st.sidebar.info("No data yet: no collection has ended.")
        return None
    sb = st.sidebar
    providers = [p for p in config.PROVIDERS if p in {r[0] for r in opts["ended"]}]
    provider = sb.selectbox("Data source", providers, help=definitions.tooltip("provider"), key="f_provider")
    weeks = sorted({stats.week_start(d).isoformat() for p, d in opts["ended"] if p == provider}, reverse=True)
    end = sb.selectbox("Window ends with week", weeks, format_func=lambda w: f"{stats.week_label(w)} (from {w})",
                       help="Latest week by default. " + definitions.tooltip("window"), key="f_end")
    length = sb.select_slider("Window length (weeks)", [1, 2, 4, 8, 12], value=4, key="f_weeks",
                              help=definitions.tooltip("window"))
    engines = sb.multiselect("Engines", config.ENGINES, default=config.ENGINES, key="f_engines",
                             help=definitions.tooltip("engine"))
    labels = dict(opts["groups"])
    groups = sb.multiselect("Prompt groups", list(labels), default=list(labels), key="f_groups",
                            format_func=lambda g: f"{g}. {labels[g]}")
    try:
        options, default = q(basis.perspective_options)
    except config_tables.ConfigError as e:   # a bad default perspective: no figure under an unintended "us"
        sb.error(str(e), icon=":material/error:")
        return e
    perspective = sb.selectbox("Perspective", options, key="f_perspective",
                               format_func=lambda b: "Our brands, as one" if b is None else
                               f"{b} (default)" if b == default else b,
                               help=definitions.tooltip("perspective"))
    f = basis.Filters(provider, end, length,
                  None if set(engines) == set(config.ENGINES) else tuple(engines),
                  None if set(groups) == set(labels) else tuple(groups))
    if perspective:
        f = q(_perspective, f, perspective)
    sb.caption(f"Window: {f.window.start} to {f.window.end} · previous: {f.previous().window.start} to "
               f"{f.previous().window.end}  \nPerspective: {perspective or 'our brands, as one'}"
               + (" (this instance's default)" if perspective and perspective == default else ""))
    return f


def _perspective(con, f, brand):
    return basis.with_perspective(con, f, brand)


# ---- Formats -------------------------------------------------------------------------------------------------------

def pct(x, digits=0):
    return "–" if x is None or pd.isna(x) else f"{x:.{digits}%}"


def pm(lo, hi):
    """'±5' (percentage points, half the interval's width)."""
    return "" if lo is None or pd.isna(lo) else f"±{(hi - lo) / 2 * 100:.0f}"


def rate_cell(r):
    """'62% ±5' text for a table cell ('62%' for a metric without an interval)."""
    if not r["n"]:
        return "–"
    return f"{r['rate']:.0%} {pm(r['lo'], r['hi'])}".strip()


ARROW = {"up": "▲", "down": "▼"}


def delta_text(r):
    """'-5 pts vs previous window' on a significant change, else None. The sign leads: Streamlit colours a delta red
    (and points its arrow down) only when the text starts with '-'."""
    if not r.get("change"):
        return None
    return f"{(r['rate'] - r['prev_rate']) * 100:+.0f} pts vs previous window"


def kpi(col, key, r, label=None, note=None):
    """A KPI tile: the rate ± its interval (none for the share metrics: metrics.NO_INTERVAL), n, a delta only on a
    significant change, greyed below n = 30."""
    d = definitions.METRICS.get(key)
    label = label or d.name
    with col:
        if r is None or not r["n"]:
            st.metric(label, "–", help=definitions.tooltip(key), border=True)
            st.caption("no answers in the window")
            return
        delta = delta_text(r)
        value = f"{r['rate']:.0%} {pm(r['lo'], r['hi'])}".strip()
        st.metric(label, value, delta, help=definitions.tooltip(key), border=True,
                  delta_color="normal" if delta else "off")
        small = f" · fewer than {stats.MIN_N}: read with care" if r["n"] < stats.MIN_N else ""
        st.caption(f"n = {int(r['n'])}{small}" + (f" · {note}" if note else ""))


def small_style(df, n_cols):
    """A Styler greying the cells whose matching n column is below 30 (n_cols: {display column: n column})."""
    def grey(row):
        return ["color: #8a8984; font-style: italic" if c in n_cols and row[n_cols[c]] < stats.MIN_N else ""
                for c in row.index]
    return df.style.apply(grey, axis=1)


# ---- Charts --------------------------------------------------------------------------------------------------------

def trend_chart(df, series, scale, title, annotations=None, y_title="Rate"):
    """Lines of `rate` per week for each `series`, with 95% bands, and vertical rules for annotations."""
    base = alt.Chart(df).encode(x=alt.X("week:T", title="Week of", axis=alt.Axis(format="%d %b", tickCount="week")),
                                color=alt.Color(f"{series}:N", scale=scale if scale is not None else
                                                alt.Scale(range=PALETTE), title=None,
                                                legend=alt.Legend(orient="bottom", columns=4)))
    band = base.mark_area(opacity=0.12).encode(y=alt.Y("lo:Q"), y2="hi:Q")
    line = base.mark_line(strokeWidth=2, point=alt.OverlayMarkDef(size=64)).encode(
        y=alt.Y("rate:Q", title=y_title, axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
        tooltip=[alt.Tooltip(f"{series}:N"), alt.Tooltip("week:T", title="week of"),
                 alt.Tooltip("rate:Q", format=".0%"), alt.Tooltip("lo:Q", format=".0%", title="95% low"),
                 alt.Tooltip("hi:Q", format=".0%", title="95% high"), alt.Tooltip("k:Q"), alt.Tooltip("n:Q")])
    layers = [band, line]
    if annotations is not None and len(annotations):
        layers.append(alt.Chart(annotations).mark_rule(strokeDash=[4, 3], color="#8a8984").encode(
            x="date:T", tooltip=["date:T", "engine:N", "text:N"]))
    st.markdown(f"**{title}**")
    st.altair_chart(alt.layer(*layers).properties(height=320), width="stretch")


def bar_ci(df, y, title=None, color=None, sort=None, height=None):
    """Horizontal bars of `rate` per `y` with 95% interval whiskers. height: pixels per bar."""
    enc_color = alt.value(PALETTE[0]) if color is None else color
    order = list(sort) if sort else df.sort_values("rate", ascending=False)[y].tolist()
    base = alt.Chart(df).encode(y=alt.Y(f"{y}:N", title=None, sort=order))
    bars = base.mark_bar(cornerRadiusEnd=4).encode(
        x=alt.X("rate:Q", title="Share of analysed items", axis=alt.Axis(format="%"), scale=alt.Scale(domain=[0, 1])),
        color=enc_color,
        tooltip=[alt.Tooltip(f"{y}:N"), alt.Tooltip("rate:Q", format=".0%"), alt.Tooltip("lo:Q", format=".0%",
                 title="95% low"), alt.Tooltip("hi:Q", format=".0%", title="95% high"), "k:Q", "n:Q"])
    whisk = base.mark_rule(color="#52514e").encode(x="lo:Q", x2="hi:Q")
    if title:
        st.markdown(f"**{title}**")
    # A categorical axis takes its height as a step per bar (a fixed height is not honoured by Streamlit here).
    st.altair_chart(alt.layer(bars, whisk).properties(height=alt.Step(height or 26)), width="stretch")


def not_evaluated(field_ok):
    """The 'not yet evaluated' label of an LLM figure (definitions: not_evaluated)."""
    if not field_ok:
        st.caption("⚠ LLM figure, not yet evaluated", help=definitions.tooltip("not_evaluated"))


def under_way_note(f):
    """The line saying that the figures don't count the collection under way yet, of the filters' provider (None: any)."""
    if line := q(health.under_way_line, f and f.provider):
        st.caption(f":material/hourglass_top: {line}")


def light_versions_note(f):
    """The line saying that the window's answers were read with different brands, labels or rules."""
    if (n := q(basis.light_versions, f)) > 1:
        st.caption(f":material/tune: This window's answers and pages were read with {n} versions of the brands, labels "
                   "or rules: an edit applies to new answers only (Configuration).")


def source_health_note(f):
    """A small note where an engine's figures are shown, for its collections in the window that lost their sources,
    can't be read or whose roles are unknown (storage/health.py): its citation figures read low there."""
    rows = q(health.flagged, f.provider, f.window.start, f.window.end, f.engines)
    if rows:
        st.caption(":material/link_off: **Source health:** " + "; ".join(
            f"{r['engine']}, collection of {schedule.minute(r['due_at'])}: {r['state']}, {health.figures(r)}"
            for r in rows)
            + ". That engine's citation figures in this window rest on fewer citations (Pipeline › Source health).")


# ---- Editing -------------------------------------------------------------------------------------------------------

def editor_form(key):
    """Who is editing (once per session): a name for the change log, and admin_password when one is set (.env or the
    environment). Returns the editor's name once accepted, else None (and shows the form)."""
    if st.session_state.get("editor"):
        st.caption(f"Editing as **{st.session_state['editor']}** 🔓")
        return st.session_state["editor"]
    password = config.secret("admin_password")
    with st.form(f"editor_{key}"):
        name = st.text_input("Your name (for the change log)")
        entered = st.text_input("Admin password", type="password") if password else None
        if not password:
            st.caption("No admin_password is set: anyone with the app password can make changes.")
        if st.form_submit_button("Unlock editing"):
            if not name.strip():
                st.error("A name is needed for the change log.")
            elif password and not hmac.compare_digest((entered or "").encode(), password.encode()):
                st.error("Wrong admin password.")
            else:
                st.session_state["editor"] = name.strip()
                st.rerun()
    return None


# ---- Explanations, examples, links between pages -------------------------------------------------------------------

PAGES = {}   # url path -> st.Page, filled by app.py, for links between pages (go())


def go(path, **state):
    """Open another page, with session state set first (e.g. the Examples page's preset)."""
    st.session_state.update(state)
    st.switch_page(PAGES[path])


def examples_button(label, preset, key):
    """A button opening the Examples page with this preset (see views/examples.py, PRESET keys)."""
    if "examples" in PAGES and st.button(label, key=key, icon=":material/format_list_bulleted:", type="tertiary"):
        go("examples", examples_preset=preset)


@st.cache_data(ttl=TTL, show_spinner=False)
def _trend_of(module, name, f, kwargs):
    fn = getattr(importlib.import_module(module), name)
    con = db.connect()
    try:
        return windows.trend(fn, con, f, **dict(kwargs))
    finally:
        con.close()


def q_trend_of(fn, f, **kwargs):
    """windows.trend() of any rate fn(con, f, by=(), **kwargs) (figures/metrics.py)."""
    return _trend_of(fn.__module__, fn.__name__, f, tuple(sorted(kwargs.items())))


def explain(analysis):
    """The analysis's explanations (setting `explain.<analysis>`): {field:
    {text, values: {value: text}, keys: {key: text}}}; {} when there are none."""
    return q(config_tables.checked_setting, f"explain.{analysis}") or {}


def explain_field(analysis, field, values=True):
    """A field's explanation as a caption, and its values' meanings in a small expander."""
    e = explain(analysis).get(field) or {}
    if e.get("text"):
        st.caption(e["text"])
    meanings = {**(e.get("values") or {})}
    keys = e.get("keys") or {}
    if values and (meanings or keys):
        with st.expander("What the values mean"):
            for v, t in meanings.items():
                st.markdown(f"- **{v}**: {t}")
            for k, t in keys.items():
                st.markdown(f"- `{k}`: {t}")


def prompts_radio(container, key):
    """Non-branded prompts (0, the default) or branded ones (1): never both, their figures are not comparable."""
    return container.radio("Prompts", [0, 1], format_func={0: "non-branded", 1: "branded"}.get, horizontal=True,
                           key=key, help=definitions.tooltip("non_branded"))


# ---- LLM analyses: perspective and coverage ---------------------------------------------------------------------------

def analysis_select(container, names, key):
    """An analysis selector: the main analysis (config_tables.main_analysis) first and labelled, the others after."""
    main = q(config_tables.main_analysis)
    names = sorted(names, key=lambda n: n != main)
    return container.selectbox("Analysis", names, key=key, format_func=lambda n: f"{n} (main)" if n == main else n)


def analysis_off(f, analysis):
    """Under a perspective the analysis is not about (metrics.analysis_applies): say so, show no figure, return True."""
    if q(metrics.analysis_applies, f, analysis):
        return False
    about = ", ".join(q(metrics.analysis_about, analysis))
    st.info(f"`{analysis}` reads how content presents {about}. Under the perspective {f.perspective} its figures "
            f"would mix in the prompts naming {about} (where {about} is the main recommendation by construction), so "
            f"none is shown here: set the perspective to our brands as one, or to {about}.",
            icon=":material/visibility_off:")
    return True


def naming_text(analysis):
    """' naming <brand>' (the analysis's trigger brands), or '' for an analysis of every item."""
    about = q(metrics.analysis_about, analysis)
    return f" naming {', '.join(about)}" if about else ""


def _n(n, word):
    return f"{n} {word}{'' if n == 1 else 's'}"


def llm_marks(df):
    """How far each LLM analysis is (operations/quality.py, llm_marks())."""
    if df.empty:
        return st.caption("No record needs an LLM analysis yet.")
    st.dataframe(df, hide_index=True, width="stretch", column_config={
        "state": st.column_config.TextColumn(help="Of the version each answer or page wants"),
        "with_rejection": st.column_config.NumberColumn(
            "with a rejected reply", help="A check (schema, quotes found in the text, brands) rejected a reply at least "
                                          "once; the job was retried on the next model"),
        "other_version": st.column_config.NumberColumn(
            "read from another version", help="The output in the figures is of another version than the one wanted"),
        "out_of_step": st.column_config.NumberColumn(
            "out of step", help="The output was made from what the answer or page no longer says (its text, or a brand "
                                "its prompt names)")})


def output_note(r):
    """What an output shown on its own says of itself (figures/answers.py, outputs())."""
    return (", no longer needed: in no figure" if not r["needed"] else "") + \
        (", made before this text was read as it is now" if r["out_of_step"] else "")


def _progress(cov, what):
    """': 178 done, 2 under way, 1 failed. 45 more wait for an OK on the Pipeline page. 12 were made with an earlier
    version.' of metrics.mark_counts()."""
    if not cov["needed"]:
        return ""
    states = cov["states"]
    text = ": all done." if set(states) == {"done"} else ": " + (", ".join(
        f"{n} {s}" for s, n in states.items() if s not in ("waiting for OK", "declined")) or "none done") + "."
    if n := states.get("waiting for OK"):
        text += f" {n} more {'waits' if n == 1 else 'wait'} for an OK on the Pipeline page."
    for day, n in cov["declined_on"].items():
        text += f" {n} {'was' if n == 1 else 'were'} not analysed: declined on {redo_requests.day(day)}."
    if n := cov["other_version"]:
        text += f" {n} {'was' if n == 1 else 'were'} made with an earlier version."
    if n := cov["out_of_step"]:
        text += f" {n} {'was' if n == 1 else 'were'} made before {what} was read as it is now."
    return text


def coverage_caption(analysis, cov, branded=0):
    """'181 answers naming <brand> need this analysis (of 319 answers to non-branded prompts): 178 done, 2 under way, 1
    failed. 12 were made with an earlier version.'"""
    n = cov["needed"]
    return (f"{_n(n, 'answer')}{naming_text(analysis)} need{'s' if n == 1 else ''} this analysis (of "
            f"{_n(cov['answers'], 'answer')} to {'branded' if branded else 'non-branded'} prompts)"
            + _progress(cov, "the answer"))


def page_coverage_caption(analysis, cov):
    """'520 cited pages naming <brand> need this analysis: 502 done, 18 under way.'"""
    n = cov["needed"]
    return (f"{_n(n, 'cited page')}{naming_text(analysis)} need{'s' if n == 1 else ''} this analysis"
            + _progress(cov, "the page"))
