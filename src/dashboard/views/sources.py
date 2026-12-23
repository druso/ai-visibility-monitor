"""Sources: who supplies the answers. Owner and type mix per engine, top domains and pages, the gap matrix, and a
page in detail."""
import altair as alt
import pandas as pd
import streamlit as st

from dashboard import definitions
from dashboard.queries import sources as qs
from dashboard.views import common as c
from dashboard.views.overview import headline_analysis

TYPES = {"cited and inline": ("cited", "inline"), "cited": ("cited",), "inline": ("inline",), "listed": ("listed",)}


def mix_chart(mix):
    # Groups without a colour of their own (untracked brands' sites, resellers, other) fold into "other" here; the
    # table keeps them apart.
    mix = mix.assign(group=mix["group"].where(~mix["group"].isin(["untracked brand site", "reseller"]), "other"))
    mix = mix.groupby(["engine", "group"], as_index=False)[["sites", "share"]].sum()
    order = [g for g in c.GROUP_ORDER if g in set(mix["group"])]
    colors = {"ours": c.PALETTE[0], "competitor": c.PALETTE[1], "editorial": c.PALETTE[2], "review": c.PALETTE[3],
              "forum": c.PALETTE[4], "social": c.PALETTE[5], "reference": c.PALETTE[6], "commerce": c.PALETTE[7]}
    mix = mix.assign(group_rank=mix["group"].map({g: i for i, g in enumerate(order)}))
    st.altair_chart(alt.Chart(mix).mark_bar().encode(
        y=alt.Y("engine:N", title=None),
        x=alt.X("share:Q", stack="normalize", axis=alt.Axis(format="%"), title="Share of cited sites"),
        color=alt.Color("group:N", sort=order, title=None, legend=alt.Legend(orient="bottom"),
                        scale=alt.Scale(domain=order, range=[colors.get(g, c.OTHER) for g in order])),
        order=alt.Order("group_rank:Q"),
        tooltip=["engine:N", "group:N", "sites:Q", alt.Tooltip("share:Q", format=".0%")]
    ).properties(height=alt.Step(34)), width="stretch")


def page_detail(page_id):
    d = c.q(qs.page, page_id)
    p, ctx = d["page"], d["context"]
    st.markdown(f"**[{p['url']}]({p['url']})** · status {p['status'] or 'not fetched'}")
    c.examples_button("All answers citing this page, and their share over time",
                      {"kind": "citation", "scope": "page", "page_id": int(page_id)}, key=f"ex_page_{page_id}")
    if d["facts"]:
        fx = d["facts"]
        st.caption(f"{fx['page_type']} · {fx['words'] or '?'} words · {fx['n_brands'] or 0} tracked brands"
                   + (" · names us" if fx["names_ours"] else "") + (" · we are named first" if fx["ours_first"] else ""))
    if not ctx:
        st.caption("Not fetched: no text, brands or analysis yet.")
        return
    st.markdown("Brands on the page: " + (" → ".join(b["name"] for b in ctx["brands"]) or "_none_"))
    for r in d["results"]:
        with st.expander(f"LLM analysis `{r['analysis']}` ({r['status']})"):
            c.not_evaluated(False)
            st.json(r["output"], expanded=1)
    srcs = pd.DataFrame(ctx["sources"])
    if len(srcs):
        st.markdown(f"Used by **{srcs['response_id'].nunique()}** answers ({', '.join(sorted(srcs['engine'].unique()))})")
        passages = pd.DataFrame([{"passage quoted by the engine": q["quote"], "on this version": q["found"],
                                  "on the version the engine saw": q["found_at_answer"]}
                                 for s in ctx["sources"] for q in s["page_quotes"]]).drop_duplicates()
        if len(passages):
            st.dataframe(passages, hide_index=True, width="stretch")
        backs = pd.DataFrame([{"engine": s["engine"], "answer text it backs": q}
                              for s in ctx["sources"] for q in s["answer_quotes"]]).drop_duplicates()
        if len(backs):
            st.dataframe(backs, hide_index=True, width="stretch")
        st.dataframe(srcs[["run_date", "provider", "engine", "prompt_number", "prompt", "source_type", "rank"]],
                     hide_index=True, width="stretch")
    with st.expander("Page text"):
        st.markdown(ctx["version"]["text_md"] or "_no text extracted_")


