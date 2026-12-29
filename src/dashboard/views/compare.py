"""Compare analyses: two LLM analyses of the same items, field by field (agreement, counts side by side, the
disagreements with both quotes) and on cost per item (figures/compare.py). An operator's page: it judges models, it
reports no figure."""
import streamlit as st

import config
from dashboard.views import common as c
from dashboard.views.prompts import show_answer
from dashboard.views.sources import page_detail
from figures import analyses as qa
from figures import answers as qans
from figures import basis
from figures import compare as qcmp
from storage import config_tables

PAGE = 50   # disagreements shown at a time


def render(f):
    st.title("Compare analyses")
    names = sorted(set(c.q(qa.analyses)["name"]))
    if len(names) < 2:
        st.info("Only one LLM analysis: a second one (another folder of analyses/, e.g. the same questions on another "
                "model) switched on for some prompts makes this page useful, from the next collection on.")
        return
    main = c.q(config_tables.main_analysis)
    first = sorted(names, key=lambda n: n != main)
    cols = st.columns(4)
    label = lambda n: f"{n} (main)" if n == main else n
    a = cols[0].selectbox("Analysis A", first, key="cmp_a", format_func=label)
    b = cols[1].selectbox("Analysis B", [n for n in first if n != a], key="cmp_b", format_func=label)
    item_type = cols[2].radio("Items", ["answer", "page"], horizontal=True, key="cmp_type",
                              format_func=lambda t: t + "s")
    engine = cols[3].selectbox("Engine", [None, *config.ENGINES], key="cmp_engine",
                               format_func=lambda e: e or "all", disabled=item_type == "page")
    items, fields, others, table = c.q(qcmp.summary, basis.every_prompt(f), a, b, item_type, engine if item_type == "answer" else None)
    st.caption(f"{f.window.label} · {f.provider} · all prompts · the {len(items)} {item_type}s both analyses read "
               "(with an output of the current versions). Pages: the texts the window's citations were read with.")

    st.subheader("Cost per item")
    cost = c.q(qcmp.cost, (a, b), item_type)
    st.dataframe(cost, hide_index=True, width="stretch", column_config={
        "items": st.column_config.NumberColumn(help="Done jobs of the analysis's current version (all, not only the "
                                                    "window's)"),
        "input_median": st.column_config.NumberColumn("input (median)", format="%.0f"),
        "input_mean": st.column_config.NumberColumn("input (mean)", format="%.0f"),
        "output_median": st.column_config.NumberColumn("output (median)", format="%.0f",
                                                       help="Reasoning tokens included"),
        "output_mean": st.column_config.NumberColumn("output (mean)", format="%.0f"),
        "retried": st.column_config.NumberColumn(format="percent", help="Jobs needing more than one attempt"),
        "usd_per_item": st.column_config.NumberColumn("$ per item", format="%.5f",
                                                      help="From config.LLM_PRICES; empty when a model has no price"),
        "usd_per_100": st.column_config.NumberColumn("$ per 100", format="%.3f")})
    if items.empty:
        st.info("No item read by both analyses in this window: widen the window, or wait for a collection asked "
                "with both switched on.")
        return

    st.subheader("Agreement per field")
    st.dataframe(table, hide_index=True, width="stretch", column_config={
        "agreement": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1,
                                                     help="Items where both read the field the same (values: item × "
                                                          "value; lists of names: the same names, folded)")})
    if others:
        st.caption("Not compared (not in both schemas with the same shape): " + ", ".join(others) + ".")

    for name, r in fields.items():
        agree = "–" if r["agreement"] is None else f"{r['agreement']:.0%}"
        with st.expander(f"**{name}**: {agree} agreement, {len(r['disagreements'])} disagreements"):
            left, right = st.columns([3, 2])
            left.dataframe(r["counts"], hide_index=True, width="stretch")
            if r["confusion"] is not None:
                right.markdown("A's value (rows) × B's (columns)")
                right.dataframe(r["confusion"], width="stretch")
            d = r["disagreements"]
            if d.empty:
                continue
            shown = d.head(st.number_input("Show", PAGE, max(PAGE, len(d)), PAGE, PAGE, key=f"cmp_n_{name}")
                           if len(d) > PAGE else PAGE)
            cols_ = ["item", "key", "a", "quote_a", "b", "quote_b"]
            if item_type == "answer":
                cols_.insert(1, "engine")
            event = st.dataframe(shown[cols_], hide_index=True, width="stretch", on_select="rerun",
                                 selection_mode="single-row", key=f"cmp_d_{name}", column_config={
                                     "item": st.column_config.TextColumn(width="medium"),
                                     "a": st.column_config.TextColumn(f"A: {a}"),
                                     "quote_a": st.column_config.TextColumn("A's quote", width="medium"),
                                     "b": st.column_config.TextColumn(f"B: {b}"),
                                     "quote_b": st.column_config.TextColumn("B's quote", width="medium")})
            rows = event.selection.rows if event and event.selection else []
            if rows:
                row = shown.iloc[rows[0]]
                st.divider()
                if item_type == "answer":
                    show_answer(f, c.q(qans.answer, f, int(row["item_id"])), row["item"])
                else:
                    page_detail(f, int(row["page_id"]))
