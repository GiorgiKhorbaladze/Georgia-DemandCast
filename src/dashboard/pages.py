"""The ten dashboard pages. Each takes a Context and shows only what the data supports:
a missing archive, result or forecast is shown as 'not available', never as a value."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src import results as res
from src.dashboard import derived
from src.dashboard.theme import (AMBER, COLORS, GREEN, MUTED, RED, TEAL, T, badges, cards, chart, empty, fmt,
                                 heatmap, months, pct, style, unit_label, weekdays)
from src.datasource import year_text


@dataclass
class Context:
    ka: bool
    archive: object = None            # datasource.Archive or None
    results: dict = field(default_factory=dict)
    today: object = None              # date used for freshness, UTC
    live: dict = None                 # src.live.dashboard_feed.load(...) result, after the viewer gate
    day_ahead: dict = None            # src.live.dashboard_feed.load_day_ahead(...) result
    ops: bool = False
    public: bool = False              # anonymous visitor (public read-only mode)
    dsn: str = None                   # read-only store for plan/forecast vs actual, or None

    @property
    def frame(self):
        return self.archive.frame if self.archive is not None else None


PAGES = [
    ("overview", "მიმოხილვა", "Overview"),
    ("consumption", "ისტორიული მოხმარება", "Historical consumption"),
    ("plan_fact", "გეგმა და ფაქტი", "Plan vs actual"),
    ("forecast_fact", "პროგნოზი და ფაქტი", "Forecast vs actual"),
    ("methodology", "მეთოდოლოგია", "Methodology"),
    # Further analysis: listed under the sidebar toggle "დამატებითი ანალიზი".
    ("actual", "ფაქტობრივი მოთხოვნა", "Actual Demand"),
    ("forecasts", "პროგნოზები", "Forecasts"),
    ("history", "ისტორია", "History"),
    ("weather", "ამინდი და მოთხოვნა", "Weather & Demand"),
    ("profiles", "დატვირთვის პროფილები", "Load Profiles"),
    ("models", "მოდელები და სიზუსტე", "Models & Accuracy"),
    ("downloads", "ჩამოტვირთვები", "Downloads"),
    ("quality", "მონაცემთა ხარისხი", "Data Quality"),
]
MAIN_PAGES = 5
HORIZON_NAMES = {
    "rolling24": ("მცოცავი 24 სთ", "Rolling 24h"), "day_ahead": ("ფიქსირებული დღით ადრე", "Fixed Day-Ahead"),
    "d7": ("7 დღე", "7 days"), "d30": ("30 დღე", "30 days"), "m12": ("12 თვე (თვიური ჯამი)", "12 months (monthly sum)"),
}
PERIOD_NAMES = {"validation": ("ვალიდაცია 2024", "Validation 2024"), "test": ("ტესტი 2025", "Test 2025"),
                "test2026": ("დამოუკიდებელი ტესტი 2026 (ნაწილობრივი წელი)", "Independent test 2026 (partial year)")}


def derived_visible(ctx, dataset):
    """Owner-derived findings (event registry, quality notes) are shown only next to a real archive,
    and to anonymous visitors only once `dataset` is approved in config/public_datasets.json."""
    if ctx.archive is None or ctx.archive.origin == "synthetic":
        return False
    if ctx.public:
        from src import public
        return public.approved(dataset)
    return True


def _event_dates():
    """Confirmed system-event dates from the private registry (events.registry_path()) (dates only: hour bounds are
    UNCONFIRMED and are never drawn as clock times)."""
    from src import events
    try:
        return [(pd.Timestamp(e["date"]), e["category"]) for e in events.load_registry()["events"]]
    except (OSError, ValueError, KeyError):
        return []


def _mark_events(fig, ctx, start=None):
    if not derived_visible(ctx, "event_registry"):
        return
    ka = ctx.ka
    for day, category in _event_dates():
        if start is not None and day < start:
            continue
        fig.add_vrect(x0=day, x1=day + pd.Timedelta(days=1), fillcolor=RED, opacity=0.12, line_width=0)
        fig.add_annotation(x=day, y=1, yref="paper", text=T(ka, "ავარია", "Blackout") if category == "BLACKOUT" else category,
                           showarrow=False, font=dict(size=10, color=RED), yanchor="bottom")
    return fig


def _no_archive(ctx):
    empty(ctx.ka, "ისტორიული მონაცემები დაკავშირებული არ არის: ეს გვერდი ცარიელია. ციფრები არ გამოჩნდება, სანამ მონაცემები არ დაუკავშირდება.",
          "Historical data is not connected: this page is empty. No figures are shown until data is connected.")


def _positions(frame):
    """Plot position: date + (hour label - 1) h = the hour's start, Asia/Tbilisi (owner-confirmed rule)."""
    return frame.source_date + pd.to_timedelta(frame.source_hour - 1, unit="h")


def _freshness(ctx):
    if ctx.frame is None:
        return None, None
    last = ctx.frame.source_date.max().date()
    today = ctx.today or datetime.now(timezone.utc).date()
    return last, (today - last).days


def status_badges(ctx):
    ka = ctx.ka
    items = []
    if ctx.archive is None:
        items.append((T(ka, "არქივი: არ არის დაკავშირებული", "Archive: not connected"), "bad"))
    else:
        last, lag = _freshness(ctx)
        items.append((T(ka, f"არქივი: {last}-მდე", f"Archive: to {last}"), "ok"))
        items.append((T(ka, f"ბოლო დაკვირვებიდან {lag} დღე", f"{lag} days since last observation"), "warn" if lag > 2 else "ok"))
    live = ctx.live or {}
    if live.get("latest_slot"):
        items.append((T(ka, "სსე · ", "GSE · ") + live["latest_slot"].replace("T", " ") + " · UTC+4", "ok" if live["state"] == "ok" else "warn"))
    else:
        items.append((T(ka, "სსე-ის მიმდინარე მონაცემები მიუწვდომელია", "GSE live data unavailable"), "off"))
    if not ctx.ops:
        items.append((T(ka, "გაცემული პროგნოზები: არ არის", "Issued forecasts: none"), "off"))
    items.append((T(ka, "სიმძლავრე · მგვტ", "Power · MW"), "ok"))
    badges(items)


# ---------------- 1. Overview ----------------

