"""Georgia DemandCast: ten-page bilingual dashboard (Streamlit)."""
import datetime
import json
import re
from os import environ
from pathlib import Path

import streamlit as st

from src.dashboard.pages import MAIN_PAGES, PAGES, RENDER, Context
from src.dashboard import theme
from src.dashboard.theme import T, apply_css, author_card, brand, hero
from src import datasource
from src.live import dashboard_feed, status_view
from src import public, version
from src.ui_data import _secrets, get_archive, get_results, require_viewer, source_caption, upload_panel

st.set_page_config(page_title="Georgia DemandCast", page_icon="⚡", layout="wide", initial_sidebar_state="auto")
apply_css()
# Keep filter choices when a page is left and revisited: Streamlit drops the state of widgets that
# are not rendered in a run unless the value is re-assigned. Only filter widgets are listed here.
FILTER_KEYS = {"act_range", "cs_level", "cmp_mode", "cmp_y1", "cmp_y2", "cmp_m", "fc_day", "fc_period", "fc_models",
               "ff_lead", "ff_models", "hi_extreme_year", "mo_common", "mo_period", "pr_by"}
# Supported filters are also kept in the URL (?f_<key>=<json>) so a reload or shared link restores them.
URL_FILTERS = {"act_range", "cs_level", "cmp_mode", "cmp_y1", "cmp_y2", "cmp_m", "fc_period", "ff_lead",
               "hi_extreme_year", "mo_common", "mo_period", "pr_by"}
for _k in URL_FILTERS:
    _raw = st.query_params.get("f_" + _k)
    if _raw is None or _k in st.session_state:
        continue
    try:
        _v = json.loads(_raw)
        if _k == "act_range":
            _v = tuple(datetime.date.fromisoformat(d) for d in _v)
            if len(_v) != 2 or _v[0] > _v[1]:
                raise ValueError
        elif not isinstance(_v, (str, int, bool)):
            raise ValueError
        st.session_state[_k] = _v
    except (ValueError, TypeError):
        pass
for _k in list(st.session_state):
    if isinstance(_k, str) and (_k in FILTER_KEYS or _k.startswith("issued_")
                                or re.fullmatch(r"[a-z]+_\d+_(models|date)", _k)):
        st.session_state[_k] = st.session_state[_k]
brand()
# The language is kept in the URL (?lang=en) as well, so a full reload or a shared link keeps it.
ka = st.sidebar.radio("Language / ენა", ["ქართული", "English"], horizontal=True,
                      index=1 if st.query_params.get("lang") == "en" else 0) == "ქართული"
st.query_params["lang"] = "ka" if ka else "en"
theme.set_language(ka)
keys = [key for key, _, _ in PAGES]
wanted = st.query_params.get("page", "overview")
page = st.sidebar.radio(T(ka, "გვერდი", "Page"), keys, index=keys.index(wanted) if wanted in keys else 0,
                        format_func=lambda k: next(g if ka else e for key, g, e in PAGES if key == k), key="page")
# A short menu: further analysis pages stay reachable (and linkable) but are listed only on request.
if not st.sidebar.toggle(T(ka, "დამატებითი ანალიზი", "Further analysis"), value=page in keys[MAIN_PAGES:], key="more_pages"):
    st.markdown(f'<style>.st-key-page div:has(> label[data-testid="stRadioOption"]):nth-child(n+{MAIN_PAGES + 1}){{display:none}}</style>',
                unsafe_allow_html=True)
st.query_params["page"] = page
st.sidebar.markdown("---")
author_card(ka, datasource._section(_secrets(), "author").get("linkedin")
            or "https://www.linkedin.com/in/dr-giorgi-khorbaladze-academician-b1b744103")

hero()
# Viewer gate first, on every page and every direct ?page= link: before the upload panel, the
# session archive, the derived results, any cached read, display or download.
gate = require_viewer(ka)
if gate is None:
    st.stop()
st.caption(T(ka, "ელექტროენერგიაზე მოთხოვნის ანალიტიკა და პროგნოზირება" + ("" if gate == "public" else " · მფლობელის ვერსია"),
             "Electricity demand analytics and forecasting" + ("" if gate == "public" else " · owner version")))
