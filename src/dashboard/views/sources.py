"""Sources: who supplies the answers. Owner and type mix per engine, top domains and pages, the gap matrix, and a
page in detail."""
import altair as alt
import pandas as pd
import streamlit as st

import config
from dashboard import definitions
from dashboard.queries import metrics as m
from dashboard.queries import sources as qs
from dashboard.queries.answers import ROLES
from dashboard.views import common as c
from dashboard.views.overview import headline_analysis

ROLES_HELP = "Cited: a source mark or a link in the answer. Listed: a page the engine shows or found, but doesn't cite."
SHARE_HELP = {"cited": "Share of the answers citing any source",
              "listed": "Share of the answers with any listed source"}


def _us(f):
    return f.perspective or "one of our brands"


def mix_chart(mix):
    # Groups without a colour of their own (untracked brands' sites, resellers, those beyond the palette) fold into
    # "other" here; the table keeps them apart.
    mix = mix.assign(group=mix["group"].where(mix["group"].isin(list(c.GROUP_COLORS)), config.OTHER_GROUP))
    mix = mix.groupby(["engine", "group"], as_index=False)[["sites", "share"]].sum()
    order = [g for g in (*c.GROUP_COLORS, config.OTHER_GROUP) if g in set(mix["group"])]
    mix = mix.assign(group_rank=mix["group"].map({g: i for i, g in enumerate(order)}),
                     group=mix["group"].replace(c.OWNER_LABELS))
    labels = [c.OWNER_LABELS.get(g, g) for g in order]
    st.altair_chart(alt.Chart(mix).mark_bar().encode(
        y=alt.Y("engine:N", title=None),
        x=alt.X("share:Q", stack="normalize", axis=alt.Axis(format="%"), title="Share of cited sites"),
        color=alt.Color("group:N", sort=labels, title=None, legend=alt.Legend(orient="bottom"),
                        scale=alt.Scale(domain=labels, range=[c.GROUP_COLORS.get(g, c.OTHER) for g in order])),
        order=alt.Order("group_rank:Q"),
        tooltip=["engine:N", "group:N", "sites:Q", alt.Tooltip("share:Q", format=".0%")]
    ).properties(height=alt.Step(34)), width="stretch")


def page_detail(f, page_id):
    d = c.q(qs.page, f, page_id)
    p, ctx = d["page"], d["context"]
    st.markdown(f"**[{p['url']}]({p['url']})** · status {p['status'] or 'not fetched'}")
    c.examples_button("All answers citing this page, and their share over time",
                      {"kind": "citation", "scope": "page", "page_id": int(page_id)}, key=f"ex_page_{page_id}")
    if d["facts"]:
        fx = d["facts"]
        st.caption(f"{fx['page_type']} · {fx['words'] or '?'} words · {fx.get('tracked_brands', 0)} tracked brands"
                   + (f" · names {_us(f)}" if fx.get("names_us") else "")
                   + (f" · {_us(f)} named first" if fx.get("us_first") else ""))
    if not ctx:
        st.caption("Not fetched: no text, brands or analysis yet.")
        return
    if p["last_error"] and p["last_fetched"] > (p["checked_at"] or ""):   # not when it was only put off
        st.caption(f"The last fetch, on {p['last_fetched'][:10]}, gave no text: the page keeps the one it had. "
                   f"Latest reason noted: {p['last_error']}.")
    st.markdown("Brands on the page: " + (" → ".join(b["name"] for b in ctx["brands"]) or "_none_"))
    for r in d["results"]:
        with st.expander(f"LLM analysis `{r['analysis']}` ({r['model']}{c.output_note(r)})"):
            c.not_evaluated(False)
            st.json(r["output"], expanded=1)
    srcs = pd.DataFrame(ctx["sources"])
    if len(srcs):
        st.markdown(f"Used by **{srcs['answer_id'].nunique()}** answers ({', '.join(sorted(srcs['engine'].unique()))})")
        passages = pd.DataFrame([{"passage quoted by the engine": q["quote"],
                                  "found on the page": q["found_at_answer"]}
                                 for s in ctx["sources"] for q in s["page_quotes"]]).drop_duplicates()
        if len(passages):
            st.dataframe(passages, hide_index=True, width="stretch")
        backs = pd.DataFrame([{"engine": s["engine"], "answer text it backs": q}
                              for s in ctx["sources"] for q in s["answer_quotes"]]).drop_duplicates()
        if len(backs):
            st.dataframe(backs, hide_index=True, width="stretch")
        dates = {v["id"]: v["fetched_at"][:10] for v in ctx["versions"]}
        srcs["read with the text of"] = [dates[s["text_id"]] if s["text_id"] else "waits for a fetch"
                                         for s in ctx["sources"]]
        st.dataframe(srcs[["collected_on", "provider", "engine", "prompt_number", "prompt", "role", "linked", "rank",
                           "read with the text of"]], hide_index=True, width="stretch")
    st.markdown("The page's texts" if len(ctx["versions"]) > 1 else "The page's text")
    st.dataframe(page_texts(ctx), hide_index=True, width="stretch")
    with st.expander("Page text"):
        st.markdown(ctx["version"]["text_md"] or "_no text extracted_")