def overview(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "მიმოხილვა", "Overview"))
    status_badges(ctx)
    if (ctx.live or {}).get("direct"):
        direct_summary(ctx)
    if ctx.frame is None:
        _no_archive(ctx)
        return
    t = derived.tables(ctx.archive.sha256, ctx.frame, origin=ctx.archive.origin)
    a = t["annual"]
    year = int(a.index.max())
    row = a.loc[year]
    if bool(row.complete):
        growth_note = T(ka, "წინა წელთან: ", "vs previous year: ") + pct(row.growth_mean_pct)
    else:
        growth_note = T(ka, f"ნაწილობრივი წელი: დაფარვა {row.coverage_pct:.1f}%; შედარება - იხ. „ისტორია“, იგივე პერიოდი",
                        f"Partial year: coverage {row.coverage_pct:.1f}%; comparison - see History, same period")
    cards([
        (T(ka, f"{year}: საშუალო საათური", f"{year}: mean per hour"), fmt(row["mean"]), growth_note),
        (T(ka, f"{year}: მაქსიმუმი", f"{year}: peak"), fmt(row.peak),
         T(ka, f"{row.peak_date} · საათი {row.peak_hour_label}", f"{row.peak_date} · hour label {row.peak_hour_label}")),
        (T(ka, f"{year}: მინიმუმი", f"{year}: minimum"), fmt(row["min"]),
         T(ka, f"{row.min_date} · საათი {row.min_hour_label}", f"{row.min_date} · hour label {row.min_hour_label}")),
        (T(ka, "დატვირთვის კოეფიციენტი", "Load factor"), fmt(row.load_factor, 3),
         T(ka, "CAGR (სრული წლები): ", "CAGR (complete years): ") + pct(t["cagr_mean"])),
    ])
    st.caption(unit_label(ka) + T(ka, ". ზრდა გამოთვლილია საათურ საშუალოზე (ნაკიან წელს არ ექვემდებარება).",
                                  ". Growth uses the mean per hour (leap-year neutral)."))
    days = t["days"]
    recent = days["mean"].iloc[-365:]
    fig = go.Figure()
    fig.add_scatter(x=recent.index, y=recent, name=T(ka, "დღიური საშუალო", "Daily mean"), line=dict(color=COLORS[2], width=1))
    fig.add_scatter(x=recent.index, y=recent.rolling(7).mean(), name=T(ka, "7-დღიანი საშუალო", "7-day mean"),
                    line=dict(color=TEAL, width=2.5))
    _mark_events(fig, ctx, recent.index.min())
    chart(style(fig, T(ka, "ბოლო 365 დღე", "Last 365 days")), "ov_recent")
    left, right = st.columns(2)
    with left:
        last_day = ctx.frame.source_date.max()
        week_before = last_day - pd.Timedelta(days=7)
        fig = go.Figure()
        for day, name, color in ((last_day, str(last_day.date()), TEAL), (week_before, str(week_before.date()), MUTED)):
            part = ctx.frame[ctx.frame.source_date == day]
            fig.add_scatter(x=part.source_hour, y=part.source_value, name=name, line=dict(color=color))
        fig.update_xaxes(title_text=T(ka, "საათის ნიშნული", "Hour label"), dtick=2)
        chart(style(fig, T(ka, "ბოლო დღის პროფილი და კვირით ადრე", "Last day profile and one week earlier")), "ov_day")
    with right:
        st.markdown("**" + T(ka, "პროგნოზის სტატუსი", "Forecast status") + "**")
        tour = ctx.results.get("tournament_validation")
        if ctx.public and ctx.archive.origin == "published":
            st.markdown(T(ka, "[ექვსი მოდელის ისტორიული რეიტინგი](?page=models)", "[Historical ranking of six models](?page=models)"))
        elif tour and "day_ahead" in tour.get("horizons", {}):
            models = {k: v for k, v in tour["horizons"]["day_ahead"]["models"].items() if "mae" in v}
            best = min(models, key=lambda k: models[k]["mae"])
            naive = models.get("daily_naive", {}).get("mae")
            st.markdown(T(ka, f"ისტორიულ ტესტში (ვალიდაცია 2024, ფიქსირებული დღით ადრე) საუკეთესო MAE: **{best}** - {fmt(models[best]['mae'])}"
                              + (f"; საბაზისო (დღიური სეზონური) - {fmt(naive)}." if naive else "."),
                          f"Historical backtest (validation 2024, fixed day-ahead) best MAE: **{best}** - {fmt(models[best]['mae'])}"
                              + (f"; baseline (daily seasonal naive) - {fmt(naive)}." if naive else ".")))
        else:
            empty(ka, "ისტორიული ტესტის შედეგები ჯერ არ არის დაკავშირებული.", "Backtest results are not connected yet.")
        if not ctx.ops:
            st.info(T(ka, "DemandCast-ის ოპერატიული პროგნოზები ჯერ არ გაიცემა.",
                      "No production model is selected. No operational forecasts are issued yet."))


# ---------------- 2. Actual Demand ----------------

def actual(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "ფაქტობრივი მოთხოვნა", "Actual Demand"))
    status_badges(ctx)
    live_section(ctx)
    if ctx.frame is None:
        _no_archive(ctx)
        return
    frame = ctx.frame
    first, last = frame.source_date.min().date(), frame.source_date.max().date()
    default_start = max(first, last - pd.Timedelta(days=13).to_pytimedelta())
    picked = st.date_input(T(ka, "პერიოდი", "Period"), value=(default_start, last), min_value=first, max_value=last, key="act_range")
    start, end = (picked if isinstance(picked, (tuple, list)) and len(picked) == 2 else (default_start, last))
    part = frame[(frame.source_date.dt.date >= start) & (frame.source_date.dt.date <= end)]
    if len(part) > 24 * 120:
        st.caption(T(ka, "გრძელი პერიოდი: ნაჩვენებია დღიური საშუალო, მინიმუმი და მაქსიმუმი.",
                     "Long period: daily mean, minimum and maximum are shown."))
        d = part.groupby("source_date").source_value.agg(["mean", "min", "max"])
        fig = go.Figure()
        fig.add_scatter(x=d.index, y=d["max"], name=T(ka, "მაქსიმუმი", "Max"), line=dict(color=AMBER, width=1))
        fig.add_scatter(x=d.index, y=d["min"], name=T(ka, "მინიმუმი", "Min"), line=dict(color=COLORS[2], width=1),
                        fill="tonexty", fillcolor="rgba(66,201,202,0.10)")
        fig.add_scatter(x=d.index, y=d["mean"], name=T(ka, "საშუალო", "Mean"), line=dict(color=TEAL, width=2))
    else:
        fig = go.Figure(go.Scatter(x=_positions(part), y=part.source_value, name=T(ka, "საათური", "Hourly"),
                                   line=dict(color=TEAL, width=1.6)))
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, f"{start} - {end}", f"{start} - {end}"), 420), "act_main")
    st.caption(T(ka, "ღერძის პოზიცია = საათის დასაწყისი: თარიღი + (საათის ნიშნული - 1), თბილისის დრო (მფლობელის მიერ დადასტურებული წესი).",
                 "Axis position = hour start: date + (hour label - 1), Tbilisi time (owner-confirmed rule)."))
    if len(part):
        cards([
            (T(ka, "საათები", "Hours"), f"{len(part):,}", ""),
            (T(ka, "საშუალო", "Mean"), fmt(part.source_value.mean()), ""),
            (T(ka, "მაქსიმუმი", "Peak"), fmt(part.source_value.max()), ""),
            (T(ka, "მინიმუმი", "Minimum"), fmt(part.source_value.min()), ""),
        ])


LIVE_STATES = {
    "not_approved": ("საჯარო გამოქვეყნება ელოდება მფლობელის თანხმობას: არააქტიური.", "Public display awaits the owner's approval: inactive.", "off"),
    "missing": ("ოპერატიული საცავი არ არის დაკავშირებული: მონაცემები არ ჩანს.", "No live store is connected: no live data is shown.", "off"),
    "unreadable": ("ოპერატიული საცავი ვერ წაიკითხა.", "The live store could not be read.", "bad"),
    "empty": ("ოპერატიულ საცავში ფაქტობრივი ჩანაწერები ჯერ არ არის.", "The live store holds no actual records yet.", "warn"),
    "stale": ("ოპერატიული მონაცემები მოძველებულია.", "Live data is stale.", "warn"),
    "degraded": ("ოპერატიული მონაცემები შეზღუდულია (არასრული საათი ან სარეზერვო არხი).", "Live data is degraded (incomplete hour or failover channel).", "warn"),
    "ok": ("ოპერატიული მონაცემები განახლებულია.", "Live data is current.", "ok"),
}


def direct_summary(ctx):
    feed, ka = ctx.live, ctx.ka
    if feed.get("latest_value") is None:
        st.info(T(ka, "სსე-ის ბოლო ჩანაწერი ვერ მივიღეთ.", "Latest GSE observation unavailable."))
        return
    title = T(ka, "სსე · ბოლო 3-წუთიანი ჩანაწერი", "GSE · latest 3-minute observation")
    if feed["state"] == "stale":
        st.warning(T(ka, "ჩანაწერი მოძველებულია", "Stale observation"))
    st.metric(title, str(feed["latest_value"]) + " MW")
    st.caption(f'{feed["latest_slot"]} · UTC+4 · QUALITY {feed.get("latest_quality", "-")} · ' +
               T(ka, "გვერდის გახსნისას მონაცემები ახლდება მაქსიმუმ 3 წუთში ერთხელ. სიმძლავრე - მგვტ.",
                 "Refresh on page access at most every 3 minutes. Power in MW."))