def render(f):
    st.title("Sources")
    st.caption(f"{f.window.label} · {f.provider} · sources of answered non-branded answers")
    c.source_health_note(f)
    mix = c.q(qs.mix, f)
    if mix.empty:
        st.info("No sources in the window.")
        return
    st.markdown("**Who is cited: owner, and the kind of third-party site**", help=definitions.tooltip("type_group"))
    mix_chart(mix)
    with st.expander("Table"):
        st.dataframe(mix.assign(share=mix["share"].map(c.pct)).pivot(index="group", columns="engine", values="share"),
                     width="stretch")

    types = TYPES[st.radio("Source types", list(TYPES), horizontal=True, key="src_types",
                           help="Cited: the engine's source list. Inline: links in the answer text. Listed: "
                                "Gemini's Sources panel, not cited in the answer.")]
    left, right = st.columns([2, 3])
    with left:
        st.markdown("**Top domains** (select one for its answers)")
        dom = c.q(qs.top_domains, f, 30, types)
        devent = st.dataframe(dom.assign(share=dom["share"].map(c.pct)), hide_index=True, width="stretch",
                              on_select="rerun", selection_mode="single-row", key="top_domains",
                              column_config={
                                  "answers": st.column_config.NumberColumn(help="Answers using a page of the domain"),
                                  "share": st.column_config.TextColumn(help="Share of the window's answered "
                                                                            "non-branded answers"),
                                  "group": st.column_config.TextColumn(help=definitions.tooltip("type_group"))})
        drows = devent.selection.rows if devent and devent.selection else []
        if drows:
            d = dom.iloc[drows[0]]["domain"]
            c.examples_button(f"All answers citing {d}, and their share over time",
                              {"kind": "citation", "scope": "domain", "domain": d,
                               "types": next(k for k, v in TYPES.items() if v == types)}, key="ex_domain_btn")
    with right:
        st.markdown("**Top pages** (select one for its detail)")
        analysis = headline_analysis()
        pages = c.q(qs.top_pages, f, 50, types, analysis)
        cols = ["url", "owner", "group", "page_type", "answers", "prompts", "engines", "age_days", "names_ours"] + \
               (["headline"] if "headline" in pages.columns else [])
        event = st.dataframe(pages[cols], hide_index=True, width="stretch", on_select="rerun",
                             selection_mode="single-row", key="top_pages",
                             column_config={
                                 "url": st.column_config.LinkColumn(width="medium"),
                                 "age_days": st.column_config.NumberColumn("age (days)", help="From the page's "
                                                                           "published date to the latest answer"),
                                 "names_ours": st.column_config.CheckboxColumn("names us", help="Its current fetched "
                                                                               "version names one of our brands"),
                                 "headline": st.column_config.TextColumn("our prominence", help="The page analysis's "
                                                                         "headline field")})
    rows = event.selection.rows if event and event.selection else []
    if rows:
        st.subheader("Page detail")
        page_detail(int(pages.iloc[rows[0]]["page_id"]))

    st.subheader("Gap matrix")
    st.caption("The most cited third-party pages (fetched) × the tracked brands they name: a page naming competitors "
               "but not us is a gap. Cell = the brand's position on the page.")
    gap = c.q(qs.gap_matrix, f, 20)
    if gap.empty:
        st.caption("No fetched third-party pages yet.")
    else:
        brand_order = gap.dropna(subset=["first_pos"]).groupby("brand").size().sort_values(ascending=False).index
        ours = set(gap.loc[gap["kind"] != "competitor", "brand"])
        grid = gap.pivot_table(index=["url", "answers"], columns="brand", values="first_pos", aggfunc="first")
        grid = grid.reindex(columns=[b for b in brand_order]).sort_index(level="answers", ascending=False)
        st.dataframe(grid.style.format("{:.0f}", na_rep="").apply(
            lambda col: ["background-color: rgba(42,120,214,.15)" if col.name in ours else "" for _ in col]),
            width="stretch")