def page_texts(ctx):
    """The page's texts, and those of other addresses that its citations were read with, the latest first: the address,
    when each was first fetched, its words, how many citations were read with it, and which one is the current one."""
    read = pd.Series([s["text_id"] for s in ctx["sources"] if s["role"] == "cited"], dtype=object).value_counts()
    return pd.DataFrame([{"address": v["url"], "first fetched": v["fetched_at"][:10], "words": v["word_count"],
                          "citations read with it": int(read.get(v["id"], 0)),
                          "current": v["id"] == ctx["page"]["current_text_id"]} for v in reversed(ctx["versions"])])


def gap_table(f, gap):
    """The gap matrix as a grid, page × brand, the columns of the brands that are us highlighted."""
    brand_order = gap.dropna(subset=["first_pos"]).groupby("brand").size().sort_values(ascending=False).index
    ours = set(gap.loc[m.is_ours(f, gap["brand"], gap["kind"]), "brand"])
    grid = gap.pivot_table(index=["url", "answers"], columns="brand", values="first_pos", aggfunc="first")
    grid = grid.reindex(columns=[b for b in brand_order]).sort_index(level="answers", ascending=False)
    return grid.style.format("{:.0f}", na_rep="").apply(
        lambda col: ["background-color: rgba(42,120,214,.15)" if col.name in ours else "" for _ in col])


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
        named = mix.assign(share=mix["share"].map(c.pct), group=mix["group"].replace(c.OWNER_LABELS))
        st.dataframe(named.pivot(index="group", columns="engine", values="share"), width="stretch")

    role = st.radio("Sources", list(ROLES), horizontal=True, key="src_role", help=ROLES_HELP)
    left, right = st.columns([2, 3])
    with left:
        st.markdown("**Top domains** (select one for its answers)")
        dom = c.q(qs.top_domains, f, 30, (role,))
        devent = st.dataframe(dom.assign(share=dom["share"].map(c.pct), owner=dom["owner"].replace(c.OWNER_LABELS)),
                              hide_index=True, width="stretch",
                              on_select="rerun", selection_mode="single-row", key="top_domains",
                              column_config={
                                  "answers": st.column_config.NumberColumn(help="Answers using a page of the domain"),
                                  "share": st.column_config.TextColumn(help=SHARE_HELP[role]),
                                  "group": st.column_config.TextColumn(help=definitions.tooltip("type_group"))})
        drows = devent.selection.rows if devent and devent.selection else []
        if drows:
            d = dom.iloc[drows[0]]["domain"]
            c.examples_button(f"All answers citing {d}, and their share over time",
                              {"kind": "citation", "scope": "domain", "domain": d,
                               "role": role}, key="ex_domain_btn")
    with right:
        st.markdown("**Top pages** (select one for its detail)")
        analysis = headline_analysis()
        pages = c.q(qs.top_pages, f, 50, (role,), analysis)
        cols = ["url", "owner", "group", "page_type", "answers", "prompts", "engines", "age_days", "names_us"] + \
               (["headline"] if "headline" in pages.columns else [])
        event = st.dataframe(pages[cols].assign(owner=pages["owner"].replace(c.OWNER_LABELS)), hide_index=True,
                             width="stretch", on_select="rerun", selection_mode="single-row", key="top_pages",
                             column_config={
                                 "url": st.column_config.LinkColumn(width="medium"),
                                 "age_days": st.column_config.NumberColumn("age (days)", help="From the page's "
                                                                           "published date to the latest answer"),
                                 "names_us": st.column_config.CheckboxColumn("names us", help="Its text, as "
                                                                             f"the answers read it, names {_us(f)}"),
                                 "headline": st.column_config.TextColumn("our prominence", help="The page analysis's "
                                                                         "headline field")})
    rows = event.selection.rows if event and event.selection else []
    if rows:
        st.subheader("Page detail")
        page_detail(f, int(pages.iloc[rows[0]]["page_id"]))

    st.subheader("Gap matrix")
    st.caption("The most cited third-party pages (fetched) × the tracked brands they name: a page naming competitors "
               "but not us is a gap. Cell = the brand's position on the page.")
    gap = c.q(qs.gap_matrix, f, 20)
    if gap.empty:
        st.caption("No fetched third-party pages yet.")
    else:
        st.dataframe(gap_table(f, gap), width="stretch")
