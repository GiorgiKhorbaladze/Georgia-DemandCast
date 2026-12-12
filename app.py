"""Georgia DemandCast: ten-page bilingual dashboard (Streamlit)."""
from os import environ
from pathlib import Path

import streamlit as st

from src.dashboard.pages import PAGES, RENDER, Context
from src.dashboard.theme import T, apply_css
from src import datasource
from src.live import dashboard_feed, status_view
from src.ui_data import _secrets, get_archive, get_results, require_viewer, source_caption, upload_panel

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
# Live channel status (#8): shown only after the viewer gate.
status_view.render(st, environ.get("DEMANDCAST_LIVE_STATUS", Path(__file__).parent / "data/live/status.json"), ka)
upload_panel(ka, gate)
archive = get_archive(ka, gate)
if archive is not None:
    st.caption(source_caption(archive, ka))
# Live records (#8): read-only, after the viewer gate; nothing is created or written.
_pg = datasource._section(_secrets(), "postgres")  # read-only login only (demandcast_app)
live = (dashboard_feed.load_postgres(_pg.get("dsn_readonly")) if _pg.get("dsn_readonly")
        else dashboard_feed.load(environ.get("DEMANDCAST_LIVE_DB", Path(__file__).parent / "data/live/live.sqlite")))
RENDER[page](Context(ka=ka, archive=archive, results=get_results(gate), live=live))
