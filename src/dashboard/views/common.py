"""What the pages of the settings app share: cached reads, unlocking the editing, how far the analyses are."""
import hmac
import importlib

import streamlit as st

import config
from storage import db

TTL = 600


@st.cache_data(ttl=TTL, show_spinner=False)
def _call(module, name, args, kwargs):
    fn = getattr(importlib.import_module(module), name)
    con = db.connect()
    try:
        return fn(con, *args, **dict(kwargs))
    finally:
        con.close()


def q(fn, *args, **kwargs):
    """fn(con, *args, **kwargs) on a fresh connection, cached for 10 minutes."""
    return _call(fn.__module__, fn.__name__, args, tuple(sorted(kwargs.items())))


# ---- Editing -------------------------------------------------------------------------------------------------------

def editor_form(key):
    """Who is editing (once per session): a name for the change log, and admin_password when one is set (.env or the
    environment). Returns the editor's name once accepted, else None (and shows the form)."""
    if st.session_state.get("editor"):
        st.caption(f"Editing as **{st.session_state['editor']}** 🔓")
        return st.session_state["editor"]
    password = config.secret("admin_password")
    with st.form(f"editor_{key}"):
        name = st.text_input("Your name (for the change log)")
        entered = st.text_input("Admin password", type="password") if password else None
        if not password:
            st.caption("No admin_password is set: anyone with the app password can make changes.")
        if st.form_submit_button("Unlock editing"):
            if not name.strip():
                st.error("A name is needed for the change log.")
            elif password and not hmac.compare_digest((entered or "").encode(), password.encode()):
                st.error("Wrong admin password.")
            else:
                st.session_state["editor"] = name.strip()
                st.rerun()
    return None


# ---- LLM analyses --------------------------------------------------------------------------------------------------

def llm_marks(df):
    """How far each LLM analysis is (operations/quality.py, llm_marks())."""
    if df.empty:
        return st.caption("No record needs an LLM analysis yet.")
    st.dataframe(df, hide_index=True, width="stretch", column_config={
        "state": st.column_config.TextColumn(help="Of the version each answer or page wants"),
        "with_rejection": st.column_config.NumberColumn(
            "with a rejected reply", help="A check (schema, quotes found in the text, brands) rejected a reply at least "
                                          "once; the job was retried on the next model"),
        "other_version": st.column_config.NumberColumn(
            "read from another version", help="The output in the figures is of another version than the one wanted"),
        "out_of_step": st.column_config.NumberColumn(
            "out of step", help="The output was made from what the answer or page no longer says (its text, or a brand "
                                "its prompt names)")})