def live_section(ctx):
    """Live hourly means from the read-only store bridge. Research display: the 3-minute series
    is not confirmed to match the historical archive; its 3-minute slot-to-hour grouping is experimental."""
    ka = ctx.ka
    st.markdown("##### " + T(ka, "ოპერატიული მონაცემები (სსე, 3-წუთიანი → საათური)", "Live data (GSE, 3-minute → hourly)"))
    feed = ctx.live or {"state": "missing", "hours": []}
    ka_text, en_text, level = LIVE_STATES.get(feed["state"], LIVE_STATES["unreadable"])
    items = [(T(ka, ka_text, en_text), level)]
    if feed.get("latest_slot"):
        lag = feed.get("lag_minutes")
        items += [(T(ka, f"ბოლო სლოტი {feed['latest_slot']} (თბილისი)", f"Latest slot {feed['latest_slot']} (Tbilisi)"), level),
                  (T(ka, f"დაყოვნება {lag:,.0f} წთ", f"Lag {lag:,.0f} min") if lag is not None else "-", level),
                  (T(ka, f"არხი: {feed['latest_channel']}", f"Channel: {feed['latest_channel']}"), "ok" if feed["latest_channel"] == "gse" else "warn")]
    badges(items)
    if feed.get("direct"):
        direct_summary(ctx)
        st.caption(T(ka, "წყარო - სსე-ის 3-წუთიანი ექსპორტი. ერთი ჩანაწერი საათობრივ საშუალოს არ წარმოადგენს.",
                     "Source - GSE 3-minute export. A single observation is not an hourly mean."))
        return
    if not feed["hours"]:
        return
    hours = pd.DataFrame(feed["hours"])
    fig = go.Figure()
    x = pd.to_datetime(hours.date) + pd.to_timedelta(hours.hour_label - 1, unit="h")
    fig.add_scatter(x=x, y=hours["mean"], name=T(ka, "საათური საშუალო", "Hourly mean"), line=dict(color=TEAL, width=2))
    bad = hours[~hours.complete]
    if len(bad):
        fig.add_scatter(x=x[~hours.complete], y=bad["mean"], mode="markers", name=T(ka, "არასრული საათი", "Incomplete hour"),
                        marker=dict(color=AMBER, size=8))
    chart(style(fig, T(ka, "ბოლო საათები (ოპერატიული)", "Recent hours (live)"), 320), "act_live")
    shown = hours[["date", "hour_label", "mean", "slots", "complete", "channels"]].copy()
    shown["channels"] = shown.channels.map(lambda c: ", ".join(f"{k}:{v}" for k, v in c.items()))
    st.dataframe(shown.iloc[::-1], hide_index=True)
    st.caption(T(ka, f"წყარო: სსე-ის 3-წუთიანი ექსპორტი (სარეზერვო: Pipeworx); მიღების დრო (UTC): {feed.get('latest_received_utc', '-')}. "
                     "3-წუთიანი ჩანაწერების საათებად დაჯგუფება („end“) ექსპერიმენტულია, ისტორიულ არქივთან თანხვედრა დადასტურებული არ არის; გამოტოვებული სლოტები არ ივსება.",
                 f"Source: GSE 3-minute export (failover: Pipeworx); received (UTC): {feed.get('latest_received_utc', '-')}. "
                 "The 3-minute slot-to-hour grouping ('end') is experimental and equivalence with the historical archive is UNCONFIRMED; missing slots are never filled."))


def gse_day_ahead_section(ctx):
    """GSE's own published day-ahead forecast (not ours), with receipt and source times."""
    ka = ctx.ka
    st.markdown("##### " + T(ka, "სსე-ის დღით ადრე პროგნოზი (სსე-ის გამოქვეყნებული)", "GSE day-ahead forecast (published by GSE)"))
    feed = ctx.day_ahead or {"state": "missing", "days": []}
    ka_text, en_text, level = LIVE_STATES.get(feed["state"], LIVE_STATES["unreadable"])
    ka_text = ka_text.replace("ფაქტობრივი ჩანაწერები", "პროგნოზები")
    en_text = en_text.replace("actual records", "forecasts")
    badges([(T(ka, ka_text, en_text), level)])
    if feed.get("direct") and not feed["days"]:
        st.info(T(ka, "სსე-ის პროგნოზი ვერ მივიღეთ.", "GSE forecast unavailable."))
        return
    if not feed["days"]:
        return
    fig = go.Figure()
    for k, day in enumerate(feed["days"]):
        fig.add_scatter(x=list(range(1, 25)), y=day["values"], name=day["date"],
                        line=dict(color=[MUTED, COLORS[2], TEAL][k - len(feed["days"]) + 3], width=2))
    fig.update_xaxes(title_text=T(ka, "საათის ნიშნული", "Hour label"), dtick=2)
    chart(style(fig, T(ka, "საერთო მოხმარება - სსე-ის პროგნოზი", "Total consumption - GSE forecast"), 320), "fc_gse_da")
    last = feed["days"][-1]
    if feed.get("direct"):
        st.caption(T(ka, "სსე · მიღების დრო (UTC) ", "GSE · received (UTC) ") + last["received_utc"] +
                   T(ka, " · მგვტ", " · MW"))
        return
    st.caption(T(ka, f"არხი: {last['channel']} · მიღებულია (UTC): {last['received_utc']} · წყაროს დრო: {last['source_last_modified_utc'] or '-'} · ვერსია {last['revision']}. სიმძლავრე - მგვტ.",
                 f"Channel: {last['channel']} · received (UTC): {last['received_utc']} · source time: {last['source_last_modified_utc'] or '-'} · revision {last['revision']}. Power in MW."))


# ---------------- 3. Forecasts ----------------

def forecasts(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "პროგნოზები", "Forecasts"))
    gse_day_ahead_section(ctx)
    if not ctx.ops:
        st.markdown("##### " + T(ka, "გაცემული (პროსპექტული) პროგნოზები", "Issued (prospective) forecasts"))
        empty(ka, "ოპერატიული პროგნოზები ჯერ არ გაიცემა: საწარმოო მოდელის არჩევა და რეესტრის (issued_at, ამინდის ვერსია, მოდელის ვერსია, შეყვანის cutoff) ამოქმედება საჭიროებს CENTRAL-ის გადაწყვეტილებას.",
              "No operational forecasts are issued yet: selecting a production model and starting the registry (issued_at, weather vintage, model version, input cutoff) need a CENTRAL decision.")
    if ctx.public and ctx.archive is not None and ctx.archive.origin == "published":
        from src.dashboard.compare import render
        render(ctx, "fc")
        return
    st.markdown("##### " + T(ka, "ისტორიული ტესტი (backtest) - არ არის პროგნოზი", "Historical backtest - not a forecast"))
    periods = [p for p in res.PERIODS if res.has(ctx.results, f"forecasts_{p}_day_ahead")]
    if not periods:
        empty(ka, "ისტორიული ტესტის პროგნოზები დაკავშირებული არ არის.", "Backtest forecasts are not connected.")
        return
    bundle = ctx.results.get("bundle", {})
    if ctx.archive is not None and bundle.get("archive_sha256") and bundle["archive_sha256"] != ctx.archive.sha256:
        st.warning(T(ka, "შედეგები სხვა არქივზეა გამოთვლილი (SHA-256 არ ემთხვევა).",
                     "These results were computed on a different archive (SHA-256 differs)."))
    period = st.radio(T(ka, "პერიოდი", "Period"), periods, horizontal=True, key="fc_period",
                      format_func=lambda p: PERIOD_NAMES[p][0 if ka else 1])
    table = ctx.results[f"forecasts_{period}_day_ahead"]
    start = pd.Timestamp(bundle.get("series_start", "2021-01-01"))
    table = table.assign(date=start + pd.to_timedelta(table.target // 24, unit="D"), label=table.target % 24 + 1)
    model_columns = [c for c in table.columns if c not in ("cutoff", "target", "actual", "date", "label")]
    dates = sorted(table.date.dt.date.unique())
    day = st.select_slider(T(ka, "სამიზნე დღე", "Target day"), options=dates, value=dates[-1], key="fc_day")
    default = [m for m in ("daily_naive", "ridge_weather", "ensemble_ml_mean") if m in model_columns] or model_columns[:2]
    chosen = st.multiselect(T(ka, "მოდელები", "Models"), model_columns, default=default, key="fc_models")
    part = table[table.date.dt.date == day]
    fig = go.Figure(go.Scatter(x=part.label, y=part.actual, name=T(ka, "ფაქტი", "Actual"), line=dict(color="#FFFFFF", width=2.5)))
    for i, m in enumerate(chosen):
        fig.add_scatter(x=part.label, y=part[m], name=m, line=dict(color=COLORS[i % len(COLORS)], dash="dot"))
    fig.update_xaxes(title_text=T(ka, "საათის ნიშნული", "Hour label"), dtick=2)
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, f"{day}: ფაქტი და ისტორიული ტესტის პროგნოზები (cutoff: D-1, საათი 12)",
                       f"{day}: actual and backtest forecasts (cutoff: D-1, hour label 12)"), 420), "fc_day_chart")
    if chosen:
        err = pd.DataFrame({m: (part[m] - part.actual).abs().mean() for m in chosen}, index=["MAE"]).T
        st.dataframe(err.style.format("{:,.1f}"))


