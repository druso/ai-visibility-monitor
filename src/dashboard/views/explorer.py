"""Analysis explorer: any analysis, field by field, rendered from its schema."""
import streamlit as st

from dashboard import definitions
from dashboard.queries import analyses as qa
from dashboard.queries import metrics as m
from dashboard.views import common as c


def render(f):
    st.title("Analysis explorer")
    all_ = c.q(qa.analyses)
    if all_.empty:
        st.info("No analysis loaded yet (`python src/llm_analysis.py --list`).")
        return
    cols = st.columns(3)
    name = c.analysis_select(cols[0], all_["name"].unique().tolist(), "ex_analysis")
    if c.analysis_off(f, name):
        return
    mine = all_[all_["name"] == name]
    current = mine["version"].tolist()[-1:]
    version = cols[1].selectbox(
        "Version", [None, *reversed(mine["version"].tolist())], key="ex_version",
        format_func=lambda v: "the outputs that count" if v is None else
        f"{v} ({mine.set_index('version').loc[v, 'created_at'][:10]}" + (", current" if v in current else "") + ")",
        help="The figures read one output per item: the version set by hand for it, else the version made current last "
             "that it has. Choose a version to read its own outputs, whichever count.")
    item_type = cols[2].radio("Items", mine["applies_to"].iloc[-1], horizontal=True, key="ex_items",
                              format_func={"answer": "AI answers", "page": "cited pages"}.get)
    branded = c.prompts_radio(cols[2], "ex_prompts") if item_type == "answer" else 0
    n = c.q(qa.analysed, f, name, item_type, version=version, branded=branded)
    chosen = f" · {n} with an output of `{version}`" if version else ""
    if item_type == "answer":
        cov = c.q(m.coverage, f, name, branded=branded)
        st.caption(f"{f.window.label} · {c.coverage_caption(name, cov, branded)}{chosen}",
                   help=definitions.tooltip("coverage"))
    else:
        st.caption(f"{f.window.label} · {c.page_coverage_caption(name, c.q(qa.page_coverage, f, name))}{chosen}",
                   help=definitions.tooltip("coverage"))
    if not n:
        st.info("No analysed items for these filters.")
        return
    kw = {"item_type": item_type, "version": version, "branded": branded}
    for fld in c.q(qa.fields, name, version):
        st.divider()
        st.subheader(fld["name"])
        c.not_evaluated(c.q(qa.evaluated, name, fld["name"]) is not None)
        c.explain_field(name, fld["name"])
        c.examples_button(f"Examples of {fld['name']}", {"kind": "field", "analysis": name, "field": fld["name"],
                                                        "item_type": item_type, "branded": branded},
                          key=f"ex_explorer_{fld['name']}")
        if fld["kind"] == "enum":
            c.bar_ci(c.q(qa.distribution, f, name, fld["record"], fld["field"], values=fld["values"], **kw), "value")
        elif fld["kind"] == "occurrence":
            rates, q = c.q(qa.occurrence, f, name, fld["record"], fld["enum"], fld["quote"], values=fld["values"],
                           **kw)
            st.caption(f"Share of analysed items with at least one `{fld['enum']}` of each value.")
            c.bar_ci(rates, "value")
            if len(q):
                with st.expander(f"Quotes ({len(q)})"):
                    st.dataframe(q, hide_index=True, width="stretch")
        elif fld["kind"] == "stances":
            rates, q = c.q(qa.stances, f, name, fld["record"], fld["enum"], fld["quote"], keys=fld["keys"],
                           values=fld["values"], **kw)
            for v in fld["values"]:
                c.bar_ci(rates[rates["value"] == v], "key", f"`{fld['enum']}` = {v}", sort=fld["keys"])
            if len(q):
                with st.expander(f"Quotes ({len(q)})"):
                    st.dataframe(q, hide_index=True, width="stretch")
        else:
            top = c.q(qa.top_values, f, name, fld["record"], fld.get("field", ""), **kw)
            if top.empty:
                st.caption("No values.")
            else:
                st.dataframe(top.assign(share=top.apply(c.rate_cell, axis=1))[["value", "k", "share"]],
                             hide_index=True, width="stretch",
                             column_config={"k": st.column_config.NumberColumn("items")})
