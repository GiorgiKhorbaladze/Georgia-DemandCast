"""Self-contained Plotly HTML report for src.analytics (private; never publish)."""
from html import escape

import plotly.graph_objects as go
from plotly.subplots import make_subplots

NAVY, PANEL, TEAL, TEXT = "#0B1728", "#14263B", "#42C9CA", "#E8EEF5"
COLORS = ["#42C9CA", "#F2A65A", "#8FB8FF", "#E46F8A", "#B9E07A", "#C9A2FF", "#F5D76E"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
UNIT = "MW (hourly value, as stored)"


def _style(fig, title, height=420):
    fig.update_layout(title=title, height=height, paper_bgcolor=NAVY, plot_bgcolor=PANEL,
                      font=dict(color=TEXT, family="Helvetica, Arial, sans-serif"), colorway=COLORS,
                      margin=dict(l=60, r=20, t=60, b=50), legend=dict(orientation="h", y=-0.2))
    fig.update_xaxes(gridcolor="#24384F")
    fig.update_yaxes(gridcolor="#24384F")
    return fig


def figures(data, tables, curves):
    a = tables["annual"]
    years = [str(y) for y in a.index]
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_bar(x=years, y=a["mean"], name="Mean hourly value")
    fig.add_bar(x=years, y=a["peak"], name="Peak hourly value")
    fig.add_scatter(x=years, y=a["growth_mean_pct"], name="Growth of mean per hour, %", mode="lines+markers", secondary_y=True)
    fig.update_yaxes(title_text=UNIT, secondary_y=False)
    fig.update_yaxes(title_text="%", secondary_y=True, showgrid=False)
    yield _style(fig, "Annual level and growth · წლიური დონე და ზრდა")

    m = tables["monthly"]["mean"].unstack("month")
    yield _style(go.Figure(go.Heatmap(z=m.values, x=MONTHS, y=[str(y) for y in m.index], colorscale="Teal",
                                      colorbar=dict(title="mean"))), "Monthly mean · თვიური საშუალო")

    s = tables["monthly"]["seasonal_index"].unstack("month")
    fig = go.Figure([go.Scatter(x=MONTHS, y=s.loc[y], name=str(y), mode="lines+markers") for y in s.index])
    fig.update_yaxes(title_text="monthly mean / annual mean")
    yield _style(fig, "Seasonality index · სეზონურობის ინდექსი")

    w = tables["weekly_profile"]
    yield _style(go.Figure(go.Heatmap(z=w.values, x=[str(h) for h in w.columns], y=list(w.index), colorscale="Teal",
                                      colorbar=dict(title="mean"))).update_xaxes(title_text="hour label (source)"),
                 "Weekly profile, all years · კვირის პროფილი")

    h = tables["hourly_profile_season"]
    fig = go.Figure([go.Scatter(x=h.index, y=h[c], name=c, mode="lines") for c in ["DJF", "MAM", "JJA", "SON"] if c in h])
    fig.update_xaxes(title_text="hour label (source)").update_yaxes(title_text=UNIT)
    yield _style(fig, "Hourly profile by season · საათობრივი პროფილი სეზონების მიხედვით")

    d = tables["day_types"]
    fig = go.Figure([go.Scatter(x=d.index, y=d[c], name=c, mode="lines") for c in ["weekday", "weekend", "holiday"] if c in d])
    fig.update_xaxes(title_text="hour label (source)").update_yaxes(title_text=UNIT)
    yield _style(fig, "Weekday vs weekend (holidays not applied) · სამუშაო და დასვენების დღეები")

    fig = go.Figure([go.Scatter(x=c.exceedance_pct, y=c.value, name=str(y), mode="lines") for y, c in curves.items()])
    fig.update_xaxes(title_text="share of hours equalled or exceeded, %").update_yaxes(title_text=UNIT)
    yield _style(fig, "Load duration curves · დატვირთვის ხანგრძლივობის მრუდი")

    if "monthly_yoy" in tables:
        y = tables["monthly_yoy"]["change_pct"]
        yield _style(go.Figure(go.Heatmap(z=y.values, x=MONTHS, y=[str(v) for v in y.index], colorscale="RdBu",
                                          zmid=0, colorbar=dict(title="%"))),
                     "Change vs same month of previous year, mean per hour · წინა წლის იმავე თვესთან შედარება")

    p = tables["precision_profile"]
    labels = [f"{y}-{m:02}" for y, m in p.index]
    fig = go.Figure(go.Bar(x=labels, y=p.fractional / p.hours * 100, marker_color="#F2A65A"))
    fig.update_yaxes(title_text="% of hours with fractional source values")
    yield _style(fig, "Stored precision per month (Q6, unexplained) · შენახული სიზუსტე", 360)


def _table(frame, digits=1):
    return frame.to_html(float_format=lambda v: f"{v:,.{digits}f}", border=0, classes="t")


def write_report(data, tables, curves, path, status):
    charts = [fig.to_html(full_html=False, include_plotlyjs=(i == 0), config={"displaylogo": False, "responsive": True})
              for i, fig in enumerate(figures(data, tables, curves))]
    annual = tables["annual"].copy()
    html = f"""<!DOCTYPE html><html lang="ka"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Georgia DemandCast - historical analytics (private, experimental)</title>
<style>body{{background:{NAVY};color:{TEXT};font-family:Helvetica,Arial,sans-serif;margin:0 auto;max-width:1200px;padding:16px}}
h1{{color:{TEAL}}} .warn{{border:1px solid #F2A65A;background:#2A2416;padding:12px;border-radius:8px}}
.t{{border-collapse:collapse;font-size:13px;margin:8px 0 24px}} .t td,.t th{{padding:4px 8px;border-bottom:1px solid #24384F;text-align:right}}
.scroll{{overflow-x:auto}}</style></head><body>
<h1>Georgia DemandCast · ისტორიული ანალიტიკა</h1>
<p class="warn"><b>PRIVATE, EXPERIMENTAL - do not publish.</b> {escape(status)}. Fractional values from 2023-11 are unexplained (Q6).
Growth of the mean per hour is leap-year neutral; growth of the sum is not.</p>
<h2>Annual summary</h2><div class="scroll">{_table(annual, 2)}</div>
{''.join(f'<div class="chart">{c}</div>' for c in charts)}
<h2>Duration curve points (value equalled or exceeded during P% of hours)</h2><div class="scroll">{_table(tables['duration_summary'])}</div>
<h2>Seasonality index by month</h2><div class="scroll">{_table(tables['seasonality'], 3)}</div>
<h2>Day types by year</h2><div class="scroll">{_table(tables['day_types_by_year'], 3)}</div>
<h2>Review lists (no cause assumed, nothing changed)</h2>
<p>Unusual days: {len(tables.get('unusual_days', []))} · unusual hours: {len(tables.get('hourly_anomalies', []))}
· runs of 3+ identical hours: {len(tables.get('flat_runs', []))}</p>
</body></html>"""
    path.write_text(html, encoding="utf-8")
