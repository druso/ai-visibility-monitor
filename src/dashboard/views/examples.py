"""Examples: the raw answers, pages and quotes behind a figure, and the figure week by week (queries/evidence.py).

Other pages open it preset with common.examples_button(label, preset): preset keys are those of PRESET below (kind
plus the kind's fields), set into the widgets' session state before they are drawn.
"""
from dataclasses import replace

import streamlit as st

from dashboard import definitions
from dashboard.queries import analyses as qa
from dashboard.queries import answers as qans
from dashboard.queries import evidence as ev
from dashboard.queries import metrics as m
from dashboard.queries import sources as qs
from dashboard.views import common as c
from dashboard.views.prompts import show_answer
from dashboard.views.sources import TYPES, page_detail
from storage import config_tables

KINDS = {"brand": "A brand in AI answers", "field": "An LLM analysis value", "citation": "Citations"}
ITEMS = {"answer": "AI answers", "page": "Cited pages"}
# Preset key -> widget key.
PRESET = {"kind": "ex_kind", "brand": "ex_brand", "condition": "ex_condition", "branded": "ex_branded",
          "analysis": "ex_analysis", "field": "ex_field", "key": "ex_key", "value": "ex_value",
          "item_type": "ex_item_type", "scope": "ex_scope", "domain": "ex_domain", "page_id": "ex_page",
          "types": "ex_types"}


def apply_preset(f):
    preset = st.session_state.pop("examples_preset", None)
    for k, v in (preset or {}).items():
        st.session_state[PRESET[k]] = m.us(f) if (k, v) == ("brand", m.US) else v


def figure(label, total, help_text):
    """The window's figure for the selection: rate ± interval, k of n."""
    r = total.iloc[0] if len(total) else None
    if r is None or not r["n"]:
        st.metric(label, "–", help=help_text, border=True)
        return
    st.metric(label, f"{r['rate']:.0%} {c.pm(r['lo'], r['hi'])}", help=help_text, border=True)
    st.caption(f"{int(r['k'])} of {int(r['n'])} · {definitions.tooltip('wilson')}")


def over_time(fn, f, label, **kw):
    """The figure week by week: rolled over the window's length, or each week alone."""
    how = st.radio("Over time", [f"{f.weeks}-week rolling", "each week alone"], horizontal=True, key="ex_roll",
                   help=definitions.tooltip("window"))
    g = f if how.endswith("rolling") else replace(f, weeks=1)
    t = c.q_trend_of(fn, g, **kw)
    if t.empty or not t["n"].sum():
        st.caption("No data over time.")
        return
    c.trend_chart(t.assign(series=label), "series", None, f"{label}, {how}", c.q(m.annotations, None, f.window.end))
    if t["week"].nunique() < 3:
        st.caption("Few weeks of data yet: the line fills in as weekly collections come in.")


def table(df, cols, kind, key, column_config=None):
    """The examples, selectable (a row opens its answer or page below), with a CSV download."""
    st.markdown(f"**{len(df)} examples** (select a row to open it)")
    event = st.dataframe(df[cols], hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                         key=key, column_config=column_config or {})
    st.download_button("Download CSV", df.to_csv(index=False).encode(), file_name=f"examples_{kind}.csv",
                       mime="text/csv", icon=":material/download:")
    rows = event.selection.rows if event and event.selection else []
    return df.iloc[rows[0]] if rows else None


def open_item(row, item_type="answer"):
    st.divider()
    if item_type == "answer":
        show_answer(c.q(qans.answer, int(row["response_id"])), f"#{row['number']} {row['prompt']}")
    else:
        page_detail(int(row["page_id"]))


ANSWER_CONFIG = {"number": st.column_config.NumberColumn("#", width="small"),
                 "prompt": st.column_config.TextColumn(width="medium"),
                 "run_date": st.column_config.TextColumn("date")}


# ---- The three kinds ------------------------------------------------------------------------------------------------

