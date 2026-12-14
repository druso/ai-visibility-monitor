"""Perception: how answers and cited pages present us, from an analysis's report settings (headline, tone, risks,
stances). Only analyses sharing a schema can be compared (e.g. a later competitor analysis)."""
import altair as alt
import streamlit as st

from dashboard import definitions
from dashboard.queries import analyses as qa
from dashboard.queries import metrics as m
from dashboard.views import common as c

ITEMS = {"answer": "AI answers", "page": "Cited pages"}


def _quotes(q, by, title, preset, item_type, uid, limit=6):
    """An expander of quotes per value, each group with a link to all its examples (the Examples page)."""
    if q.empty:
        return
    with st.expander(title):
        for v, g in q.groupby(by):
            v = v if isinstance(v, tuple) else (v,)
            st.markdown(f"**{' · '.join(map(str, v))}** ({len(g)})")
            for quote in g["quote"].drop_duplicates().head(limit):
                st.caption(f"“{quote}”")
            sel = dict(zip(["key", "value"] if len(v) == 2 else ["value"], v))
            c.examples_button(f"All {len(g)} examples", {**preset, **sel, "item_type": item_type},
                              key=f"ex_{uid}_{'_'.join(map(str, v))}")


def block(f, analysis, rep, item_type, branded=0):
    """The report for one item type: coverage, headline and tone, risks, stances; each section explained (setting
    explain.<analysis>) and linked to its examples."""
    uid = f"{item_type}{branded}"
    base = {"kind": "field", "analysis": analysis, "branded": branded}
    n = c.q(qa.analysed, f, analysis, item_type, branded=branded)
    if item_type == "answer":
        cov = c.q(m.coverage, f, analysis, branded=branded)
        st.caption(c.coverage_caption(analysis, cov, branded), help=definitions.tooltip("coverage"))
    else:
        st.caption(c.page_coverage_caption(analysis, c.q(qa.page_coverage, f, analysis)),
                   help=definitions.tooltip("coverage"))
    if not n:
        st.info("No analysed items in the window.")
        return
    fields = {x["name"]: x for x in qa.fields(c.q(qa.schema, analysis))}
    if head := rep.get("headline"):
        d = c.q(qa.distribution, f, analysis, "", head["field"], item_type=item_type, branded=branded,
                values=fields.get(head["field"], {}).get("values"))
        if item_type == "answer":
            r = c.q(m.headline_rate, f, analysis, branded=branded)
        else:    # pages: the same share, read off the distribution (analysed pages with the headline value)
            r = d[d["value"] == str(head["value"])]
        if len(r):
            st.metric(head.get("label", "Headline rate"), f"{r.iloc[0]['rate']:.0%} {c.pm(r.iloc[0]['lo'], r.iloc[0]['hi'])}",
                      help=definitions.tooltip("headline_rate"), border=True)
        st.markdown(f"**{head['field']}** (headline value: {head['value']})")
        c.explain_field(analysis, head["field"])
        c.bar_ci(d, "value")
        c.examples_button(f"Examples: {head['field']} = {head['value']}",
                          {**base, "field": head["field"], "value": head["value"], "item_type": item_type},
                          key=f"ex_{uid}_head")
    if tone := rep.get("tone"):
        d = c.q(qa.distribution, f, analysis, "", tone["field"], item_type=item_type, branded=branded,
                values=fields.get(tone["field"], {}).get("values"))
        st.markdown(f"**{tone['field']}**")
        c.explain_field(analysis, tone["field"])
        c.bar_ci(d, "value")
        c.examples_button(f"Examples by {tone['field']}", {**base, "field": tone["field"], "item_type": item_type},
                          key=f"ex_{uid}_tone")
    if risks := rep.get("risks"):
        rates, q = c.q(qa.occurrence, f, analysis, risks["field"], risks["enum"], risks.get("quote"),
                       item_type=item_type, branded=branded)
        if rates.empty:
            st.caption(f"No {risks['field']} found.")
        else:
            st.markdown(f"**{risks['field']}**: share of items raising each")
            c.explain_field(analysis, risks["field"])
            c.bar_ci(rates, "value")
            _quotes(q, "value", f"Quotes ({len(q)}) and examples", {**base, "field": risks["field"]}, item_type,
                    f"{uid}_risk")
    if stances := rep.get("stances"):
        spec = fields.get(stances["field"], {})
        rates, q = c.q(qa.stances, f, analysis, stances["field"], spec.get("enum", "stance"),
                       spec.get("quote", "quote"), keys=spec.get("keys"), item_type=item_type, branded=branded,
                       values=spec.get("values"))
        if len(rates):
            st.markdown(f"**{stances['field']}**: stance per value")
            c.explain_field(analysis, stances["field"])
            order = [v for v in ("positive", "negative", "none") if v in set(rates["value"])] + \
                    [v for v in rates["value"].unique() if v not in ("positive", "negative", "none")]
            colors = {"positive": c.PALETTE[2], "negative": c.PALETTE[1], "none": "#d9d8d4"}
            rates = rates.assign(rank=rates["value"].map({v: i for i, v in enumerate(order)}))
            chart = alt.Chart(rates).mark_bar().encode(
                y=alt.Y("key:N", title=None), x=alt.X("rate:Q", stack="normalize", axis=alt.Axis(format="%"),
                                                     title="Share of analysed items"),
                color=alt.Color("value:N", sort=order, scale=alt.Scale(domain=order,
                                range=[colors.get(v, c.OTHER) for v in order]), title=None,
                                legend=alt.Legend(orient="bottom")),
                order=alt.Order("rank:Q"),
                tooltip=["key:N", "value:N", alt.Tooltip("rate:Q", format=".0%"),
                         alt.Tooltip("lo:Q", format=".0%", title="95% low"),
                         alt.Tooltip("hi:Q", format=".0%", title="95% high"), "k:Q", "n:Q"])
            st.altair_chart(chart.properties(height=alt.Step(26)), width="stretch")
            _quotes(q, ["key", "value"], f"Quotes ({len(q)}) and examples", {**base, "field": stances["field"]},
                    item_type, f"{uid}_stance")


def render(f):
    st.title("Perception")
    names = [n for n in c.q(qa.analyses)["name"].unique() if c.q(m.report, n)]
    if not names:
        st.info("No analysis has report settings (Configuration › Analyses).")
        return
    analysis = c.analysis_select(st, names, "perception_analysis")
    if c.analysis_off(f, analysis):
        return
    rep = c.q(m.report, analysis)
    head = rep.get("headline", {})
    c.not_evaluated(c.q(qa.evaluated, analysis, head.get("field")) is not None)
    st.caption(f"{f.window.label} · {f.provider} · non-branded prompts · results with status ok only")
    cols = st.columns(2)
    for col, item_type in zip(cols, ITEMS):
        with col:
            st.subheader(ITEMS[item_type])
            block(f, analysis, rep, item_type)
    if head:
        trend = c.q_trend("headline_rate", f, analysis=analysis)
        if len(trend):
            c.trend_chart(trend.assign(series=head.get("label", "Headline rate")), "series",
                          None, f"{head.get('label', 'Headline rate')}, {f.weeks}-week rolling, answers",
                          c.q(m.annotations, None, f.window.end))
    st.divider()
    st.subheader("Brand description: branded prompts")
    st.caption("How engines describe us when asked about us by name. Not comparable with the figures above.")
    block(f, analysis, rep, "answer", branded=1)
