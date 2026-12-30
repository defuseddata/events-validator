import traceback
import streamlit as st
from streamlit_option_menu import option_menu
from builder import render_builder
from explorer import render_explorer    
from repo import render_repo
from home import render_home
from export import render_exporter
from validation_report import render_validation_report
from admin import render_admin
from helpers.context_bar import render_context_bar
from helpers import authz, gate
import time
from dotenv import load_dotenv
load_dotenv()


st.set_page_config(page_title="Home", layout="wide")

st.session_state.setdefault("page", "home")
st.session_state.setdefault("upload_status", None)

st.session_state.setdefault("event_name", "")
st.session_state.setdefault("schema", {})
st.session_state.setdefault("schema_version", int(0))

pages = ["Home", "Explorer", "Builder", "Params Repo", "Export", "Validation Report", "Admin"]
# Access control, before anything else: who is this and what may they open. Fails closed.
try:
    gate.check()
except Exception:
    print("TRACEBACK:", traceback.format_exc())
    st.error("Something went wrong while checking your access, so the app is closed for now. "
             "Reload the page. If it keeps happening, ask whoever installed Events Validator.")
    st.stop()

# Map session state page to index
current_page = st.session_state.page.lower()
try:
    default_idx = [p.lower() for p in pages].index(current_page)
except ValueError:
    default_idx = 0

with st.container():
    selected = option_menu(
        None,
        pages,
        icons=["house", "list", "tools", "book", "file-earmark-arrow-up", "activity", "gear"],
        orientation="horizontal",
        default_index=default_idx,
        styles={
            "container": {"padding": "0!important", "margin": "0", "width": "100%"},
            "nav-link": {"font-size": "14px", "text-align": "center", "margin": "0px", "padding": "10px"},
        }
    )

# Only update if the user manually clicked the menu
if selected.lower() != st.session_state.page.lower():
    st.session_state.page = selected.lower()
    st.rerun()

try:    
    gate.render_notices(st.session_state.page)

    if st.session_state.page not in ("home", "admin"):
        render_context_bar()

    if st.session_state.page == "builder":
        render_builder()
    elif st.session_state.page == "explorer":
        render_explorer()
    elif st.session_state.page == "export":
        render_exporter()
    elif st.session_state.page == "params repo":
        render_repo()
    elif st.session_state.page == "home":
        render_home()
    elif st.session_state.page == "validation report":
        render_validation_report()
    elif st.session_state.page == "admin":
        render_admin()

except Exception as e:
    print("TRACEBACK:", traceback.format_exc())
    # A traceback can name other workspaces and branches: admins only.
    if authz.session_is_admin():
        st.error(f"An error occurred: {e}")
        st.error(f"An error occurred while fetching schemas: {traceback.format_exc()}")
    else:
        st.error("Something went wrong. Reload the page. If it keeps happening, ask whoever "
                 "installed Events Validator.")
# ---------------------------------------------------