# ---------------- 4. History ----------------

def _holiday_toggle(ctx, key):
    return st.toggle(T(ctx.ka, "დღესასწაულები", "Public holidays"), value=False, key=key,
                     help=T(ctx.ka, "შრომის კოდექსი, მ. 20; მფლობელის მიერ დადასტურებული.",
                            "Labour Code Art. 20; confirmed by the owner."))


def history(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "ისტორია", "History"))
    if ctx.frame is None:
        _no_archive(ctx)
        return
    t = derived.tables(ctx.archive.sha256, ctx.frame, origin=ctx.archive.origin)
    a = t["annual"]
    years = [str(y) for y in a.index]
    fig = go.Figure()
    fig.add_bar(x=years, y=a["mean"], name=T(ka, "საშუალო საათური", "Mean per hour"), marker_color=TEAL)
    fig.add_bar(x=years, y=a["peak"], name=T(ka, "მაქსიმუმი", "Peak"), marker_color=AMBER)
    fig.add_bar(x=years, y=a["min"], name=T(ka, "მინიმუმი", "Minimum"), marker_color=COLORS[2])
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, "წლიური დონე", "Annual level")), "hi_annual")
    shown = a[["hours", "coverage_pct", "sum", "mean", "peak", "peak_date", "peak_hour_label", "min", "min_date", "min_hour_label",
               "load_factor", "growth_mean_pct", "growth_sum_pct", "growth_peak_pct"]]
    st.dataframe(shown.style.format({"sum": "{:,.0f}", "mean": "{:,.1f}", "peak": "{:,.1f}", "min": "{:,.1f}",
                                     "load_factor": "{:.3f}", "growth_mean_pct": "{:+.2f}", "growth_sum_pct": "{:+.2f}",
                                     "growth_peak_pct": "{:+.2f}", "coverage_pct": "{:.1f}"}, na_rep="-"))
    if not a["complete"].all():
        st.caption(T(ka, "ნაწილობრივი წლისთვის ზრდა არ გამოითვლება სრულ წელთან შედარებით; იხ. „იგივე კალენდარული პერიოდი“ ქვემოთ.",
                     "No growth is computed for a partial year against a full year; see 'Same calendar period' below."))
    st.markdown("##### " + T(ka, "იგივე კალენდარული პერიოდი", "Same calendar period"))
    from src.analytics import same_period
    sp = same_period(t["data"])
    st.caption(T(ka, f"ყოველი წელი ერთსა და იმავე ფანჯარაში: {sp.attrs['window']} (ბოლო დაკვირვებამდე). ფანჯარა მოიცავს ავარიის დღეებს, თუ ისინი მასშია.",
                 f"Each year over the same window: {sp.attrs['window']} (to the last observation). The window includes blackout days where they fall in it."))
    st.dataframe(sp.style.format({"sum": "{:,.0f}", "mean": "{:,.1f}", "peak": "{:,.1f}", "min": "{:,.1f}",
                                  "growth_mean_pct": "{:+.2f}", "growth_peak_pct": "{:+.2f}", "growth_min_pct": "{:+.2f}"}, na_rep="-"))
    st.caption(T(ka, f"CAGR (საშუალო საათური, {a.index.min()}-{a.index.max()}): {pct(t['cagr_mean'], 2)}. sum - ენერგია (მგვტსთ), mean, peak და min - სიმძლავრე (მგვტ).",
                 f"CAGR (mean per hour, {a.index.min()}-{a.index.max()}): {pct(t['cagr_mean'], 2)}. sum in MWh, mean, peak and min in MW."))
    m = t["monthly"]["mean"].unstack("month")
    left, right = st.columns(2)
    with left:
        chart(heatmap(m.values, months(ka), [str(y) for y in m.index], T(ka, "თვიური საშუალო", "Monthly mean")), "hi_month")
    with right:
        yoy = t["monthly_yoy"]["change_pct"]
        chart(heatmap(yoy.values, months(ka), [str(y) for y in yoy.index], T(ka, "წინა წლის იმავე თვესთან, %", "Change vs same month last year, %"),
                      colorscale="RdBu", zmid=0), "hi_yoy")
    s = t["seasonality"]
    fig = go.Figure()
    fig.add_scatter(x=months(ka), y=s["max"], line=dict(width=0), showlegend=False, hoverinfo="skip")
    fig.add_scatter(x=months(ka), y=s["min"], fill="tonexty", fillcolor="rgba(66,201,202,0.15)", line=dict(width=0),
                    name=T(ka, "დიაპაზონი", "Range"))
    fig.add_scatter(x=months(ka), y=s["mean"], name=T(ka, "საშუალო ინდექსი", "Mean index"), line=dict(color=TEAL, width=2.5))
    chart(style(fig, T(ka, "სეზონურობის ინდექსი (თვის საშუალო / წლის საშუალო)", "Seasonality index (monthly mean / annual mean)")), "hi_season")

    st.markdown("##### " + T(ka, "პერიოდების შედარება", "Compare periods"))
    from src.analytics import compare_periods
    ylist = list(a.index)
    c1, c2, c3 = st.columns(3)
    with c1:
        mode = st.radio(T(ka, "დონე", "Level"), ["year", "month"], horizontal=True, key="cmp_mode",
                        format_func=lambda v: T(ka, "წელი", "Year") if v == "year" else T(ka, "თვე", "Month"))
    with c2:
        y1 = st.selectbox(T(ka, "პირველი წელი", "First year"), ylist, index=max(len(ylist) - 2, 0), key="cmp_y1")
    with c3:
        y2 = st.selectbox(T(ka, "მეორე წელი", "Second year"), ylist, index=len(ylist) - 1, key="cmp_y2")
    if mode == "month":
        month = st.selectbox(T(ka, "თვე", "Month"), range(1, 13), format_func=lambda i: months(ka)[i - 1], key="cmp_m")
        first, second = (y1, month), (y2, month)
    else:
        first, second = y1, y2
    try:
        table = compare_periods(t["data"], first, second)
        st.dataframe(table.style.format("{:,.2f}", na_rep="-"))
    except ValueError:
        empty(ka, "ერთ-ერთ პერიოდში მონაცემები არ არის.", "One of the periods has no data.")

    st.markdown("##### " + T(ka, "უმაღლესი და უდაბლესი საათები", "Highest and lowest hours"))
    year = st.selectbox(T(ka, "წელი", "Year"), ylist[::-1], key="hi_extreme_year")
    part = t["data"][t["data"].year == year]
    cols = ["source_date", "source_hour", "source_value", "day_type"]
    left, right = st.columns(2)
    with left:
        st.dataframe(part.nlargest(10, "source_value")[cols].assign(source_date=lambda d: d.source_date.dt.date), hide_index=True)
    with right:
        st.dataframe(part.nsmallest(10, "source_value")[cols].assign(source_date=lambda d: d.source_date.dt.date), hide_index=True)

    st.markdown("##### " + T(ka, "უჩვეულო დღეები (განსახილველად)", "Unusual days (for review)"))
    st.caption(T(ka, "დღის საშუალო შედარებულია იმავე კვირის დღეებთან ±4 კვირაში (რობასტული ქულა ≥ 3.5). მიზეზი არ არის დადგენილი; არაფერი წაიშლება.",
                 "Daily mean against the same weekday ±4 weeks (robust score ≥ 3.5). No cause is assumed; nothing is removed."))
    st.dataframe(t["unusual_days"].style.format({"mean": "{:,.1f}", "neighbour_median": "{:,.1f}", "ratio": "{:.3f}",
                                                 "robust_score": "{:+.1f}"}))
    if _holiday_toggle(ctx, "hi_hol"):
        h = derived.tables(ctx.archive.sha256, ctx.frame, True, origin=ctx.archive.origin)["holiday_impact"]
        st.caption(T(ka, f"დღესასწაულის დღის საშუალო / იმავე კვირის დღის მედიანა: მედიანა {h.ratio.median():.2f} ({len(h)} დღე).",
                     f"Holiday daily mean / same-weekday median: median {h.ratio.median():.2f} ({len(h)} days). "))
        st.dataframe(h.style.format({"mean": "{:,.1f}", "neighbour_median": "{:,.1f}", "ratio": "{:.3f}"}))


