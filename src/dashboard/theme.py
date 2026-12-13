"""Navy/teal look, bilingual text helper, Plotly styling and small UI blocks."""
from html import escape

import plotly.graph_objects as go
import streamlit as st

NAVY, PANEL, LINE, TEAL, TEXT, MUTED = "#0B1728", "#14263B", "#24384F", "#42C9CA", "#E8EEF5", "#93A4B8"
AMBER, RED, GREEN = "#F2A65A", "#E46F8A", "#5CD69B"
COLORS = [TEAL, AMBER, "#8FB8FF", RED, "#B9E07A", "#C9A2FF", "#F5D76E", "#7FD1E8", "#FF9F80", "#A0E3C0"]
MONTHS_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTHS_KA = ["იან", "თებ", "მარ", "აპრ", "მაი", "ივნ", "ივლ", "აგვ", "სექ", "ოქტ", "ნოე", "დეკ"]
WEEKDAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WEEKDAYS_KA = ["ორშ", "სამ", "ოთხ", "ხუთ", "პარ", "შაბ", "კვი"]

LOGO = (f'<svg width="34" height="34" viewBox="0 0 34 34" aria-hidden="true">'
        f'<rect x="1" y="1" width="32" height="32" rx="9" fill="{PANEL}" stroke="{LINE}"/>'
        f'<polyline points="5,18 10,18 13,10 17,25 21,7 24,18 29,18" fill="none" stroke="{TEAL}" '
        f'stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>')

