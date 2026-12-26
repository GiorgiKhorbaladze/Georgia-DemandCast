"""Navy/teal look, bilingual text helper, Plotly styling and small UI blocks."""
from html import escape

import plotly.graph_objects as go
import streamlit as st

# Owner design direction (Issue #4): dark navy canvas, teal actual series, periwinkle DemandCast
# forecast, amber GSE Day-Ahead / baseline. TEAL = actual, VIOLET = forecast (periwinkle), AMBER = GSE.
NAVY, PANEL, LINE, TEAL, TEXT, MUTED = "#0A1428", "#0F1E38", "#1F3357", "#2DD4BF", "#EEF3FA", "#9FB0C8"
AMBER, RED, GREEN = "#F5A524", "#F2557A", "#34D399"
VIOLET, PINK = "#8EA2FF", "#38BDF8"
COLORS = [TEAL, VIOLET, PINK, "#5B8CFF", AMBER, "#38BDF8", "#F2557A", "#A3E635", "#C084FC", "#FDBA74"]
MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTHS_KA = ["იან", "თებ", "მარ", "აპრ", "მაი", "ივნ", "ივლ", "აგვ", "სექ", "ოქტ", "ნოე", "დეკ"]
WEEKDAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAYS_KA = ["ორშ", "სამ", "ოთხ", "ხუთ", "პარ", "შაბ", "კვი"]

LOGO = (f'<svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">'
        f'<defs><linearGradient id="dcg" x1="0" x2="1"><stop offset="0" stop-color="{TEAL}"/>'
        f'<stop offset="1" stop-color="{PINK}"/></linearGradient></defs><rect x="1" y="1" width="32" height="32" rx="9" fill="{PANEL}" stroke="{LINE}"/>'
        f'<polyline points="5,18 10,18 13,10 17,25 21,7 24,18 29,18" fill="none" stroke="url(#dcg)" '
        f'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>')