def brand(f):
    label = m.us(f)
    names = [label, *[b["name"] for b in c.q(config_tables.brands) if b["name"] != label]]
    cols = st.columns(3)
    b = cols[0].selectbox("Brand", names, key="ex_brand", help=definitions.tooltip("us"))
    cond = cols[1].selectbox("Answers that…", list(ev.BRAND_CONDITIONS), format_func=ev.BRAND_CONDITIONS.get,
                             key="ex_condition")
    branded = cols[2].radio("Prompts", [0, 1], format_func={0: "non-branded", 1: "branded"}.get, horizontal=True,
                            key="ex_branded", help=definitions.tooltip("non_branded"))
    key = {"named": "visibility", "first": "first_mention", "not_named": "visibility"}[cond]
    label = {"named": f"Visibility of {b}", "first": f"First-mention rate of {b}",
             "not_named": f"Answers not naming {b}"}[cond]
    st.caption(definitions.METRICS[key].short + " " + definitions.tooltip("false_match"))
    figure(label, c.q(ev.brand_weekly, f, b, cond, by=(), branded=branded), definitions.tooltip(key))
    over_time(ev.brand_weekly, f, label, brand=b, condition=cond, branded=branded)
    df = c.q(ev.brand_answers, f, b, cond, branded)
    row = table(df, ["run_date", "engine", "number", "prompt", "position", "brands", "snippet"], "brand", "ex_brand_t",
                {**ANSWER_CONFIG, "position": st.column_config.NumberColumn(help="1 = the first tracked brand named"),
                 "brands": st.column_config.TextColumn("brands in order", width="medium"),
                 "snippet": st.column_config.TextColumn("text around the first match", width="large")})
    if row is not None:
        open_item(row)


def field(f):
    names = c.q(qa.analyses)["name"].unique().tolist()
    if not names:
        st.info("No LLM analysis yet.")
        return
    cols = st.columns(4)
    analysis = c.analysis_select(cols[0], names, "ex_analysis")
    if c.analysis_off(f, analysis):
        return
    fields = qa.fields(c.q(qa.schema, analysis))
    by_name = {x["name"]: x for x in fields}
    name = cols[1].selectbox("Field", list(by_name), key="ex_field")
    fld = by_name[name]
    key = None
    if fld["kind"] == "stances":
        key = cols[2].selectbox("Value of", fld["keys"], key="ex_key")
    item_type = cols[3].radio("Items", list(ITEMS), format_func=ITEMS.get, horizontal=True, key="ex_item_type")
    branded = 0
    if item_type == "answer":
        branded = cols[3].radio("Prompts", [0, 1], format_func={0: "non-branded", 1: "branded"}.get,
                                horizontal=True, key="ex_branded", help=definitions.tooltip("non_branded"))
    if fld["kind"] in ("enum", "occurrence", "stances"):
        values = fld["values"]
    else:
        top = c.q(qa.top_values, f, analysis, fld["record"], fld.get("field", ""), item_type=item_type)
        values = top["value"].tolist()
        if not values:
            st.info("No values for this field in the window.")
            return
    if st.session_state.get("ex_value") not in values:
        st.session_state.pop("ex_value", None)
    value = st.selectbox("Value", values, key="ex_value")
    record = fld["record"]
    if fld["kind"] == "stances":
        path, quote = f"{key}.{fld['enum']}", f"{key}.{fld['quote']}" if fld.get("quote") else None
    elif fld["kind"] == "occurrence":
        path, quote = fld["enum"], fld.get("quote")
    else:
        path, quote = fld.get("field", ""), None
    c.not_evaluated(c.q(qa.evaluated, analysis, name) is not None)
    c.explain_field(analysis, name)
    e = c.explain(analysis).get(name) or {}
    if key and (e.get("keys") or {}).get(key):
        st.caption(f"`{key}`: {e['keys'][key]}")
    label = f"{name}{'.' + key if key else ''} = {value}"
    if item_type == "answer":
        figure(f"Answers with {label}", c.q(ev.field_weekly, f, analysis, record, path, value, by=(),
                                             branded=branded),
               "Share of analysed answers (status ok) whose analysis gave this value.")
        over_time(ev.field_weekly, f, f"Answers with {label}", analysis=analysis, record=record, field=path,
                  value=value, branded=branded)
    df = c.q(ev.field_items, f, analysis, record, path, value, quote, item_type, branded)
    if item_type == "page":
        n = c.q(qa.analysed, f, analysis, "page")
        st.metric(f"Cited pages with {label}", f"{df['item_id'].nunique()} of {n}", border=True,
                  help="Analysed pages (current version) cited or linked by the window's answers.")
        st.caption("A page has no date of its own (it is fetched once; refetched only by hand), so there is no "
                   "trend: the answers citing a page are on the Citations tab.")
    if item_type == "answer":
        row = table(df, ["run_date", "engine", "number", "prompt", "quote"], "field", "ex_field_t",
                    {**ANSWER_CONFIG, "quote": st.column_config.TextColumn("quote (the model's evidence)",
                                                                         width="large")})
    else:
        row = table(df, ["domain", "title", "url", "quote"], "field", "ex_field_t",
                    {"url": st.column_config.LinkColumn(width="medium"),
                     "quote": st.column_config.TextColumn("quote (the model's evidence)", width="large")})
    if row is not None:
        open_item(row, item_type)


