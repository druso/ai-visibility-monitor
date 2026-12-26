"""Search: full-text search over the answers in the filters."""
import streamlit as st

from dashboard.queries import answers as qa
from dashboard.views import common as c
from storage import db


def render(f):
    st.title("Search")
    q = st.text_input("Search answers", placeholder='e.g. overpriced, "man-made", hair', key="search_q")
    if db.is_postgres():
        advanced = st.checkbox('Web search syntax ("phrase", OR, -word)', help='e.g. "free returns" price -used')
    else:
        advanced = st.checkbox("FTS5 syntax (AND / OR / NEAR, prefix*)", help='e.g. "free returns" NEAR(price, 10)')
    if not q:
        st.caption(f"Searches every answer of the filters ({f.window.label}, {f.provider}), branded prompts included.")
        return
    try:
        hits = c.q(qa.search, f, q, advanced)
    except Exception as e:   # a malformed query: show the database's message
        st.error(f"Bad query: {e}")
        return
    st.write(f"**{len(hits)}** answers match.")
    if len(hits):
        st.dataframe(hits.groupby("engine").size().rename("answers").to_frame().T, width="stretch")
        for _, h in hits.head(100).iterrows():
            st.markdown(f"**{h['collected_on']} · {h['engine']} · #{h['number']}** {h['prompt']}  \n…{h['snippet']}…")
