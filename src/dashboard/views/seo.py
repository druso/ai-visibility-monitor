"""SEO vs AI: where Google's organic ranking and the AI Overview's citations differ. The two are never summed into
one figure."""
import streamlit as st

from dashboard.queries import answers as qa
from dashboard.queries import seo
from dashboard.views import common as c
from storage import config_tables


def render(f):
    st.title("SEO vs AI")
    top = c.q(config_tables.actions_settings)["organic_top"]
    st.caption(f"{f.window.label} · {f.provider} · Google searches of the AI Overview engine, all prompts. 'Ranks' = "
               f"one of our sites in the organic top {top} (Configuration › Actions); 'cited' = the AI Overview "
               "cites one of our sites. A search with no AI Overview counts as not cited.")
    quad = c.q(seo.quadrants, f)
    if quad.empty:
        st.info("No Google searches in the window.")
        return
    order = list(seo.QUADRANTS.values())
    totals = quad.groupby("quadrant")["searches"].sum().reindex(order, fill_value=0)
    cols = st.columns(4)
    for col, (name, n) in zip(cols, totals.items()):
        col.metric(name, int(n), help=f"Searches where our site {name}", border=True)
    st.markdown("**Per prompt** (searches in each quadrant)")
    grid = quad.pivot_table(index="number", columns="quadrant", values="searches", aggfunc="sum", fill_value=0)
    grid = grid.reindex(columns=order, fill_value=0)
    texts = c.q(qa.prompts).set_index("number")["text"]
    grid.insert(0, "prompt", grid.index.map(texts))
    st.dataframe(grid, width="stretch",
                 column_config={"ranks, not cited": st.column_config.NumberColumn(help="SEO gap: we rank but the "
                                                                                  "AI Overview doesn't cite us"),
                                "cited, not ranking": st.column_config.NumberColumn(help="Cited by the AI Overview "
                                                                                    "without an organic top rank")})
    st.markdown("**Pages naming us: organic top results vs AI Overview sources**")
    st.caption("Of each side's results with a fetched page, how many name one of our brands. Counted separately.")
    n = c.q(seo.naming_us, f)
    n["share of fetched"] = [c.pct(a / b) if b else "–" for a, b in zip(n["naming_us"], n["fetched"])]
    st.dataframe(n, hide_index=True, width="stretch")