# ---------------- 5. Weather & Demand ----------------

def weather(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "ამინდი და მოთხოვნა", "Weather & Demand"))
    sens = ctx.results.get("weather_sensitivity")
    temp = ctx.results.get("daily_temperature")
    if not sens and ctx.ops:
        return
    if not sens:
        empty(ka, "ამინდის ანალიზის შედეგები დაკავშირებული არ არის.", "Weather analysis results are not connected.")
        return
    best = sens.get("best_by_holdout_mae")
    w = pd.DataFrame(sens["weightings"]).T
    b = sens["weightings"][best]
    cards([
        (T(ka, "გათბობის ბალანსის წერტილი", "Heating balance point"), f"{b['base_heat']:.1f} °C", best),
        (T(ka, "გაგრილების ბალანსის წერტილი", "Cooling balance point"), f"{b['base_cool']:.1f} °C", best),
        (T(ka, "გათბობის მგრძნობელობა", "Heating slope"), fmt(b["heat_slope_per_degC"]), T(ka, "ერთეული/°C", "units/°C")),
        (T(ka, "გაგრილების მგრძნობელობა", "Cooling slope"), fmt(b["cool_slope_per_degC"]), T(ka, "ერთეული/°C", "units/°C")),
    ])
    if temp is not None and ctx.frame is not None:
        temp = temp.assign(date=pd.to_datetime(temp.date))
        daily_mean = ctx.frame.groupby("source_date").source_value.mean().rename("demand")
        joined = temp.set_index("date").join(daily_mean, how="inner")
        fig = go.Figure()
        for i, (year, part) in enumerate(joined.groupby(joined.index.year)):
            fig.add_scatter(x=part.temperature, y=part.demand, mode="markers", name=str(year),
                            marker=dict(size=4, opacity=0.6, color=COLORS[i % len(COLORS)]))
        for x in (b["base_heat"], b["base_cool"]):
            fig.add_vline(x=x, line_dash="dash", line_color=MUTED)
        fig.update_xaxes(title_text=T(ka, "დღიური საშუალო ტემპერატურა, °C (შეწონილი)", "Daily mean temperature, °C (weighted)"))
        fig.update_yaxes(title_text=T(ka, "დღიური საშუალო მოთხოვნა", "Daily mean demand"))
        chart(style(fig, T(ka, "მოთხოვნა და ტემპერატურა", "Demand vs temperature"), 440), "we_scatter")
    elif temp is None:
        empty(ka, "დღიური ტემპერატურის ცხრილი არ არის.", "The daily temperature table is not available.")
    st.markdown("##### " + T(ka, "რეგიონული შეწონვის ვარიანტები", "Regional weighting options"))
    st.dataframe(w[["base_heat", "base_cool", "train_r2", "heat_slope_per_degC", "cool_slope_per_degC", "holdout_mae", "holdout_bias"]]
                 .astype(float).style.format("{:,.2f}"))
    st.caption(T(ka, f"სასწავლო წლები {sens['train_years']}, შემოწმება {sens['holdout_year']}. NNLS წონები არასტაბილურია და მოსახლეობის წონები (Geostat) ჯერ არ არის გადამოწმებული.",
                 f"Training years {sens['train_years']}, holdout {sens['holdout_year']}. NNLS weights are unstable; population weights (Geostat) are not yet verified."))
    if "yearly_slopes" in sens:
        ys = pd.DataFrame(sens["yearly_slopes"]).T
        fig = go.Figure()
        fig.add_bar(x=ys.index.astype(str), y=ys.heat_slope, name=T(ka, "გათბობა", "Heating"), marker_color=AMBER)
        fig.add_bar(x=ys.index.astype(str), y=ys.cool_slope, name=T(ka, "გაგრილება", "Cooling"), marker_color=TEAL)
        chart(style(fig, T(ka, "მგრძნობელობა წლების მიხედვით (ერთეული/°C)", "Sensitivity by year (units/°C)")), "we_slopes")
    cov = sens.get("previous_day1_coverage_tbilisi")
    if cov:
        st.markdown("##### " + T(ka, "ისტორიული ამინდის პროგნოზის ხელმისაწვდომობა", "Availability of archived weather forecasts"))
        st.dataframe(pd.DataFrame(cov).T)
    st.caption(sens.get("status", ""))


# ---------------- 6. Load Profiles ----------------

def profiles(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "დატვირთვის პროფილები", "Load Profiles"))
    if ctx.frame is None:
        _no_archive(ctx)
        return
    use_holidays = _holiday_toggle(ctx, "pr_hol")
    t = derived.tables(ctx.archive.sha256, ctx.frame, use_holidays, origin=ctx.archive.origin)
    by = st.radio(T(ka, "დაჯგუფება", "Group by"), ["season", "month", "year"], horizontal=True, key="pr_by",
                  format_func=lambda v: {"season": T(ka, "სეზონი", "Season"), "month": T(ka, "თვე", "Month"),
                                         "year": T(ka, "წელი", "Year")}[v])
    table = t[f"profile_{by}"]
    fig = go.Figure()
    for i, column in enumerate(table.columns):
        name = months(ka)[column - 1] if by == "month" else str(column)
        fig.add_scatter(x=table.index, y=table[column], name=name, line=dict(color=COLORS[i % len(COLORS)]))
    fig.update_xaxes(title_text=T(ka, "საათის ნიშნული", "Hour label"), dtick=2)
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, "საშუალო დღიური პროფილი", "Average daily profile"), 420), "pr_hourly")
    left, right = st.columns(2)
    with left:
        wp = t["weekly_profile"]
        chart(heatmap(wp.values, list(wp.columns), weekdays(ka), T(ka, "კვირის დღე × საათი", "Weekday × hour label")), "pr_week")
    with right:
        dt = t["day_types"]
        fig = go.Figure()
        names = {"weekday": T(ka, "სამუშაო დღე", "Weekday"), "weekend": T(ka, "შაბათ-კვირა", "Weekend"),
                 "holiday": T(ka, "დღესასწაული", "Holiday")}
        for i, c in enumerate(c for c in ("weekday", "weekend", "holiday") if c in dt.columns):
            fig.add_scatter(x=dt.index, y=dt[c], name=names[c], line=dict(color=COLORS[i]))
        fig.update_xaxes(dtick=2)
        chart(style(fig, T(ka, "დღის ტიპები", "Day types")), "pr_daytypes")
    st.markdown("##### " + T(ka, "დატვირთვის ხანგრძლივობის მრუდი (LDC)", "Load Duration Curve"))
    fig = go.Figure()
    for i, (year, curve) in enumerate(t["curves"].items()):
        step = max(len(curve) // 600, 1)
        fig.add_scatter(x=curve.exceedance_pct.iloc[::step], y=curve.value.iloc[::step], name=str(year),
                        line=dict(color=COLORS[i % len(COLORS)]))
    fig.update_xaxes(title_text=T(ka, "საათების წილი, როცა მნიშვნელობა მიღწეულია ან გადაჭარბებულია, %", "Share of hours at or above the value, %"))
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, None, 420), "pr_ldc")
    st.dataframe(t["duration_summary"].style.format("{:,.1f}"))
    left, right = st.columns(2)
    with left:
        pt = t["peak_timing"]
        chart(heatmap(pt.values, list(pt.columns), months(ka), T(ka, "დღის მაქსიმუმის საათი (დღეების რაოდენობა)", "Hour label of daily peak (days)")), "pr_peak")
    with right:
        mt = t["min_timing"]
        chart(heatmap(mt.values, list(mt.columns), months(ka), T(ka, "დღის მინიმუმის საათი (დღეების რაოდენობა)", "Hour label of daily minimum (days)")), "pr_min")


# ---------------- 7. Models & Accuracy ----------------

METRIC_COLUMNS = ["mae", "rmse", "wape_pct", "bias", "peak_mae", "peak_bias", "peak_timing_mae_hours", "coverage", "cpu_seconds"]


def metrics_table(horizon, common=False):
    rows = {}
    for name, result in horizon["models"].items():
        if "mae" not in result:
            rows[name] = {"status": result.get("status", "not run")}
            continue
        source = result.get("common_pairs", result) if common else result
        rows[name] = {c: source.get(c, result.get(c)) for c in METRIC_COLUMNS}
    table = pd.DataFrame(rows).T
    if "mae" in table:
        table = table.sort_values("mae", na_position="last")
    return table


