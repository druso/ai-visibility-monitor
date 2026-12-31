"""Data quality: what may skew the figures of a window (operations/quality.py). Scraping, LLM jobs and rejections, false matches,
answers without sources or brands, engine quotes found on the page, the hand-checked agreement."""
import streamlit as st

import config
from dashboard.views import common as c
from figures import basis, definitions, stats
from operations import quality as qq
from storage import config_tables, db, false_matches, health


def _ended(con):
    """[(provider, day)] of the collections that have ended."""
    return [tuple(r) for r in con.execute("SELECT provider, substr(due_at, 1, 10) FROM collections "
                                          "WHERE ended_at IS NOT NULL ORDER BY due_at")]


def _window(ended):
    """The window and the data source chosen on the page, as Filters."""
    cols = st.columns(3)
    providers = [p for p in config.PROVIDERS if p in {provider for provider, _ in ended}]
    provider = cols[0].selectbox("Data source", providers, help=definitions.tooltip("provider"), key="f_provider")
    weeks = sorted({stats.week_start(d).isoformat() for p, d in ended if p == provider}, reverse=True)
    end = cols[1].selectbox("Window ends with week", weeks, format_func=lambda w: f"{stats.week_label(w)} (from {w})",
                            help="Latest week by default. " + definitions.tooltip("window"), key="f_end")
    length = cols[2].select_slider("Window length (weeks)", [1, 2, 4, 8, 12], value=4, key="f_weeks")
    return basis.Filters(provider, end, length)


def render():
    st.title("Data quality")
    ended = c.q(_ended)
    if not ended:
        if line := c.q(health.under_way_line, None):
            st.caption(f":material/hourglass_top: {line}")
        st.info("No data yet: no collection has ended. `python src/collect.py` starts one.")
        return
    f = _window(ended)
    st.caption(f"{f.window.label} · {f.provider} · what may skew the figures, to check before reading them.")
    if line := c.q(health.under_way_line, f.provider):
        st.caption(f":material/hourglass_top: {line}")
    if (n := c.q(basis.light_versions, f)) > 1:
        st.caption(f":material/tune: This window's answers and pages were read with {n} versions of the brands, labels "
                   "or rules: an edit applies to new answers only (Configuration).")

    st.subheader("Answers per engine")
    st.caption("Of the window's questions (all prompts): what became of them, and of the answered ones those without any cited "
               "source, without any tracked brand, and under 40 words. Many short Google AI Overviews mean answers "
               "cut to their first sentence.")
    st.dataframe(c.q(qq.answers_by_engine, f), hide_index=True, width="stretch")

    st.subheader("False matches per brand")
    fm = c.q(qq.false_matches, f)
    st.caption(definitions.tooltip("false_match") + " A brand with many flags is a candidate for narrower patterns "
               "(Configuration › Brands).")
    st.dataframe(fm, hide_index=True, width="stretch",
                 column_config={"found": st.column_config.NumberColumn(help="Answers our text search found it in"),
                                "flagged": st.column_config.NumberColumn(help="Of them, flagged by an analysis (alert)"),
                                "confirmed": st.column_config.NumberColumn(help="Of them, confirmed by hand: only "
                                                                                "these change the figures"),
                                "rate": st.column_config.ProgressColumn("flagged rate", format="percent",
                                                                        min_value=0, max_value=1)})
    _review_flags(f)

    st.subheader("Engine quotes found on the cited page")
    st.caption("Some engines (Gemini) give the passage of the page behind each claim. Share found on the page "
               "version the citation was read with: a low rate means the engine paraphrases, or the page changed or hides its "
               "text from our fetch.")
    st.dataframe(c.q(qq.page_quotes, f), hide_index=True, width="stretch",
                 column_config={"rate": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1)})

    st.subheader("LLM analyses")
    c.llm_marks(c.q(qq.llm_marks))
    rej = c.q(qq.rejections)
    if len(rej):
        with st.expander(f"The latest rejected replies ({len(rej)})"):
            st.dataframe(rej, hide_index=True, width="stretch",
                         column_config={"last_error": st.column_config.TextColumn(width="large"),
                                        "rejected": st.column_config.TextColumn(width="large")})
    ev = c.q(qq.evaluation)
    if ev.empty:
        st.caption("⚠ " + definitions.tooltip("not_evaluated"))
    else:
        st.markdown("**Pass rate on the test cases**")
        st.caption("Share of the expectations met on each field over the analysis's test cases (known edge cases, "
                   "not a random sample: typical content does better). A row whose version is not current no longer "
                   "applies: run `llm_analysis.py --eval <analysis>` and publish the run.")
        st.dataframe(ev, hide_index=True, width="stretch",
                     column_config={"pass rate": st.column_config.ProgressColumn(format="percent", min_value=0,
                                                                                 max_value=1)})

    st.subheader("Page fetching by site")
    st.caption("Sites with the most cited pages we couldn't read: social networks, PDFs and robots.txt refusals are "
               "skipped by design; `failed` and `blocked` may need a route (Pipeline › Queue).")
    st.dataframe(c.q(qq.scraping), hide_index=True, width="stretch",
                 column_config={"error": st.column_config.TextColumn(width="large")})


def _review_flags(f):
    """The false-match flags of the window's answers and their cited pages, to confirm or withdraw by hand."""
    flags = c.q(qq.false_match_flags, f)
    todo = int((~flags["confirmed"]).sum()) if len(flags) else 0
    with st.expander(f"Review the flags ({len(flags)}, {todo} not confirmed)"):
        if flags.empty:
            st.caption("No flags in the window.")
            return
        st.caption("Tick **confirmed** when the brand really is something else in that item (a namesake elsewhere, a "
                   "cocktail…): the brand then leaves that answer's or page's mentions, the brands after it move up, "
                   "and the item leaves the analysis's figures. Untick to withdraw. Each change is logged.")
        editor = c.editor_form("false_matches")
        cfg = {"item_id": st.column_config.NumberColumn("id", format="%d"),
               "item": st.column_config.TextColumn(width="large"),
               "confirmed": st.column_config.CheckboxColumn(help="Confirmed by hand: changes the figures")}
        if not editor:
            st.dataframe(flags, hide_index=True, width="stretch", column_config=cfg)
            return
        edited = st.data_editor(flags, hide_index=True, width="stretch", column_config=cfg, key="dq_false_matches",
                                disabled=[col for col in flags.columns if col != "confirmed"])
        changes = [(r["item_type"], int(r["item_id"]), r["brand"], bool(e["confirmed"]))
                   for (_, r), (_, e) in zip(flags.iterrows(), edited.iterrows())
                   if bool(r["confirmed"]) != bool(e["confirmed"])]
        if changes and st.button(f"Save {len(changes)} change{'s' if len(changes) > 1 else ''}", type="primary",
                                 icon=":material/save:"):
            con = db.connect()
            try:
                for item_type, item_id, brand, confirmed in changes:
                    false_matches.confirm(con, editor, item_type, item_id, brand, confirmed)
            except config_tables.ConfigError as e:
                st.error(str(e))
            else:
                st.cache_data.clear()
                st.rerun()
            finally:
                con.close()
