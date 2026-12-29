"""Overview: are we visible, is it changing, against whom."""
import pandas as pd
import streamlit as st

from dashboard.views import common as c
from figures import basis, definitions, metrics, stats, windows
from figures import analyses as qa
from figures import sources as qs
from storage import config_tables


def _one(df, brand=None):
    if brand is not None:
        df = df[df["brand"] == brand]
    return df.iloc[0] if len(df) else None


def headline_analysis():
    """The main analysis (config_tables.main_analysis) if its report settings have a headline, else None."""
    name = c.q(config_tables.main_analysis)
    return name if name and (c.q(metrics.report, name) or {}).get("headline") else None


KPI_EXAMPLES = {   # metric -> the Examples page preset showing its numerator (basis.US: "us" in the current perspective)
    "visibility": {"kind": "brand", "brand": basis.US, "condition": "named"},
    "first_mention": {"kind": "brand", "brand": basis.US, "condition": "first"},
    "share_of_voice": {"kind": "brand", "brand": basis.US, "condition": "named"},
    "brand_supporting_citation_rate": {"kind": "citation", "scope": "supporting"},
    "domain_citation_rate": {"kind": "citation", "scope": "ours", "role": "cited"},
}


def explain_kpis(analysis, head):
    """What each tile counts, out of what, on which prompts; how to read ±, n and the arrow; links to examples."""
    with st.expander("What these numbers mean", icon=":material/help:"):
        st.markdown(
            "Each tile reads the **window** in the sidebar (whole weeks) on the **non-branded prompts** unless noted. "
            f"**±** is the 95% interval: the true rate is within it 19 times out of 20 (narrow with many answers); "
            f"share of voice has none (a brand counts among several in an answer). "
            f"**n** is how many items the rate is computed on. An **arrow** appears only when the change from the "
            f"previous window is statistically significant (p < {stats.ALPHA}) and both windows have at least "
            f"{stats.MIN_N} items; no arrow means no change that chance alone can't explain. **Perspective** (sidebar): "
            f"{definitions.TERMS['perspective'].short}")
        keys = ["visibility", "first_mention", "share_of_voice"] + (["headline_rate"] if analysis else []) + \
               ["brand_supporting_citation_rate", "ai_answer_rate"]
        for key in keys:
            d = definitions.METRICS[key]
            name = head.get("label", d.name) if key == "headline_rate" and head else d.name
            st.markdown(f"**{name}**: {d.short}  \nCounts *{d.numerator}*, out of *{d.denominator}*; prompts: "
                        f"{d.prompts}.")
            if key == "headline_rate" and analysis:
                c.examples_button(f"Examples: {head['field']} = {head['value']}",
                                  {"kind": "field", "analysis": analysis, "field": head["field"],
                                   "value": head["value"], "item_type": "answer", "branded": 0}, key=f"kpi_ex_{key}")
            elif key in KPI_EXAMPLES:
                c.examples_button(f"Examples: {d.name.lower()}", KPI_EXAMPLES[key], key=f"kpi_ex_{key}")


def setup_note(changes, key, tile=None):
    """The line saying that our own set-up changed between the two windows (windows.setup_changes() of metric `key`), if
    it did; `tile`: the one tile it is about."""
    if text := definitions.setup_text(changes, key):
        st.caption(":material/tune: " + (f"{tile}: " if tile else "") + text)