def models(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "მოდელები და სიზუსტე", "Models & Accuracy"))
    if not ctx.ops:
        st.markdown("##### " + T(ka, "პროსპექტული სიზუსტე (გაცემული პროგნოზები)", "Prospective accuracy (issued forecasts)"))
        empty(ka, "პროსპექტული შეფასება ჯერ არ არის: პროგნოზები ჯერ არ გაიცემა.", "No prospective evaluation yet: no forecasts have been issued.")
    if ctx.public and ctx.archive is not None and ctx.archive.origin == "published":
        from src.dashboard.compare import render
        render(ctx, "mo")
        return
    st.markdown("##### " + T(ka, "ისტორიული ტურნირი (backtest)", "Historical tournament (backtest)"))
    periods = [p for p in res.PERIODS if res.has(ctx.results, f"tournament_{p}")]
    if not periods:
        empty(ka, "ტურნირის შედეგები დაკავშირებული არ არის.", "Tournament results are not connected.")
        return
    period = st.radio(T(ka, "პერიოდი", "Period"), periods, horizontal=True, key="mo_period",
                      format_func=lambda p: PERIOD_NAMES[p][0 if ka else 1])
    report = ctx.results[f"tournament_{period}"]
    common = st.toggle(T(ka, "მხოლოდ საერთო წყვილები (სამართლიანი შედარება)", "Common pairs only (fair comparison)"), key="mo_common")
    names = [h for h in HORIZON_NAMES if h in report["horizons"]]
    for tab, h in zip(st.tabs([HORIZON_NAMES[h][0 if ka else 1] for h in names]), names):
        with tab:
            horizon = report["horizons"][h]
            table = metrics_table(horizon, common and h != "m12")
            if "mae" in table:
                ok = table.dropna(subset=["mae"])
                fig = go.Figure(go.Bar(x=ok.index, y=ok["mae"].astype(float),
                                       marker_color=[AMBER if "naive" in n else TEAL for n in ok.index]))
                fig.update_yaxes(title_text="MAE")
                chart(style(fig, None, 320, legend=False), f"mo_{period}_{h}")
            fmt_map = {c: "{:,.2f}" for c in METRIC_COLUMNS}
            st.dataframe(table.style.format(fmt_map, na_rep="-"))
            if h == "m12":
                lead = {n: r["by_lead_mae"] for n, r in horizon["models"].items() if "by_lead_mae" in r}
                if lead:
                    st.caption(T(ka, "MAE წინსწრების მიხედვით (თვეები):", "MAE by lead (months):"))
                    st.dataframe(pd.DataFrame(lead).T)
            else:
                st.caption(T(ka, f"წყვილები: {horizon.get('pairs', '-')}, გაცემის მომენტები: {horizon.get('origins', '-')}.",
                             f"Pairs: {horizon.get('pairs', '-')}, issue times: {horizon.get('origins', '-')}."))
    st.caption(report.get("status", "") + " · " + T(ka, "ამინდი: ", "Weather: ") + str(report.get("weather", "")))
    if period == "test2026" and res.has(ctx.results, "test2026_split"):
        test2026_split(ctx)
    st.info(T(ka, "საწარმოო მოდელი არ არის არჩეული. ტესტ-პერიოდი (2025) გაშვებულია ერთხელ, ვალიდაციაზე დაფიქსირებული კონფიგურაციით.",
              "No production model is selected. The test period (2025) is run once with the configuration frozen on validation."))


def test2026_split(ctx):
    """Historical evaluation by subperiod as defined by the approved results bundle."""
    ka = ctx.ka
    split = ctx.results["test2026_split"]
    st.markdown("##### " + T(ka, "ისტორიული ტესტის შედეგები პერიოდების მიხედვით",
                             "Historical backtest results by subperiod"))
    rows = []
    for h, parts in split.items():
        for part, values in parts.items():
            if part == "all":
                continue
            for model, m in values.items():
                if isinstance(m, dict):
                    rows.append({T(ka, "ჰორიზონტი", "Horizon"): HORIZON_NAMES.get(h, (h, h))[0 if ka else 1],
                                 T(ka, "ნაწილი", "Part"): part, T(ka, "მოდელი", "Model"): model,
                                 "MAE": m["MAE"], "RMSE": m["RMSE"], "WAPE %": m["WAPE_pct"], "Bias": m["bias"]})
    st.dataframe(pd.DataFrame(rows), hide_index=True)
    st.caption(T(ka, "იგივე ფიქსირებული მოდელები და პარამეტრები; ისტორიული backtest, არა პროსპექტული სიზუსტე.",
                 "Same frozen models and parameters; historical backtest, not prospective accuracy."))


# ---------------- 8. Downloads ----------------

def downloads(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "ჩამოტვირთვები", "Downloads"))
    if not ctx.public:
        st.warning(T(ka, "ფაილები კონფიდენციალურია: არ გაავრცელო და არ ატვირთო GitHub-ში.",
                 "Files are confidential: do not redistribute or commit them to GitHub."))
    if ctx.frame is None:
        _no_archive(ctx)
    else:
        st.markdown("##### " + T(ka, "საათური არქივი (ბაიტ-ბაიტ, დამრგვალების გარეშე)", "Hourly archive (byte for byte, no rounding)"))
        years = sorted(ctx.frame.source_date.dt.year.unique(), reverse=True)
        cols = st.columns(min(len(years), 5))
        for i, year in enumerate(years):
            with cols[i % len(cols)]:
                payload = year_text(ctx.archive.text, year)
                if ctx.archive.origin == "published":
                    payload = "\n".join(row.rsplit(",", 1)[0] for row in payload.splitlines()) + "\n"
                st.download_button(f"{year}.csv", payload, file_name=f"demand-{year}.csv",
                                   mime="text/csv", key=f"dl_{year}")
        st.markdown("##### " + T(ka, "ანალიტიკური ცხრილები", "Analytics tables"))
        t = derived.tables(ctx.archive.sha256, ctx.frame, origin=ctx.archive.origin)
        names = ["annual", "monthly", "seasonality", "weekly_profile", "day_types", "duration_summary", "monthly_yoy", "unusual_days"]
        cols = st.columns(4)
        for i, name in enumerate(names):
            with cols[i % 4]:
                st.download_button(f"{name}.csv", t[name].to_csv(), file_name=f"{name}.csv", mime="text/csv", key=f"dl_t_{name}")
    st.markdown("##### " + T(ka, "მოდელების შედეგები", "Model results"))
    available = [k for k in ("tournament_validation", "tournament_test", "weather_sensitivity") if res.has(ctx.results, k)]
    if not available:
        empty(ka, "შედეგები დაკავშირებული არ არის.", "Results are not connected.")
    for k in available:
        st.download_button(f"{k}.json", json.dumps(ctx.results[k], indent=2), file_name=f"{k}.json",
                           mime="application/json", key=f"dl_r_{k}")


# ---------------- 9. Data Quality ----------------

