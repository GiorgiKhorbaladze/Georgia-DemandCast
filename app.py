"""Georgia DemandCast: ten-page bilingual dashboard (Streamlit)."""
import streamlit as st

from src.dashboard.pages import PAGES, RENDER, Context
from src.dashboard.theme import T, apply_css
from src.ui_data import get_archive, get_results, require_viewer, source_caption, upload_panel

st.set_page_config(page_title="Georgia DemandCast", page_icon="⚡", layout="wide", initial_sidebar_state="auto")
apply_css()
ka = st.sidebar.radio("Language / ენა", ["ქართული", "English"], horizontal=True) == "ქართული"
keys = [key for key, _, _ in PAGES]
wanted = st.query_params.get("page", "overview")
page = st.sidebar.radio(T(ka, "გვერდი", "Page"), keys, index=keys.index(wanted) if wanted in keys else 0,
                        format_func=lambda k: next(g if ka else e for key, g, e in PAGES if key == k), key="page")
st.query_params["page"] = page
st.sidebar.markdown("---")

st.markdown("## Georgia DemandCast")
st.caption(T(ka, "ელექტროენერგიაზე მოთხოვნის ანალიტიკა და პროგნოზირება · კონფიდენციალური სამუშაო ვერსია",
             "Electricity demand analytics and forecasting · confidential working version"))
# Viewer gate first, on every page and every direct ?page= link: before the upload panel, the
# session archive, the derived results, any cached read, display or download.
gate = require_viewer(ka)
if gate is None:
    st.stop()
upload_panel(ka, gate)
archive = get_archive(ka, gate)
if archive is not None:
    st.caption(source_caption(archive, ka))
RENDER[page](Context(ka=ka, archive=archive, results=get_results(gate)))
