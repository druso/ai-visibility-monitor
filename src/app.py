"""The dashboard: a landing page, analysis pages, Actions, and the Pipeline, Data quality and Configuration
pages. Run with:
.venv/bin/streamlit run src/app.py

Entry only: the password, the sidebar filters, the navigation. Pages are in dashboard/views/ (one module each, with
render(filters)); their reads in figures/ and operations/ (no Streamlit); every definition in figures/definitions.py.
"""
import hmac

import streamlit as st

import config
from dashboard.views import (actions, common, compare, configuration, examples, explorer, home, methodology, overview,
                             perception, pipeline, prompts, quality, search, seo, sources)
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
filters = common.sidebar_filters()


def page(module, title, icon, needs_data=True):
    def run():
        if needs_data:
            common.under_way_note(filters if not isinstance(filters, Exception) else None)
        if needs_data and filters is None:
            st.title(title)
            st.info("No data yet: no collection has ended. `python src/collect.py` starts one.")
            return
        if needs_data and isinstance(filters, Exception):   # a bad default perspective: no figure under the wrong "us"
            st.title(title)
            st.error(str(filters), icon=":material/error:")
            return
        if needs_data:
            common.light_versions_note(filters)
        module.render(filters if not isinstance(filters, Exception) else None)
    path = module.__name__.rsplit(".", 1)[-1]
    common.PAGES[path] = st.Page(run, title=title, icon=icon, url_path=path, default=module is home)
    return common.PAGES[path]


nav = st.navigation({
    "Start here": [page(home, "About this project", ":material/info:", needs_data=False)],
    "Analysis": [page(overview, "Overview", ":material/dashboard:"),
                 page(prompts, "Prompts", ":material/chat:"),
                 page(perception, "Perception", ":material/psychology:"),
                 page(explorer, "Analysis explorer", ":material/table_view:"),
                 page(sources, "Sources", ":material/link:"),
                 page(seo, "SEO vs AI", ":material/travel_explore:"),
                 page(examples, "Examples", ":material/format_list_bulleted:"),
                 page(search, "Search", ":material/search:")],
    "Act": [page(actions, "Actions", ":material/task_alt:")],
    "Operations": [page(pipeline, "Pipeline", ":material/settings_input_component:", needs_data=False),
                   page(quality, "Data quality", ":material/fact_check:"),
                   page(compare, "Compare analyses", ":material/compare:"),
                   page(configuration, "Configuration", ":material/tune:", needs_data=False)],
    "About": [page(methodology, "Methodology", ":material/menu_book:", needs_data=False)],
}, expanded=True)
nav.run()
