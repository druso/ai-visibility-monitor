"""Data quality: what may skew the figures (queries/quality.py). Scraping, LLM jobs and rejections, false matches,
brand candidates, answers without sources or brands, engine quotes found on the page, the hand-checked agreement."""
import altair as alt
import streamlit as st

from storage import config_tables, db, false_matches

from dashboard import definitions
from dashboard.queries import configuration as qc
from dashboard.queries import quality as qq
from dashboard.views import common as c


def render(f):
    st.title("Data quality")
    st.caption(f"{f.window.label} · {f.provider} · what may skew the figures, to check before reading them.")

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

    st.subheader("Brands the text search missed")
    w = c.q(qq.candidates_by_week, f)
    st.caption("Names the main LLM analysis lists as brands our search didn't find, per week (the top 10). Add the "
               "real ones in Configuration › Brands › Brand candidates.")
    if off := c.q(qc.candidates_off):
        st.caption(off)
    elif w.empty:
        st.caption("None yet.")
    else:
        st.altair_chart(alt.Chart(w).mark_bar().encode(
            x=alt.X("answers:Q", title="answers", axis=alt.Axis(tickMinStep=1, format="d")), y=alt.Y("name:N", sort="-x", title=None),
            color=alt.Color("week:N", title="week"), tooltip=["week", "name", "answers"]
        ).properties(height=alt.Step(22)), width="stretch")

    st.subheader("Engine quotes found on the cited page")
    st.caption("Some engines (Gemini) give the passage of the page behind each claim. Share found on the page "
               "version the citation was read with: a low rate means the engine paraphrases, or the page changed or hides its "
               "text from our fetch.")
    st.dataframe(c.q(qq.page_quotes, f), hide_index=True, width="stretch",
                 column_config={"rate": st.column_config.ProgressColumn(format="percent", min_value=0, max_value=1)})

    st.subheader("LLM analyses")
    st.dataframe(c.q(qq.llm_jobs), hide_index=True, width="stretch",
                 column_config={"with_rejection": st.column_config.NumberColumn(
                     "with a rejected reply", help="A check (schema, quotes found in the text, brands) rejected a "
                                                   "reply at least once; the job was retried on the next model")})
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
        st.markdown("**Pass rate on the eval cases**")
        st.caption("Share of the expectations met on each field over the analysis's eval cases (known edge cases, "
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
