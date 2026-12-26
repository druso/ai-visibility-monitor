"""Actions: what to do next, ranked (queries/actions.py; rule texts in definitions.RULES)."""
import pandas as pd
import streamlit as st

from dashboard import definitions
from dashboard.queries import actions as qa
from dashboard.queries import answers as qans
from dashboard.views import common as c
from dashboard.views.prompts import show_answer
from dashboard.views.sources import page_detail

SHOW = [10, 25, 50, 100]
ENGINE_NAMES = {"chatgpt": "ChatGPT", "gemini": "Gemini", "google_ai_overview": "AI Overview",
                "google_ai_mode": "AI Mode"}


def evidence(f, a):
    """The answers behind an action, selectable to read one; the page or domain's links."""
    df = c.q(qa.evidence, tuple(a["answer_ids"]), None if pd.isna(a["page_id"]) else int(a["page_id"]),
             None if pd.isna(a["domain"]) else a["domain"])
    cols = ["collected_on", "engine", "number", "prompt", "brands"] + (["backs"] if "backs" in df else [])
    event = st.dataframe(
        df[cols], hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
        key=f"ev_{a['id']}",
        column_config={"collected_on": st.column_config.TextColumn("date"),
                       "number": st.column_config.NumberColumn("#", width="small"),
                       "prompt": st.column_config.TextColumn(width="medium"),
                       "brands": st.column_config.TextColumn("brands named, in order", width="medium"),
                       "backs": st.column_config.TextColumn("answer text it backs", width="large")})
    rows = event.selection.rows if event and event.selection else []
    if rows:
        r = df.iloc[rows[0]]
        show_answer(f, c.q(qans.answer, f, int(r["answer_id"])), f"#{r['number']} {r['prompt']}")
    if a["subject"] == "page":
        c.examples_button("All answers citing this page, and their share over time",
                          {"kind": "citation", "scope": "page", "page_id": int(a["page_id"]),
                           "role": "cited"}, key=f"exp_{a['id']}")
        with st.expander("The page: text, brands, analysis"):
            page_detail(f, int(a["page_id"]))
    elif a["subject"] == "domain":
        c.examples_button("All answers citing this site, and their share over time",
                          {"kind": "citation", "scope": "domain", "domain": a["domain"], "role": "cited"},
                          key=f"exd_{a['id']}")


def card(f, a):
    step, verify = qa.STEPS[a["rule"]]
    rule = definitions.RULES[a["rule"]]
    with st.container(border=True):
        left, right = st.columns([5, 1])
        with left:
            url = a["url"] if isinstance(a["url"], str) else None
            st.markdown(f"**{a['title']}**" + (f"  \n[{url}]({url})" if url and url not in a["title"] else ""))
            st.caption(f"{a['type']} · {rule.name}", help=rule.short)
        right.metric("Score", f"{a['score'] * 100:.1f}", help=definitions.tooltip("action_score"))
        st.markdown(a["detail"])
        if a["facts"]:
            st.caption(a["facts"])
        engines = ", ".join(ENGINE_NAMES.get(e, e) for e in a["engines"])
        st.caption(f"{a['answers']} answers · prompts {', '.join(f'#{n}' for n in a['prompts'])} · {engines} · "
                   f"score = weight {a['weight']:g} × reach {a['influence']:.1%} × gap {a['gap']:g} × lever "
                   f"{a['lever']:g}")
        st.markdown(f"**Suggested step:** {step}  \n**Verify with:** {verify}")
        if st.toggle("Evidence", key=f"show_{a['id']}"):
            evidence(f, a)


def rules_off(f):
    """Which rules are off, and why, a line per rule; those that lack an analysis of pages to read in one line."""
    why = c.q(qa.page_analysis, f)[2]
    lines = [f"{definitions.RULES[r['rule']].name} is {r['reason']}." for r in c.q(qa.rules_off, f)
             if not (why and why in r["reason"])]
    if why:
        lines.insert(0, "The rules that read the LLM analysis of pages (Lift us on a page, Counter a risk, the brand "
                        f"values of Strengthen our page) are off: {why}.")
    if lines:
        st.info("  \n".join(lines))


def render(f):
    st.title("Actions")
    st.caption(f"{f.window.label} · {f.provider} · what to do next, from the window's non-branded answers and the "
               "pages they cite, ranked by score. Rules and score: Methodology.")
    df = c.q(qa.actions, f)
    with st.expander("How actions are found and scored"):
        st.markdown(definitions.TERMS["action_score"].full)
        st.markdown("\n".join(f"- **{d.name}**: {d.short}" for d in definitions.RULES.values()))
        st.caption(definitions.TERMS["action_type"].short)
    rules_off(f)
    if df.empty:
        st.info("No action fires in this window. Rules need at least a few answers citing a page: widen the window "
                "or wait for more weekly collections.")
        return
    cols = st.columns([2, 3, 1])
    types = cols[0].multiselect("Type", sorted(df["type"].unique()), key="act_types",
                                help=definitions.tooltip("action_type"))
    rules = cols[1].multiselect("Rule", list(definitions.RULES), format_func=lambda k: definitions.RULES[k].name,
                                key="act_rules")
    show = cols[2].selectbox("Show", SHOW, key="act_show")
    sel = df[df["type"].isin(types or df["type"]) & df["rule"].isin(rules or df["rule"])]
    counts = sel["rule"].value_counts()
    st.caption(f"**{len(sel)} actions**: " + ", ".join(f"{definitions.RULES[k].name} {n}" for k, n in counts.items()))
    st.download_button("Download CSV", sel.drop(columns=["answer_ids"]).to_csv(index=False).encode(),
                       file_name="actions.csv", mime="text/csv", icon=":material/download:")
    for _, a in sel.head(show).iterrows():
        card(f, a)
    if len(sel) > show:
        st.caption(f"{len(sel) - show} more: raise 'Show' or narrow by type and rule.")