def quality(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "მონაცემთა ხარისხი", "Data Quality"))
    status_badges(ctx)
    if ctx.frame is None:
        _no_archive(ctx)
        return
    q = derived.quality(ctx.archive.sha256, ctx.frame, origin=ctx.archive.origin)
    completeness = (q["expected"] - q["missing"]) / q["expected"] * 100
    level = lambda bad: "ok" if bad == 0 else "bad"
    badges([
        (T(ka, f"სისრულე {completeness:.2f}%", f"Completeness {completeness:.2f}%"), "ok" if q["missing"] == 0 else "warn"),
        (T(ka, f"დუბლიკატები: {q['duplicates']}", f"Duplicates: {q['duplicates']}"), level(q["duplicates"])),
        (T(ka, f"არასწორი საათის ნიშნული: {q['bad_hour_labels']}", f"Invalid hour labels: {q['bad_hour_labels']}"), level(q["bad_hour_labels"])),
        (T(ka, f"არადადებითი მნიშვნელობები: {q['non_positive']}", f"Non-positive values: {q['non_positive']}"), level(q["non_positive"])),
        (T(ka, f"ერთნაირი მნიშვნელობის სერიები: {len(q['flat_runs'])}", f"Flat runs: {len(q['flat_runs'])}"), "warn" if len(q["flat_runs"]) else "ok"),
        (T(ka, f"იდენტური დღიური პროფილები: {len(q['identical_days'])}", f"Identical daily profiles: {len(q['identical_days'])}"),
         "warn" if len(q["identical_days"]) else "ok"),
        (T(ka, f"უჩვეულო საათები: {len(q['hourly_anomalies'])}", f"Unusual hours: {len(q['hourly_anomalies'])}"), "warn" if len(q["hourly_anomalies"]) else "ok"),
    ])
    cards([
        (T(ka, "ჩანაწერები", "Rows"), f"{q['rows']:,}", T(ka, f"მოსალოდნელი {q['expected']:,}", f"expected {q['expected']:,}")),
        (T(ka, "გამოტოვებული საათები", "Missing hours"), f"{q['missing']:,}", f"{q['first'].date()} - {q['last'].date()}"),
        (T(ka, "წყარო ფაილები", "Source workbooks"), str(q["workbooks"]) if ctx.archive.origin != "published" else "-", "SHA-256"),
        (T(ka, "წილადი მნიშვნელობები", "Fractional values"), f"{q['fractional_share']:.1f}%",
         T(ka, "სიზუსტე იცვლება დროში", "precision changes over time")),
    ])
    cm = q["completeness_month"]
    chart(heatmap(cm.values, months(ka), [str(y) for y in cm.index], T(ka, "სისრულე თვეების მიხედვით, %", "Completeness by month, %"),
                  colorscale=[[0, RED], [0.5, AMBER], [1, GREEN]], height=300, zmin=90, zmax=100), "dq_month")
    st.dataframe(q["by_year"].style.format({"completeness_pct": "{:.2f}"}))
    if q["missing"]:
        st.markdown("##### " + T(ka, "გამოტოვებული საათები (პირველი 500)", "Missing hours (first 500)"))
        st.dataframe(q["missing_list"], hide_index=True)
    st.markdown("##### " + T(ka, "ერთნაირი მნიშვნელობის სერიები (≥3 საათი)", "Flat runs (≥3 identical hours)"))
    st.caption(T(ka, "შესაძლო ჩანაცვლება ან გაყინული ტელემეტრია; განსახილველად. არაფერი შეცვლილა.",
                 "Possible substitution or frozen telemetry; for review. Nothing was changed."))
    if len(q["flat_runs"]):
        st.dataframe(q["flat_runs"], hide_index=True)
    else:
        empty(ka, "არ მოიძებნა.", "None found.")
    st.markdown("##### " + T(ka, "იდენტური დღიური პროფილები", "Identical daily profiles"))
    st.caption(T(ka, "დღეები, რომელთა 24-ვე საათობრივი მნიშვნელობა ზუსტად ემთხვევა: შესაძლო კოპირებული პროფილი, წყაროსთან გადასამოწმებელი. მნიშვნელობები არ შეცვლილა.",
                 "Days whose 24 hourly values match exactly: a possible copied profile, to be checked with the source. Values were not changed."))
    if len(q["identical_days"]):
        st.dataframe(q["identical_days"], hide_index=True)
    else:
        empty(ka, "არ მოიძებნა.", "None found.")
    quality_notes(ctx)
    st.markdown("##### " + T(ka, "უჩვეულო საათები", "Unusual hours"))
    st.caption(T(ka, "იმავე საათის ნიშნულთან შედარებით ±7 დღეში (რობასტული ქულა ≥ 6). მიზეზი დაუდგენელია.",
                 "Against the same hour label ±7 days (robust score ≥ 6). No cause is assumed."))
    st.dataframe(q["hourly_anomalies"].style.format({"value": "{:,.2f}", "neighbour_median": "{:,.2f}", "robust_score": "{:+.1f}"}),
                 hide_index=True)
    system_events(ctx)
    st.markdown("##### " + T(ka, "წყარო და განახლება", "Source and freshness"))
    a = ctx.archive
    st.markdown(f"- {T(ka, 'წყარო', 'Source')}: `{a.label}`\n- SHA-256: `{a.sha256}`\n"
                f"- {T(ka, 'წყაროს დრო', 'Source time')}: {a.source_time or '-'}\n- {T(ka, 'ჩატვირთვა (UTC)', 'Loaded (UTC)')}: {a.loaded_utc}")


def quality_notes(ctx):
    """Recorded data-quality notes: findings for the record, never corrections. Owner-derived, so
    private (DEMANDCAST_QUALITY_NOTES, else data/private/data_quality_notes.json, ignored by Git);
    shown only next to a real archive, never with the synthetic demo."""
    import json
    import os
    from pathlib import Path
    ka = ctx.ka
    st.markdown("##### " + T(ka, "აღრიცხული ხარისხის შენიშვნები", "Recorded quality notes"))
    if not derived_visible(ctx, "quality_notes"):
        empty(ka, "აღრიცხული შენიშვნები საჯაროდ არ ქვეყნდება მფლობელის თანხმობამდე.",
              "Recorded notes are not published until the owner approves them.")
        return
    path = Path(os.environ.get("DEMANDCAST_QUALITY_NOTES") or Path(__file__).resolve().parents[2] / "data/private/data_quality_notes.json")
    try:
        notes = json.loads(path.read_text(encoding="utf-8"))["notes"]
    except (OSError, ValueError, KeyError):
        empty(ka, "აღრიცხული შენიშვნები ამ გარემოში არ არის.", "No recorded notes in this environment.")
        return
    last = ctx.frame.source_date.max().date().isoformat() if ctx.frame is not None else ""
    rows = [n for n in notes if n["date"] <= last]
    if not rows:
        empty(ka, "ამ არქივზე შენიშვნა არ არის.", "No notes for this archive.")
        return
    st.dataframe([{T(ka, "თარიღი", "Date"): n["date"], T(ka, "ტიპი", "Type"): n["type"],
                   T(ka, "აღწერა", "Description"): n["ka" if ka else "en"], T(ka, "სტატუსი", "Status"): n["status"]}
                  for n in rows], hide_index=True)


def system_events(ctx):
    """System Events registry: confirmed dates, CANDIDATE hour regimes (ratio rule), estimates
    labelled as estimates. Actual values are shown unchanged."""
    from src import events
    ka = ctx.ka
    st.markdown("##### " + T(ka, "სისტემური მოვლენები", "System events"))
    if not derived_visible(ctx, "event_registry"):
        empty(ka, "მოვლენების რეესტრი საჯაროდ არ ქვეყნდება მფლობელის თანხმობამდე.",
              "The events registry is not published until the owner approves it.")
        return
    try:
        registry = events.load_registry()
    except (OSError, ValueError, KeyError):
        empty(ka, "მოვლენების რეესტრი მიუწვდომელია.", "The events registry is unavailable.")
        return
    reg = pd.DataFrame(registry["events"])
    st.dataframe(reg, hide_index=True)
    st.caption(T(ka, "თარიღები დადასტურებულია მფლობელის მიერ; დაწყების, დასრულებისა და აღდგენის საათები დადასტურებული არ არის. "
                     "საათის ნიშნული არ არის მოვლენის დაწყების დრო.",
                 "Dates are confirmed by the owner; start, end and recovery hours are UNCONFIRMED. An hour label is not the event start time."))
    frame = ctx.frame[["source_date", "source_hour", "source_value"]]
    days = set(reg.date) if "date" in reg else set()
    if not any(str(d.date()) in days for d in frame.source_date.drop_duplicates()):
        empty(ka, "ჩატვირთულ არქივში რეესტრის მოვლენების დღეები არ არის.", "The loaded archive holds none of the registry's event days.")
        return
    try:
        table = events.regimes(frame, registry)
        est = events.expected_normal(frame, table)
    except ValueError:
        empty(ka, "რეჟიმების გამოთვლა შეუძლებელია (არქივი არ არის უწყვეტი).", "Regimes cannot be computed (the archive is not continuous).")
        return
    counts = table.regime.value_counts()
    badges([(f"{k}: {int(counts.get(k, 0))}", "warn" if k != "NORMAL" and counts.get(k, 0) else "ok") for k in events.CATEGORIES
            if k != "MISSING_DATA"])
    flagged = est[est.expected.notna()].copy()
    flagged["source_date"] = flagged.source_date.dt.date
    st.markdown(T(ka, "**მონიშნული საათები (კანდიდატი, თანაფარდობის წესი)**", "**Flagged hours (candidates, ratio rule)**"))
    st.dataframe(flagged[["source_date", "source_hour", "regime", "actual", "reference", "ratio", "expected", "curtailed_estimate", "series_note"]]
                 .style.format({"actual": "{:,.2f}", "reference": "{:,.2f}", "ratio": "{:.2f}", "expected": "{:,.2f}",
                                "curtailed_estimate": "{:+,.2f}"}), hide_index=True)
    st.caption(T(ka, "„expected“ და „curtailed_estimate“ შეფასებებია (წინა 4 იმავე ტიპის დღის მედიანა × მოვლენამდე 24 საათის დონე) და არა ფაქტობრივი მნიშვნელობები; ფაქტობრივი სერია უცვლელია.",
                 "'expected' and 'curtailed_estimate' are ESTIMATES (median of the previous 4 same-type days × level of the 24 hours before the event), not actual values; the actual series is unchanged."))
    for day in sorted(flagged.source_date.unique()):
        part = est[est.source_date.dt.date == day]
        fig = go.Figure()
        fig.add_scatter(x=part.source_hour, y=part.actual, name=T(ka, "ფაქტობრივი", "Actual"), line=dict(color=TEAL, width=2.5))
        fig.add_scatter(x=part.source_hour, y=part.reference, name=T(ka, "ნორმალური დღეების მედიანა", "Normal-day median"),
                        line=dict(color=MUTED, dash="dash"))
        fig.update_xaxes(title_text=T(ka, "საათის ნიშნული", "Hour label"), dtick=2)
        chart(style(fig, T(ka, f"{day}: ავარიის დღე და ნორმალური რეჟიმი", f"{day}: blackout day vs normal regime")), f"dq_ev_{day}")


