"""Prompts: where we win and lose, prompt by prompt, and the answer inspector."""
import html
import re

import pandas as pd
import streamlit as st

import config
from dashboard import definitions
from dashboard.queries import answers as qa
from dashboard.queries import metrics as m
from dashboard.views import common as c
from storage import config_tables


def _brand_patterns():
    return [(b["name"], b["kind"], b["patterns"]) for b in c.q(config_tables.brands)]


def highlight(f, md, false_names=()):
    """The answer as HTML with today's tracked brands marked: us bold, false matches struck through."""
    md = md or ""
    spans = []   # (start, end, name, kind) of every match on the raw text
    for name, kind, pats in _brand_patterns():
        for p in pats:
            try:
                spans += [(x.start(), x.end(), name, kind) for x in re.finditer(p, md, re.I) if x.end() > x.start()]
            except re.error:
                pass
    keep, taken = [], set()
    for s in sorted(spans, key=lambda s: (s[0] - s[1], s[0])):    # longest first, then leftmost
        if not taken.intersection(range(s[0], s[1])):
            keep.append(s)
            taken.update(range(s[0], s[1]))
    out, pos = [], 0
    for start, end, name, kind in sorted(keep):
        style = ("text-decoration: line-through; opacity: .6" if name in false_names else
                 "font-weight: 600" if m.is_ours(f, name, kind) else "")
        out += [html.escape(md[pos:start]),
                f'<mark style="{style}" title="{html.escape(name)}">{html.escape(md[start:end])}</mark>']
        pos = end
    out.append(html.escape(md[pos:]))
    return "".join(out).replace("\n", "<br>")


def show_answer(f, d, title):
    a = d["answer"]
    st.markdown(f"**{title}** · {a['collected_on']} · {a['engine']}" + (f" · {a['model']}" if a["model"] else ""))
    if a["replaced_by"]:
        st.warning(f"This reading of the reply was replaced by answer {a['replaced_by']}: it is in no figure.")
    if not a["has_answer"]:
        st.warning("No AI Overview shown for this search.")
    else:
        false = {b["name"] for b in d["brands"] if b["false_match"]} | set(d["false_matches"])
        st.markdown(" → ".join(f"~~{b['name']}~~" if b["false_match"] else
                               (f"**{b['name']}**" if b["us"] else b["name"])
                               for b in d["brands"]) or "_no tracked brands_",
                    help="Tracked brands in order of first mention. Bold: us. Struck: " +
                         definitions.tooltip("false_match"))
        with st.container(height=420):
            st.markdown(highlight(f, a["answer_md"], false), unsafe_allow_html=True)
    src, quotes = d["sources"], d["quotes"]
    for role, label in [*qa.ROLES.items(), (None, qa.ROLE_UNKNOWN)]:
        rows = src[src["role"].isna() if role is None else src["role"] == role]
        if len(rows):
            with st.expander(f"{label} ({len(rows)})"):
                for _, x in rows.iterrows():
                    st.markdown(f"{x['rank']}. [{x['domain']}]({x['url']}) {x['title'] or x['source_name'] or ''}"
                                f" · _{c.OWNER_LABELS.get(x['owner'], x['owner'])}, {x['type_group']}, "
                                f"{x['page_type'] or '?'}_"
                                + (" · linked in the text" if x["linked"] == 1 else ""))
                    for _, qrow in quotes[quotes["source_id"] == x["source_id"]].iterrows():
                        st.caption(("↳ backs: “" if qrow["kind"] == "answer" else "↳ from the page: “")
                                   + qrow["text"] + "”")
    if len(d["organic"]):
        with st.expander(f"Google organic results ({len(d['organic'])})"):
            cited = set(src.loc[src["role"] == "cited", "url"])
            for _, x in d["organic"].iterrows():
                st.markdown(f"{x['rank']}. [{x['domain']}]({x['url']}) {x['title'] or ''}"
                            + (" ★" if x["url"] in cited else ""))
    for r in d["results"]:
        with st.expander(f"LLM analysis `{r['analysis']}` ({r['model']}{c.output_note(r)})"):
            c.not_evaluated(False)
            st.json(r["output"], expanded=1)


def inspector(f, prompt_id, text):
    st.subheader("Answer inspector")
    st.caption(text)
    answers = c.q(qa.prompt_answers, f, prompt_id)
    if answers.empty:
        st.info("No answers to this prompt in the window.")
        return
    answers = answers.set_index("reply_id")
    reply = answers.loc[st.selectbox(
        "Answer", answers.index.tolist(), key="inspect_answer",
        format_func=lambda i: " · ".join(answers.loc[i, ["collected_on", "engine", "outcome"]]))]
    if pd.isna(reply["answer_id"]):
        st.warning(f"{reply['outcome']}: {reply['error'] or 'no answer yet'}")
        return
    d = c.q(qa.answer, f, int(reply["answer_id"]))
    left, right = st.columns(2)
    with left:
        show_answer(f, d, "This answer")
    with right:
        if d["previous_id"]:
            show_answer(f, c.q(qa.answer, f, d["previous_id"]), "Previous answer, same prompt and engine")
        else:
            st.caption("No earlier answer to this prompt on this engine.")


def render(f):
    st.title("Prompts")
    st.caption(f"{f.window.label} · {f.provider} · per prompt and engine: answers naming "
               f"{f.perspective or 'our brands'}, and the brand "
               "most often named first. Answers, not trends: a cell holds a handful of answers.")
    grid = c.q(qa.prompt_grid, f)
    if grid.empty:
        st.info("No answers in the window.")
        return
    grid["cell"] = [f"{k}/{n}" + (f" · {b} 1st" if isinstance(b, str) else "")
                    for k, n, b in zip(grid["k"], grid["n"], grid["first_brand"])]
    table = grid.pivot_table(index=["number", "text", "group_code", "branded"], columns="engine", values="cell",
                             aggfunc="first").reset_index()
    engines = [e for e in config.ENGINES if e in table.columns]
    table["branded"] = table["branded"].map({1: "branded", 0: ""})
    show = st.radio("Prompts", ["non-branded", "branded", "all"], horizontal=True, key="prompts_kind",
                    help=definitions.tooltip("non_branded"))
    if show != "all":
        table = table[(table["branded"] == "branded") == (show == "branded")]
    naming_help = f"answers naming {f.perspective or 'our brands'} / answers · the brand most often named first"
    event = st.dataframe(
        table[["number", "text", "group_code", *engines]], hide_index=True, width="stretch",
        on_select="rerun", selection_mode="single-row", key="prompt_grid",
        column_config={"number": st.column_config.NumberColumn("#", width="small"),
                       "text": st.column_config.TextColumn("prompt", width="large"),
                       "group_code": st.column_config.TextColumn("group", width="small"),
                       **{e: st.column_config.TextColumn(e, help=naming_help) for e in engines}})
    rows = event.selection.rows if event and event.selection else []
    if rows:
        r = table.iloc[rows[0]]
        pid = int(grid.loc[grid["number"] == r["number"], "prompt_id"].iloc[0])
        inspector(f, pid, f"#{r['number']}: {r['text']}")
    else:
        st.caption("Select a prompt (click its row) to open its answers.")