CSS = f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+Georgian:wght@400;500;600;700&family=Inter:wght@400;500;600;700&display=swap');
html, body, [class*="css"], .stMarkdown, .stRadio, button, input {{font-family: 'Inter', 'Noto Sans Georgian', sans-serif;}}
#MainMenu, footer, [data-testid="stToolbar"] {{visibility: hidden;}}
/* the sidebar open button sits in the toolbar: keep it visible (mobile menu) and make it obvious */
[data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapsedControl"],
[data-testid="stSidebarCollapsedControl"] * {{visibility: visible !important;}}
[data-testid="stExpandSidebarButton"] {{background: linear-gradient(90deg, {TEAL} 0%, #22A6B3 100%); color: #fff !important;
  border-radius: 10px; box-shadow: 0 4px 14px rgba(45,212,191,.4); width: auto !important; padding: 4px 12px 4px 8px;
  gap: 6px;}}
[data-testid="stExpandSidebarButton"]::after {{content: "მენიუ · Menu"; color: #fff; font-weight: 600; font-size: .9rem;
  visibility: visible;}}
[data-testid="stExpandSidebarButton"] svg, [data-testid="stExpandSidebarButton"] span {{color: #fff !important; fill: #fff;}}
[data-testid="stAppViewContainer"] {{background: radial-gradient(1200px 600px at 85% -10%, #13284A 0%, {NAVY} 55%);}}
[data-testid="stHeader"] {{background: transparent;}}
.block-container {{padding-top: 1.4rem; max-width: 1400px;}}
h1, h2, h3 {{letter-spacing: -.01em;}}
h3 {{font-weight: 700;}}
h5 {{color: {TEXT}; font-weight: 600; margin-top: .6rem;}}

/* sidebar: brand + navigation list */
[data-testid="stSidebar"] {{background: linear-gradient(180deg, #0D1A33 0%, #081224 100%); border-right: 1px solid {LINE};}}
.dc-brand {{display: flex; align-items: center; gap: 10px; margin: 0 0 14px 0;}}
.dc-brand b {{display: block; color: {TEXT}; font-size: 1.02rem; line-height: 1.1;}}
.dc-brand span {{color: {TEAL}; font-size: .72rem; letter-spacing: .08em; text-transform: uppercase;}}
.st-key-page [role="radiogroup"] {{gap: 2px;}}
.st-key-page label[data-testid="stRadioOption"] {{border-radius: 9px; padding: 8px 12px; margin: 0; width: 100%;
  border-left: 3px solid transparent; transition: background .15s;}}
.st-key-page label[data-testid="stRadioOption"]:hover {{background: rgba(45,212,191,.08);}}
.st-key-page label[data-testid="stRadioOption"] > div > div:first-child {{display: none;}}
.st-key-page label[data-selected="true"] {{background: rgba(45,212,191,.14); border-left-color: {TEAL};}}
.st-key-page label[data-selected="true"] p {{color: {TEXT}; font-weight: 600;}}

.dc-author {{display: flex; align-items: center; gap: 12px; margin-top: 18px; padding: 14px; border-radius: 16px;
  background: linear-gradient(160deg, #132646 0%, {PANEL} 75%); border: 1px solid {LINE};}}
.dc-author img {{width: 62px; height: 62px; border-radius: 50%; border: 3px solid transparent;
  background: linear-gradient({PANEL}, {PANEL}) padding-box, linear-gradient(135deg, {TEAL}, {PINK}) border-box;}}
.dc-author span {{display: block; color: {MUTED}; font-size: .74rem;}}
.dc-author b {{display: block; color: {TEXT}; font-size: .98rem; margin: 2px 0;}}
.dc-author a {{color: {TEAL}; font-size: .82rem; text-decoration: none;}}

/* page header */
.dc-hero {{margin: 0 0 6px 0;}}
.dc-hero h1 {{font-size: 1.9rem; font-weight: 700; margin: 0; padding: 0;
  background: linear-gradient(90deg, {TEXT} 0%, {VIOLET} 55%, {PINK} 100%); -webkit-background-clip: text; background-clip: text; color: transparent;}}

/* cards, charts and tables share one panel look */
.dc-card {{background: linear-gradient(160deg, #132646 0%, {PANEL} 70%); border: 1px solid {LINE}; border-radius: 14px;
  padding: 14px 16px; height: 100%; box-shadow: 0 6px 18px rgba(0,0,0,.25); transition: border-color .15s, transform .15s;}}
.dc-card:hover {{border-color: rgba(45,212,191,.55); transform: translateY(-1px);}}
.dc-card {{position: relative; padding-left: 60px;}}
.dc-card::before {{content: ""; position: absolute; left: 14px; top: 16px; width: 32px; height: 32px; border-radius: 10px;
  background: linear-gradient(135deg, rgba(45,212,191,.95), rgba(142,162,255,.85)); box-shadow: 0 4px 14px rgba(45,212,191,.35);}}
.dc-card .dc-label {{color: {MUTED}; font-size: 0.76rem; text-transform: uppercase; letter-spacing: .05em;}}
.dc-card .dc-value {{color: {TEXT}; font-size: 1.75rem; font-weight: 700; margin-top: 4px;}}
.dc-card .dc-note {{color: {MUTED}; font-size: 0.78rem; margin-top: 2px;}}
[data-testid="stPlotlyChart"] {{background: {PANEL}; border: 1px solid {LINE}; border-radius: 14px; padding: 6px 8px;
  box-shadow: 0 6px 18px rgba(0,0,0,.25); margin-top: 8px;}}
[data-testid="stDataFrame"] {{border: 1px solid {LINE}; border-radius: 12px; overflow: hidden;}}
[data-testid="stExpander"] {{border: 1px solid {LINE}; border-radius: 12px; background: rgba(15,30,56,.6);}}
.stTabs [data-baseweb="tab-list"] {{gap: 4px; border-bottom: 1px solid {LINE};}}
.stTabs [aria-selected="true"] {{color: {TEXT}; background: rgba(45,212,191,.12);}}
.stTabs [data-baseweb="tab-highlight"] {{background: linear-gradient(90deg, {TEAL}, {PINK});}}
.stButton > button, .stDownloadButton > button {{background: linear-gradient(90deg, {TEAL} 0%, #22A6B3 100%); color: #fff;
  border: 0; border-radius: 999px; padding: 6px 18px; font-weight: 600; box-shadow: 0 6px 18px rgba(45,212,191,.35);}}
.stButton > button:hover, .stDownloadButton > button:hover {{filter: brightness(1.08); color: #fff;}}
[data-testid="stCaptionContainer"] {{color: #AEB4CF;}}
hr {{border-color: {LINE};}}
.stTabs [data-baseweb="tab"] {{border-radius: 8px 8px 0 0; padding: 6px 14px;}}
.dc-badge {{display: inline-block; border-radius: 999px; padding: 3px 11px; font-size: 0.74rem; font-weight: 600;
            margin: 0 6px 6px 0; border: 1px solid currentColor; background: rgba(255,255,255,.03);}}
.dc-ok {{color: {GREEN};}} .dc-warn {{color: {AMBER};}} .dc-bad {{color: {RED};}} .dc-off {{color: {MUTED};}}
.dc-empty {{border: 1px dashed {LINE}; border-radius: 14px; padding: 18px; color: {MUTED}; text-align: center;
  background: rgba(15,30,56,.4);}}
/* touch targets: every interactive control at least 44 x 44 px (WCAG 2.5.5) */
label[data-testid="stRadioOption"], [data-testid="stCheckbox"] label, [data-testid="stToggle"] label,
[role="tab"], .stButton > button, .stDownloadButton > button, [data-testid="stSidebar"] a,
[data-testid="stExpandSidebarButton"], [data-testid="stSidebarCollapseButton"] button,
[data-testid="stElementToolbarButton"] button, [data-testid="stElementToolbar"] button,
[data-testid="stDateInput"] [data-baseweb="input"], [data-testid="stSelectbox"] [data-baseweb="select"] > div
  {{min-height: 44px; min-width: 44px; box-sizing: border-box;}}
label[data-testid="stRadioOption"], [data-testid="stToggle"] label, [data-testid="stCheckbox"] label {{display: flex; align-items: center;}}
.dc-author a {{display: inline-flex; align-items: center; min-height: 44px; min-width: 44px;}}
[aria-label="Choose date range"], [aria-label="Choose a date"], [aria-label="Open"], [aria-label="Close"],
[aria-label^="Help for"], [aria-label="Scroll tabs right"], [aria-label="Scroll tabs left"],
[data-testid="stTooltipHoverTarget"]
  {{min-width: 44px !important; min-height: 44px !important; display: inline-flex !important; align-items: center;
   justify-content: center; box-sizing: border-box;}}
.stTabs [role="tab"] {{flex-shrink: 0; white-space: nowrap;}}
[data-testid="stExpander"] summary {{min-height: 44px; display: flex; align-items: center;}}
button[aria-label^="Remove"], [aria-label="Clear all"],
[data-baseweb="select"] [role="button"] {{min-width: 44px !important; min-height: 44px !important;
  display: inline-flex !important; align-items: center; justify-content: center;}}
[data-baseweb="tag"] {{min-height: 44px;}}
.modebar-btn {{min-width: 44px; min-height: 44px; display: inline-flex !important; align-items: center; justify-content: center;}}
[data-testid="stHeaderActionElements"] {{display: none;}}  /* 16 px heading anchors: not needed for navigation */
:focus-visible {{outline: 2px solid {TEXT} !important; outline-offset: 2px;}}
@media (max-width: 640px) {{
  .dc-card .dc-value {{font-size: 1.2rem;}}
  .dc-hero h1 {{font-size: 1.45rem;}}
  .block-container {{padding-left: .6rem; padding-right: .6rem; padding-top: 4.2rem;}}  /* clear the fixed menu button */
}}
</style>
"""


def T(ka, georgian, english):
    return georgian if ka else english


def months(ka):
    return MONTHS_KA if ka else MONTHS_EN


def weekdays(ka):
    return WEEKDAYS_KA if ka else WEEKDAYS_EN


def unit_label(ka):
    return T(ka, "მნიშვნელობა (ერთეული დაუდასტურებელია)", "Value (unit unconfirmed)")


def apply_css():
    st.markdown(CSS, unsafe_allow_html=True)


def brand():
    st.sidebar.markdown(f'<div class="dc-brand">{LOGO}<div><b>Georgia DemandCast</b><span>Demand analytics</span></div></div>',
                        unsafe_allow_html=True)


AUTHOR_IMAGE = __import__("pathlib").Path(__file__).resolve().parents[2] / "assets/author.jpg"


def author_card(ka, linkedin=None):
    """Sidebar author card (owner-provided avatar). The LinkedIn link is shown only when configured."""
    import base64
    if not AUTHOR_IMAGE.is_file():
        return
    data = base64.b64encode(AUTHOR_IMAGE.read_bytes()).decode()
    link = f'<a href="{escape(linkedin)}" target="_blank" rel="noopener">LinkedIn ↗</a>' if linkedin else ""
    st.sidebar.markdown(
        f'<div class="dc-author"><img src="data:image/jpeg;base64,{data}" alt=""/>'
        f'<div><span>{T(ka, "ავტორი", "Author")}</span><b>{T(ka, "გიორგი ხორბალაძე", "Giorgi Khorbaladze")}</b>{link}</div></div>',
        unsafe_allow_html=True)


def hero():
    st.markdown('<div class="dc-hero"><h1>Georgia DemandCast</h1></div>', unsafe_allow_html=True)


def style(fig, title=None, height=380, legend=True):
    fig.update_layout(title=dict(text=title, font=dict(size=15)) if title else None, height=height,
                      paper_bgcolor=PANEL, plot_bgcolor=PANEL, colorway=COLORS,
                      font=dict(color=TEXT, family="Helvetica, Arial, sans-serif", size=12),
                      margin=dict(l=50, r=16, t=50 if title else 20, b=40), showlegend=legend,
                      legend=dict(orientation="h", y=-0.18, x=0), hoverlabel=dict(bgcolor="#1C2038", bordercolor=TEAL),
                      hovermode=fig.layout.hovermode or "x unified")
    fig.update_xaxes(gridcolor="rgba(39,44,71,.6)", zerolinecolor=LINE, linecolor=LINE, showspikes=False)
    fig.update_yaxes(gridcolor="rgba(39,44,71,.6)", zerolinecolor=LINE, linecolor=LINE)
    return fig


def set_language(ka):
    """Called once per run by app.py. Kept in st.session_state, i.e. per browser session (QA #42:
    a module global would be shared by simultaneous sessions)."""
    st.session_state["_dc_ka"] = bool(ka)


def _is_date(values):
    dtype = getattr(values, "dtype", None)
    if dtype is not None and dtype.kind == "M":            # numpy datetime64 / pandas datetime
        return True
    try:
        first = next(iter(values))
    except (StopIteration, TypeError):
        return False
    return hasattr(first, "year") or (isinstance(first, str) and len(first) >= 7 and first[:4].isdigit()
                                      and first[4] == "-" and first[5:7].isdigit())


def _subdaily(x):
    """True if any two consecutive x values are less than a day apart (hourly axes keep the time)."""
    import pandas as pd
    try:
        t = pd.to_datetime(pd.Series(list(x)))
    except (ValueError, TypeError):
        return False
    d = t.sort_values().diff().dropna()
    return bool(len(d)) and d.min() < pd.Timedelta(days=1)


def localize_dates(fig, ka):
    """Plotly writes month names in English on date axes (no Georgian locale is loaded), so in
    Georgian mode date ticks and hovers become numeric: dd.mm.yyyy, dd.mm HH:MM on sub-daily
    axes, mm.yyyy on monthly ones. No English month name."""
    xs = [tr.x for tr in fig.data if getattr(tr, "x", None) is not None and _is_date(tr.x)]
    if ka and xs:
        if all(isinstance(x[0], str) and len(x[0]) == 7 for x in xs):
            tick = hover = "%m.%Y"
        elif any(_subdaily(x) for x in xs):
            tick, hover = "%d.%m %H:%M", "%d.%m.%Y %H:%M"
        else:
            tick, hover = "%d.%m.%Y", "%d.%m.%Y"
        fig.update_xaxes(tickformat=tick, hoverformat=hover)
    return fig


def show_gaps(fig):
    """Lines must not bridge missing periods: on a line trace with a date x, insert a break (None)
    wherever a step exceeds the trace's most common step. Values are never filled or changed."""
    import pandas as pd
    for tr in fig.data:
        if getattr(tr, "type", None) != "scatter" or "lines" not in (tr.mode or "lines") or tr.x is None or not _is_date(tr.x):
            continue
        try:
            t = pd.to_datetime(pd.Series(list(tr.x)))
        except (ValueError, TypeError):
            continue
        if len(t) < 3 or not t.is_monotonic_increasing:
            continue
        step = t.diff().dropna()
        if step.empty or (step <= pd.Timedelta(0)).any():
            continue
        usual = step.mode().iloc[0]
        cut = [i for i, d in enumerate(step, 1) if d > usual * 1.5]
        if not cut:
            continue
        n = len(tr.x)
        arrays = {a: list(getattr(tr, a)) for a in ("customdata", "text", "hovertext")
                  if getattr(tr, a, None) is not None and not isinstance(getattr(tr, a), str)
                  and len(getattr(tr, a)) == n}       # per-point arrays: padded, never dropped
        xs, ys = list(tr.x), list(tr.y)
        for i in reversed(cut):
            xs.insert(i, t.iloc[i - 1] + usual)
            ys.insert(i, None)
            for a, vals in arrays.items():
                first = vals[0]
                vals.insert(i, [None] * len(first) if isinstance(first, (list, tuple)) or hasattr(first, "__len__")
                            and not isinstance(first, str) else None)
        tr.x, tr.y = xs, ys
        for a, vals in arrays.items():
            setattr(tr, a, vals)
        tr.connectgaps = False
    return fig


def figure_table(fig):
    """The figure's plotted points as a long table (series, x, y): the accessible twin of the chart.
    Built from the trace data itself, so the table and the chart cannot disagree."""
    import pandas as pd
    parts = []
    for i, tr in enumerate(fig.data):
        name = tr.name if getattr(tr, "name", None) else f"series {i + 1}"
        if getattr(tr, "type", None) == "heatmap":
            z = [list(r) for r in tr.z] if tr.z is not None else []
            xs = list(tr.x) if tr.x is not None else list(range(len(z[0]) if z else 0))
            ys = list(tr.y) if tr.y is not None else list(range(len(z)))
            parts.append(pd.DataFrame([{"series": name, "x": xs[c], "y": ys[r], "value": z[r][c]}
                                       for r in range(len(z)) for c in range(len(z[r]))]))
            continue
        x, y = getattr(tr, "x", None), getattr(tr, "y", None)
        if y is None and x is None:
            continue
        y = list(y) if y is not None else [None] * len(x)
        x = list(x) if x is not None else list(range(len(y)))
        if getattr(tr, "orientation", None) == "h":
            x, y = y, x
        parts.append(pd.DataFrame({"series": name, "x": x, "value": y}))
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["series", "x", "value"])


def chart(fig, key=None):
    ka = st.session_state.get("_dc_ka", True)
    table = figure_table(fig)                         # before gap breaks: the source points only
    show_gaps(fig)
    localize_dates(fig, ka)
    st.plotly_chart(fig, key=key, config={"displaylogo": False, "responsive": True})
    if not table.empty:
        with st.expander(T(ka, "გრაფიკის მონაცემები (ცხრილი)", "Chart data (table)"), expanded=False):
            st.dataframe(table, hide_index=True, key=f"{key}_parity" if key else None)


def card(label, value, note=""):
    st.markdown(f'<div class="dc-card"><div class="dc-label">{escape(label)}</div>'
                f'<div class="dc-value">{escape(value)}</div><div class="dc-note">{escape(note)}</div></div>',
                unsafe_allow_html=True)


def cards(items):
    """items: [(label, value, note)]. Wraps to two per row on narrow screens via Streamlit columns."""
    for start in range(0, len(items), 4):
        for column, item in zip(st.columns(len(items[start:start + 4])), items[start:start + 4]):
            with column:
                card(*item)


def badge(text, level="ok"):
    return f'<span class="dc-badge dc-{level}">{escape(text)}</span>'


def badges(items):
    st.markdown("".join(badge(t, lvl) for t, lvl in items), unsafe_allow_html=True)


def empty(ka, georgian, english):
    """A 'not available' state: never a made-up value."""
    st.markdown(f'<div class="dc-empty">{escape(T(ka, georgian, english))}</div>', unsafe_allow_html=True)


def fmt(value, digits=1):
    if value is None:
        return "-"
    try:
        if value != value:  # NaN
            return "-"
    except TypeError:
        return str(value)
    return f"{value:,.{digits}f}".replace(",", "\u00a0")  # 2 390.1: display only, sources unchanged


def pct(value, digits=1):
    return "-" if value is None or value != value else f"{value:+.{digits}f}%"


def heatmap(z, x, y, title=None, colorscale=[[0, "#132646"], [0.45, VIOLET], [0.8, PINK], [1, TEAL]], height=360, zmid=None, zmin=None, zmax=None):
    fig = go.Figure(go.Heatmap(z=z, x=x, y=y, colorscale=colorscale, zmid=zmid, zmin=zmin, zmax=zmax,
                               colorbar=dict(thickness=10)))
    # labels are categories (years, hours, day types): never let Plotly read "2023" as a number axis
    fig.update_yaxes(type="category")
    fig.update_xaxes(type="category")
    return style(fig, title, height, legend=False)
