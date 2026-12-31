"""The settings app: the Pipeline, Data quality and Configuration pages. Run with:
.venv/bin/streamlit run src/app.py

Entry only: the password and the navigation. Pages are in dashboard/views/ (one module each, with render()); their reads
in operations/ (no Streamlit). The figures are read in the web app (src/web).
"""
import hmac

import streamlit as st

import config
from dashboard.views import configuration, pipeline, quality
from extraction import store
from storage import config_tables, db

st.set_page_config(page_title="GEO Intelligence", page_icon=str(config.ROOT / "src" / "assets" / "favicon.png"),
                   layout="wide")


def require_password():
    """Ask for app_password (from .env or the environment) once per browser session. No password set = open."""
    password = config.secret("app_password")
    if not password or st.session_state.get("authenticated"):
        return
    with st.form("login"):
        entered = st.text_input("Password", type="password")
        if st.form_submit_button("Log in"):
            if hmac.compare_digest(entered.encode(), password.encode()):
                st.session_state["authenticated"] = True
                st.rerun()
            st.error("Wrong password.")
    st.stop()


@st.cache_resource
def seed_once():
    """Read in what the database lacks of the configuration folder and bring `coverage` up to date with the parsers, once per
    process (a few reads when there is nothing to do), so a fresh database shows its prompts and brands before the
    first tick. Nothing is rebuilt here (start.sh). Raises
    ConfigError when the files of a fresh database have problems: tried again at the next page load."""
    con = db.connect()
    try:
        db.seed(con)
        store.write_coverage(con)
    finally:
        con.close()


require_password()
try:
    seed_once()
except config_tables.ConfigError as e:
    st.title("The configuration folder has problems")
    st.error("Nothing was loaded into this new database. Correct these in the folder and deploy it again:",
             icon=":material/error:")
    st.code(str(e), language=None)
    st.stop()
except db.OldDatabase as e:   # a SystemExit, which Streamlit would swallow and leave the page loading for ever
    st.title("The database can't be used")
    st.error(str(e), icon=":material/error:")
    st.stop()


def page(module, title, icon, default=False):
    path = module.__name__.rsplit(".", 1)[-1]
    return st.Page(module.render, title=title, icon=icon, url_path=path, default=default)


st.navigation([page(pipeline, "Pipeline", ":material/settings_input_component:", default=True),
               page(quality, "Data quality", ":material/fact_check:"),
               page(configuration, "Configuration", ":material/tune:")]).run()