CSS = f"""
<style>
@import url('https://fonts.googleapis.com/css2?family=Noto+Sans+Georgian:wght@400;500;600;700&family=Inter:wght@400;500;600;700&display=swap');
html, body, [class*="css"], .stMarkdown, .stRadio, button, input {{font-family: 'Inter', 'Noto Sans Georgian', sans-serif;}}
#MainMenu, footer, [data-testid="stToolbar"] {{visibility: hidden;}}
[data-testid="stAppViewContainer"] {{background: radial-gradient(1200px 600px at 85% -10%, #12324A 0%, {NAVY} 55%);}}
[data-testid="stHeader"] {{background: transparent;}}
.block-container {{padding-top: 1.4rem; max-width: 1400px;}}
h1, h2, h3 {{letter-spacing: -.01em;}}
h3 {{font-weight: 700;}}
h5 {{color: {TEXT}; font-weight: 600; margin-top: .6rem;}}

/* sidebar: brand + navigation list */
[data-testid="stSidebar"] {{background: linear-gradient(180deg, #0A1626 0%, #07101C 100%); border-right: 1px solid {LINE};}}
.dc-brand {{display: flex; align-items: center; gap: 10px; margin: 0 0 14px 0;}}
.dc-brand b {{display: block; color: {TEXT}; font-size: 1.02rem; line-height: 1.1;}}
.dc-brand span {{color: {TEAL}; font-size: .72rem; letter-spacing: .08em; text-transform: uppercase;}}
.st-key-page [role="radiogroup"] {{gap: 2px;}}
.st-key-page label[data-testid="stRadioOption"] {{border-radius: 9px; padding: 8px 12px; margin: 0; width: 100%;
  border-left: 3px solid transparent; transition: background .15s;}}
.st-key-page label[data-testid="stRadioOption"]:hover {{background: rgba(66,201,202,.08);}}
.st-key-page label[data-testid="stRadioOption"] > div > div:first-child {{display: none;}}
.st-key-page label[data-selected="true"] {{background: rgba(66,201,202,.14); border-left-color: {TEAL};}}
.st-key-page label[data-selected="true"] p {{color: {TEXT}; font-weight: 600;}}

/* page header */
.dc-hero {{margin: 0 0 6px 0;}}
.dc-hero h1 {{font-size: 1.9rem; font-weight: 700; margin: 0; padding: 0;
  background: linear-gradient(90deg, {TEXT} 0%, {TEAL} 100%); -webkit-background-clip: text; background-clip: text; color: transparent;}}

/* cards, charts and tables share one panel look */
.dc-card {{background: linear-gradient(160deg, #183049 0%, {PANEL} 70%); border: 1px solid {LINE}; border-radius: 14px;
  padding: 14px 16px; height: 100%; box-shadow: 0 6px 18px rgba(0,0,0,.25); transition: border-color .15s, transform .15s;}}
.dc-card:hover {{border-color: rgba(66,201,202,.55); transform: translateY(-1px);}}
.dc-card .dc-label {{color: {MUTED}; font-size: 0.76rem; text-transform: uppercase; letter-spacing: .05em;}}
.dc-card .dc-value {{color: {TEXT}; font-size: 1.6rem; font-weight: 700; margin-top: 4px;}}
.dc-card .dc-note {{color: {MUTED}; font-size: 0.78rem; margin-top: 2px;}}
[data-testid="stPlotlyChart"] {{background: {PANEL}; border: 1px solid {LINE}; border-radius: 14px; padding: 6px 8px;
  box-shadow: 0 6px 18px rgba(0,0,0,.25); margin-top: 8px;}}
[data-testid="stDataFrame"] {{border: 1px solid {LINE}; border-radius: 12px; overflow: hidden;}}
[data-testid="stExpander"] {{border: 1px solid {LINE}; border-radius: 12px; background: rgba(20,38,59,.6);}}
.stTabs [data-baseweb="tab-list"] {{gap: 4px;}}
.stTabs [data-baseweb="tab"] {{border-radius: 8px 8px 0 0; padding: 6px 14px;}}
.dc-badge {{display: inline-block; border-radius: 999px; padding: 3px 11px; font-size: 0.74rem; font-weight: 600;
            margin: 0 6px 6px 0; border: 1px solid currentColor; background: rgba(255,255,255,.03);}}
.dc-ok {{color: {GREEN};}} .dc-warn {{color: {AMBER};}} .dc-bad {{color: {RED};}} .dc-off {{color: {MUTED};}}
.dc-empty {{border: 1px dashed {LINE}; border-radius: 14px; padding: 18px; color: {MUTED}; text-align: center;
  background: rgba(20,38,59,.4);}}
@media (max-width: 640px) {{
  .dc-card .dc-value {{font-size: 1.2rem;}}
  .dc-hero h1 {{font-size: 1.45rem;}}
  .block-container {{padding-left: .6rem; padding-right: .6rem;}}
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
    return T(ka, "სიმძლავრე (მგვტ)", "Power (MW)")


def apply_css():
    st.markdown(CSS, unsafe_allow_html=True)


def brand():
    st.sidebar.markdown(f'<div class="dc-brand">{LOGO}<div><b>Georgia DemandCast</b><span>Demand analytics</span></div></div>',
                        unsafe_allow_html=True)


def hero():
    st.markdown('<div class="dc-hero"><h1>Georgia DemandCast</h1></div>', unsafe_allow_html=True)


def style(fig, title=None, height=380, legend=True):
    fig.update_layout(title=dict(text=title, font=dict(size=15)) if title else None, height=height,
                      paper_bgcolor=PANEL, plot_bgcolor=PANEL, colorway=COLORS,
                      font=dict(color=TEXT, family="Helvetica, Arial, sans-serif", size=12),
                      margin=dict(l=50, r=16, t=50 if title else 20, b=40), showlegend=legend,
                      legend=dict(orientation="h", y=-0.18, x=0), hoverlabel=dict(bgcolor="#0F2236", bordercolor=TEAL),
                      hovermode=fig.layout.hovermode or "x unified")
    fig.update_xaxes(gridcolor="rgba(36,56,79,.6)", zerolinecolor=LINE, linecolor=LINE, showspikes=False)
    fig.update_yaxes(gridcolor="rgba(36,56,79,.6)", zerolinecolor=LINE, linecolor=LINE)
    return fig


def chart(fig, key=None):
    st.plotly_chart(fig, key=key, config={"displaylogo": False, "responsive": True})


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
    return f"{value:,.{digits}f}"


def pct(value, digits=1):
    return "-" if value is None or value != value else f"{value:+.{digits}f}%"


def heatmap(z, x, y, title=None, colorscale="Teal", height=360, zmid=None, zmin=None, zmax=None):
    fig = go.Figure(go.Heatmap(z=z, x=x, y=y, colorscale=colorscale, zmid=zmid, zmin=zmin, zmax=zmax,
                               colorbar=dict(thickness=10)))
    return style(fig, title, height, legend=False)