def citation(f):
    cols = st.columns(3)
    scope = cols[0].selectbox("Answers citing…", list(ev.CITATION_SCOPES), format_func=ev.CITATION_SCOPES.get,
                              key="ex_scope")
    types_label = cols[2].selectbox("Source types", list(TYPES), key="ex_types",
                                    help="Cited: the engine's source list. Inline: links in the answer text. "
                                         "Listed: Gemini's Sources panel, not cited in the answer.")
    types = TYPES[types_label]
    value = None
    if scope == "domain":
        doms = c.q(qs.top_domains, f, 200, types)["domain"].tolist()
        if st.session_state.get("ex_domain") not in doms and st.session_state.get("ex_domain"):
            doms = [st.session_state["ex_domain"], *doms]
        value = cols[1].selectbox("Domain", doms, key="ex_domain") if doms else None
    elif scope == "page":
        pages = c.q(qs.top_pages, f, 200, types)
        ids = pages["page_id"].astype(int).tolist()
        if st.session_state.get("ex_page") not in ids and st.session_state.get("ex_page"):
            ids = [st.session_state["ex_page"], *ids]
        urls = dict(zip(pages["page_id"].astype(int), pages["url"]))
        value = cols[1].selectbox("Page", ids, format_func=lambda i: urls.get(i, f"page {i}"), key="ex_page") \
            if ids else None
    if scope in ("domain", "page") and value is None:
        st.info("Nothing cited in the window.")
        return
    label = f"Answers citing {ev.CITATION_SCOPES[scope] if value is None else value if scope == 'domain' else 'this page'}"
    st.caption({"ours": definitions.METRICS["domain_citation_rate"].short,
                "supporting": definitions.METRICS["brand_supporting_citation_rate"].short}.get(
        scope, "Share of answers with a source of these types that cite it.") +
        " One row per answer × page; 'backs' is the answer text the engine attributes to the page (Gemini).")
    figure(label, c.q(ev.citation_weekly, f, scope, value, types, by=()),
           "Answered non-branded answers with a source of these types; k = those citing it.")
    over_time(ev.citation_weekly, f, label, scope=scope, value=value, types=types)
    df = c.q(ev.citations, f, scope, value, types)
    row = table(df, ["run_date", "engine", "number", "prompt", "url", "owner", "type_group", "source_type", "rank",
                     "backs"], "citation", "ex_cit_t",
                {**ANSWER_CONFIG, "url": st.column_config.LinkColumn("page", width="medium"),
                 "type_group": st.column_config.TextColumn("site type", help=definitions.tooltip("type_group")),
                 "rank": st.column_config.NumberColumn(help="Position of the page in that source list"),
                 "backs": st.column_config.TextColumn("answer text it backs", width="large")})
    if row is not None:
        open_item(row)
        with st.expander(f"The cited page: {row['url']}"):
            page_detail(int(row["page_id"]))


def render(f):
    st.title("Examples")
    st.caption(f"{f.window.label} · {f.provider} · the raw answers, pages and quotes behind a figure, and the figure "
               "week by week. Pick what to look at; select a row to read it.")
    apply_preset(f)
    kind = st.radio("Examples of", list(KINDS), format_func=KINDS.get, horizontal=True, key="ex_kind")
    {"brand": brand, "field": field, "citation": citation}[kind](f)