# ---------------- 10. Methodology ----------------

METHODOLOGY_KA = """
**მონაცემები.** საათობრივი არქივი მოიცავს 2021-2025 წლებს სრულად და 2026 წლის ხელმისაწვდომ ნაწილს. ის აგებულია მფლობელის Excel ფაილებიდან. მნიშვნელობები ინახება ზუსტად, დამრგვალების გარეშე, ხოლო თითოეული ფაილის მთლიანობა დაცულია საკონტროლო ჯამით (SHA-256). 2026 წლის ფაილის დღიური ჯამები მხოლოდ შესამოწმებლად გამოიყენება.

**არასრული წელი.** 2026 წელი 2025 წელს მთლიანად არ ედარება. წლიური ზრდა და საშუალო წლიური ზრდის ტემპი (CAGR) მხოლოდ სრული წლებით ითვლება, ხოლო არასრული წელი წინა წლების იმავე კალენდარულ პერიოდს ედარება.

**ავარიული მოვლენები.** ავარიების თარიღები დადასტურებულია მფლობელის მიერ და ინახება დახურულ რეესტრში. მოვლენის დაწყებისა და დასრულების საათები მხოლოდ სავარაუდოა: ისინი განისაზღვრება ჩვეულებრივ დღეებთან შედარებით. საათის ნომერი მოვლენის ზუსტ დაწყების დროს არ ნიშნავს. ფაქტობრივი მონაცემები არასოდეს იშლება და არ იცვლება, ხოლო „მოსალოდნელი ნორმალური“ მრუდი მხოლოდ შეფასებაა.

**ერთეულები და საათები.** სიმძლავრე - მგვტ, სრული საათების ენერგია - მგვტსთ. საათის ნიშნული h ნიშნავს სსე-ის ინდექსს h-1, ანუ ერთსაათიან ინტერვალს, რომელიც (h-1):00-ზე იწყება თბილისის დროით (1 = 00:00-01:00). ორივე მფლობელის გადაწყვეტილებაა; მომწოდებლის დოკუმენტი ჯერ არ გვაქვს. სამიზნეა სსე-ის მიერ გამოქვეყნებული მოხმარება ზუსტად ისე, როგორც გამოქვეყნდა; რა კომპონენტებს მოიცავს და რას ნიშნავს სსე-ის ხარისხის კოდები, ჯერ დაუდასტურებელია.

**ანალიტიკა.** ზრდის ტემპი ითვლება საათობრივი საშუალოთი, რომ ნაკიანმა წელმა შედეგი არ შეცვალოს. უქმე დღეების სია ეფუძნება შრომის კოდექსის მე-20 მუხლს და მთავრობის ერთჯერად გადაწყვეტილებებს და დადასტურებულია მფლობელის მიერ. უჩვეულო დღეები და საათები მხოლოდ ყურადღების მისაქცევად არის მონიშნული და ავტომატურად არ ითვლება შეცდომად.

**მოდელების ისტორიული შედარება.** თითოეული დღისთვის მოდელის 24 საათობრივ პროგნოზს ფაქტს ვადარებთ. მოდელი იყენებს მხოლოდ იმ მონაცემებს, რომლებიც პროგნოზის დღემდე ორი დღით ადრე (D-2) იქნებოდა ხელმისაწვდომი. მოდელები ლაგდება არჩეულ პერიოდში საშუალო აბსოლუტური ცდომილების მიხედვით. ამ შედარებაში არც ამინდი გამოიყენება და არც სსე-ის პროგნოზი.

**ამინდი.** ამინდის გავლენა ცალკე კვლევის საგანია. ექვსი მოდელის შედარებაში მეტეოროლოგიური მონაცემები არ მონაწილეობს.

**შეზღუდვები.** ისტორიული შედარება ოპერატიული პროგნოზი არ არის. მოდელის რეალური სიზუსტე შეფასდება მხოლოდ წინასწარ გაცემული და რეესტრში დაფიქსირებული პროგნოზებით. საწარმოო მოდელის არჩევისა და მონაცემების მუდმივი შენახვისთვის საჭიროა CENTRAL-ის თანხმობა.
"""

METHODOLOGY_EN = """
**Data.** The historical hourly archive (complete years 2021-2025 and the partial year 2026, as the workbooks provide) is built from the owner's Excel workbooks with the rules in `src/ingest.py`; values are kept exactly, without rounding. Every workbook has a SHA-256. The 2026 workbook's daily column is used as a control only.

**Partial year.** A partial year is never compared with a full year: annual growth and CAGR use complete years only; comparisons use the same calendar period.

**System events.** Blackout dates are confirmed by the owner and kept in a private registry; hour bounds are CANDIDATES only (ratio to normal days). An hour label is not the event start time. Actual values are never removed or changed; the 'expected normal' series is an ESTIMATE.

**Units and hours.** Power in MW, energy over complete hours in MWh. Hour label h means GSE index h-1: the one-hour interval starting at (h-1):00 Tbilisi time (1 = 00:00-01:00). Both are owner decisions (`docs/Source-Discovery.md`, section 4b); no provider document is stored. The target is GSE's published consumption exactly as published; its composition and the meaning of GSE quality codes are UNCONFIRMED.

**Analytics.** Growth rates use the mean per hour (leap-year neutral). The holiday list follows the Labour Code, Art. 20, and is confirmed by the owner (2026-12-19). Unusual days and hours are flagged for review only.

**Historical ranking.** The backtest compares 24 hourly estimates per day using observations through D−2. Ranking uses mean absolute error over the selected window. No weather or GSE forecasts enter this comparison.

**Weather.** Weather sensitivity is a separate study. The six-model ranking uses no meteorological data.

**Limitations.** A backtest is not an operational forecast. Prospective accuracy will be measured only on forecasts issued into the registry. Selecting a production model and persistent storage need CENTRAL approval.
"""


def methodology(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "მეთოდოლოგია", "Methodology"))
    st.markdown(METHODOLOGY_KA if ka else METHODOLOGY_EN)
    st.caption(T(ka, "ამინდის მონაცემები: Open-Meteo.com (CC BY 4.0).", "Weather data by Open-Meteo.com (CC BY 4.0)."))


from src.dashboard import simple  # noqa: E402

RENDER = {"overview": simple.overview, "consumption": simple.consumption, "plan_fact": simple.plan_fact,
          "forecast_fact": simple.forecast_fact, "actual": actual, "forecasts": forecasts, "history": history, "weather": weather,
          "profiles": profiles, "models": models, "downloads": downloads, "quality": quality, "methodology": methodology}