# Live feeds (#8): after the viewer gate; anonymous visitors only when approved for publication.
live_ok = gate != "public" or public.approved("live_gse")
da_ok = gate != "public" or public.approved("gse_day_ahead")
if live_ok:
    _status = environ.get("DEMANDCAST_LIVE_STATUS", Path(__file__).parent / "data/live/status.json")
    # The hosted app has no collector status file (collection runs in GitHub Actions): anonymous
    # visitors would only see an operator hint, so the panel is shown to them only when one exists.
    if gate != "public" or Path(_status).exists():
        status_view.render(st, _status, ka)
upload_panel(ka, gate)
archive = get_archive(ka, gate)
if archive is not None:
    if archive.origin == "synthetic":
        st.warning(T(ka, "სადემონსტრაციო რეჟიმი: ნაჩვენებია სინთეზური მონაცემები და არა რეალური მოხმარება. რეალური მონაცემები გამოქვეყნდება მფლობელის თანხმობის შემდეგ.",
                     "Demo mode: SYNTHETIC data is shown, not real consumption. Real data will be published after the owner's approval."))
# Live records (#8): read-only, after the viewer gate; nothing is created or written.
live_db = environ.get("DEMANDCAST_LIVE_DB", Path(__file__).parent / "data/live/live.sqlite")
# Hosted app: PostgreSQL public_live through the read-only login; a local SQLite store otherwise.
_pg = datasource._section(_secrets(), "postgres").get("dsn_readonly")
if live_ok:
    _ch = dashboard_feed.PUBLIC_CHANNELS if gate == "public" else None  # Pipeworx relay: owner view only
    live = dashboard_feed.load_postgres(_pg, channels=_ch) if _pg else dashboard_feed.load(live_db, channels=_ch)
else:
    live = {"state": "not_approved", "hours": []}
if da_ok:
    _ch = dashboard_feed.PUBLIC_CHANNELS if gate == "public" else None
    day_ahead = (dashboard_feed.load_day_ahead_postgres(_pg, channels=_ch) if _pg
                 else dashboard_feed.load_day_ahead(live_db, channels=_ch))
else:
    day_ahead = {"state": "not_approved", "days": []}
if gate == "public" and public.approved("direct_gse"):
    from src.published import direct_feeds
    live, day_ahead = direct_feeds()
results = get_results(gate) or {}
ops = bool(_pg and gate == "public" and public.approved("operational_views"))
if ops and page in ("forecasts", "models", "weather"):
    from src.dashboard.operations import show
    show(_pg, ka, page)
dsn = _pg if (ops or (_pg and gate != "public")) else None
RENDER[page](Context(ops=ops, ka=ka, archive=archive, results=results, live=live, day_ahead=day_ahead, public=gate == "public", dsn=dsn))
for _k in URL_FILTERS:                                 # write back the values in use
    if _k in st.session_state:
        _v = st.session_state[_k]
        if isinstance(_v, (tuple, list)) and all(isinstance(d, datetime.date) for d in _v):
            _v = [d.isoformat() for d in _v]
        if isinstance(_v, (str, int, bool, list)):
            st.query_params["f_" + _k] = json.dumps(_v, ensure_ascii=False)
with st.sidebar.expander(T(ka, "სისტემის სტატუსი", "System status")):
    st.caption(f"Georgia DemandCast v{version.VERSION} · build {version.build_sha()}")
    if archive is not None:
        st.caption(source_caption(archive, ka))
        st.caption(T(ka, f"მონაცემები: {archive.frame.source_date.max().date()}-მდე", f"Data: to {archive.frame.source_date.max().date()}"))
    for name, active in ((T(ka, "ისტორიული მონაცემები", "Historical data"), archive is not None and archive.origin != "synthetic"),
                         (T(ka, "ოპერატიული მონაცემები (სსე)", "Live data (GSE)"), live["state"] in ("ok", "degraded", "stale")),
                         (T(ka, "სსე-ის დღით ადრე პროგნოზი", "GSE day-ahead forecast"), day_ahead["state"] in ("ok", "degraded", "stale")),
                         (T(ka, "ტურნირის შედეგები", "Tournament results"), (archive is not None and archive.origin == "published") or any(not k.startswith("_") for k in results)),
                         (T(ka, "საცდელი პროგნოზების რეესტრი", "Experimental forecast registry configured"), ops)):
        st.caption(("🟢 " if active else "⚪ ") + name + ": " + (T(ka, "აქტიური", "active") if active else T(ka, "არააქტიური", "inactive")))
