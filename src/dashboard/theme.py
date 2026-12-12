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

CSS = f"""
<style>
#MainMenu, footer, [data-testid="stToolbar"] {{visibility: hidden;}}
.block-container {{padding-top: 1.2rem; max-width: 1400px;}}
[data-testid="stSidebar"] {{background: #08111E;}}
.dc-card {{background: {PANEL}; border: 1px solid {LINE}; border-radius: 12px; padding: 14px 16px; height: 100%;}}
.dc-card .dc-label {{color: {MUTED}; font-size: 0.80rem; text-transform: uppercase; letter-spacing: .04em;}}
.dc-card .dc-value {{color: {TEXT}; font-size: 1.55rem; font-weight: 600; margin-top: 4px;}}
.dc-card .dc-note {{color: {MUTED}; font-size: 0.78rem; margin-top: 2px;}}
.dc-badge {{display: inline-block; border-radius: 999px; padding: 2px 10px; font-size: 0.75rem; font-weight: 600;
            margin: 0 6px 6px 0; border: 1px solid currentColor;}}
.dc-ok {{color: {GREEN};}} .dc-warn {{color: {AMBER};}} .dc-bad {{color: {RED};}} .dc-off {{color: {MUTED};}}
.dc-empty {{border: 1px dashed {LINE}; border-radius: 12px; padding: 18px; color: {MUTED}; text-align: center;}}
@media (max-width: 640px) {{
  .dc-card .dc-value {{font-size: 1.2rem;}}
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
    return T(ka, "მნიშვნელობა (ერთეული დასადასტურებელია)", "value (unit UNCONFIRMED)")


def apply_css():
    st.markdown(CSS, unsafe_allow_html=True)


def style(fig, title=None, height=380, legend=True):
    fig.update_layout(title=dict(text=title, font=dict(size=15)) if title else None, height=height,
                      paper_bgcolor=NAVY, plot_bgcolor=PANEL, colorway=COLORS,
                      font=dict(color=TEXT, family="Helvetica, Arial, sans-serif", size=12),
                      margin=dict(l=50, r=16, t=50 if title else 20, b=40), showlegend=legend,
                      legend=dict(orientation="h", y=-0.18, x=0), hoverlabel=dict(bgcolor=PANEL))
    fig.update_xaxes(gridcolor=LINE, zerolinecolor=LINE)
    fig.update_yaxes(gridcolor=LINE, zerolinecolor=LINE)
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