def render(f):
    st.title("Overview")
    st.caption(f"{f.window.label} · {f.provider} · non-branded prompts unless noted · perspective: "
               f"{f.perspective or 'our brands, as one'}")
    c.source_health_note(f)
    analysis = headline_analysis()
    off = analysis and not c.q(metrics.analysis_applies, f, analysis)   # a perspective the analysis is not about
    tiles = st.columns(6)
    c.kpi(tiles[0], "visibility", _one(c.q_compare("visibility", f, key_cols=["brand"], brands=[basis.us(f)])),
          note="our brands as one" if not f.perspective else f"perspective: {f.perspective}")
    c.kpi(tiles[1], "first_mention", _one(c.q_compare("first_mention", f, key_cols=["brand"], brands=[basis.us(f)])))
    c.kpi(tiles[2], "share_of_voice", _one(c.q_compare("share_of_voice", f, key_cols=["brand"], brands=[basis.us(f)])))
    if off:
        head = c.q(metrics.report, analysis)["headline"]
        about = ", ".join(c.q(metrics.analysis_about, analysis))
        tiles[3].info(f"{head.get('label', 'Headline rate')}: about {about} only, not shown under this perspective.")
    elif analysis:
        head = c.q(metrics.report, analysis)["headline"]
        cov = c.q(metrics.coverage, f, analysis)
        missing = cov["needed"] - cov["analysed"]
        c.kpi(tiles[3], "headline_rate", _one(c.q_compare("headline_rate", f, analysis=analysis)),
              label=f"{head.get('label', 'Headline rate')}*",
              note=f"of {cov['needed']} answers{c.naming_text(analysis)}"
                   + (f" ({missing} not analysed yet)" if missing else ""))
    else:
        tiles[3].info("No analysis has a headline (Configuration › Analyses).")
    fetched = c.q(qs.fetched, f)
    c.kpi(tiles[4], "brand_supporting_citation_rate", _one(c.q_compare("brand_supporting_citation_rate", f)),
          label="Brand-supporting citations", note=f"pages fetched {fetched['fetched']} of {fetched['pages']}")
    c.kpi(tiles[5], "ai_answer_rate", _one(c.q_compare("ai_answer_rate", f)), note="all prompts")
    setup = c.q(windows.setup_changes, f, "visibility")   # the same for every non-branded metric but the headline
    setup_note(setup, "visibility")
    if analysis and not off and (own := c.q(windows.setup_changes, f, "headline_rate", analysis)) != setup:
        setup_note(own, "headline_rate", head.get("label", "Headline rate"))
    if (own := c.q(windows.setup_changes, f, "ai_answer_rate")) != setup:
        setup_note(own, "ai_answer_rate", definitions.METRICS["ai_answer_rate"].name)
    if analysis and not off:
        c.not_evaluated(c.q(qa.evaluated, analysis, head["field"]) is not None)
    explain_kpis(analysis, head if analysis else None)

    # Visibility trend: our brands and the top 5 competitors of the window.
    top = c.q(metrics.top_competitors, f, 5)
    brands = [basis.us(f), *top]
    trend = c.q_trend("visibility", f, brands=brands)
    notes = c.q(windows.annotations, None, f.window.end)
    left, right = st.columns([3, 2])
    with left:
        if trend.empty:
            st.info("No answers yet.")
        else:
            c.trend_chart(trend, "brand", c.brand_scale(f, brands),
                          f"Visibility, {f.weeks}-week rolling, 95% bands", notes, y_title="Visibility")
            st.caption("Each point is the window of " f"{f.weeks} weeks ending that week. Dashed lines: annotations "
                       "(engine changes, analysis versions); hover for the text.",
                       help=definitions.tooltip("wilson"))
            with st.expander("Table"):
                st.dataframe(trend.assign(rate=lambda d: d.apply(c.rate_cell, axis=1))
                             .pivot(index="week", columns="brand", values="rate")[brands], width="stretch")

    # Engine × prompt group, our brands' visibility, greyed below n = 30.
    with right:
        st.markdown(f"**Visibility of {f.perspective or 'our brands'}, engine × prompt group**",
                    help=definitions.tooltip("small_n"))
        grid = c.q(metrics.visibility, f, by=("engine", "group_code"), brands=[basis.us(f)])
        if grid.empty:
            st.caption("No answers.")
        else:
            grid["cell"] = grid.apply(c.rate_cell, axis=1)
            cells = grid.pivot(index="engine", columns="group_code", values="cell")
            ns = grid.pivot(index="engine", columns="group_code", values="n").add_prefix("n_")
            both = cells.join(ns)
            st.dataframe(c.small_style(both, {g: f"n_{g}" for g in cells.columns}), width="stretch",
                         column_order=list(cells.columns))
            st.caption(f"Greyed: fewer than {stats.MIN_N} answers. Per cell: rate ± 95% interval.")

    # Per brand, with the previous window.
    st.markdown("**All tracked brands, this window vs the previous one**")
    v = c.q_compare("visibility", f, key_cols=["brand"])
    if len(v):
        names = tuple(v["brand"])   # every brand named in either window
        sov = c.q(metrics.share_of_voice, f, brands=names)[["brand", "rate"]].rename(columns={"rate": "sov"})
        fm = c.q(metrics.first_mention, f, brands=names)[["brand", "rate"]].rename(columns={"rate": "first"})
        t = v.merge(fm, on="brand", how="left").merge(sov, on="brand", how="left")
        t = t.sort_values(["k", "prev_k"], ascending=False)
        # The arrow only for us: across ~20 brands at p < 0.05, about one arrow would be chance (TERMS["change"]).
        arrow = t["change"].map(c.ARROW).where(t["brand"] == basis.us(f)).fillna("")
        st.dataframe(pd.DataFrame({
            "brand": t["brand"], "visibility": t.apply(c.rate_cell, axis=1),
            "change": arrow, "previous": t["prev_rate"].map(c.pct),
            "first mention": t["first"].map(c.pct), "share of voice": t["sov"].map(c.pct), "n": t["n"]}),
            hide_index=True, width="stretch",
            column_config={
                "visibility": st.column_config.TextColumn(help=definitions.tooltip("visibility")),
                "change": st.column_config.TextColumn(help=definitions.tooltip("change")),
                "first mention": st.column_config.TextColumn(help=definitions.tooltip("first_mention")),
                "share of voice": st.column_config.TextColumn(help=definitions.tooltip("share_of_voice"))})
        st.caption("Change: the arrow is shown for us only (testing every brand would give chance arrows); compare "
                   "with the previous window's rate.", help=definitions.tooltip("change"))
        setup_note(setup, "visibility")
    if analysis and not off:
        st.caption(f"* {head.get('label')}: from the LLM analysis `{analysis}`; "
                   + definitions.METRICS["headline_rate"].short)
