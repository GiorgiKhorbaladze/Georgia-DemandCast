"""The four main pages: overview, consumption history, plan vs actual and forecast vs actual.
Every chart is full width; numbers are shown as 2 390.1 (display only, sources unchanged)."""
from datetime import date, datetime, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src import calendar_ge
from src.dashboard import derived
from src.dashboard.theme import COLORS, MUTED, TEAL, VIOLET, T, cards, chart, empty, fmt, style, unit_label

WHITE = "#FFFFFF"


def _today():
    from src.live import TBILISI
    return datetime.now(TBILISI).date()


def _holidays(start, end):
    return [(pd.Timestamp(d), name) for d, name in sorted(calendar_ge.HOLIDAYS.items())
            if start <= pd.Timestamp(d) <= end]


def mark_holidays(fig, start, end, ka=True):
    """Shade public holidays; hovering the shaded day names it."""
    days = _holidays(pd.Timestamp(start).normalize(), pd.Timestamp(end))
    for day, _ in days:
        fig.add_vrect(x0=day, x1=day + pd.Timedelta(days=1), fillcolor=VIOLET, opacity=0.14, line_width=0, layer="below")
    if days:
        fig.add_scatter(x=[d + pd.Timedelta(hours=12) for d, _ in days], y=[None] * len(days), mode="markers",
                        marker=dict(color=VIOLET, symbol="square", size=10), name=T(ka, "დღესასწაული", "Holiday"),
                        text=[n for _, n in days], hoverinfo="text", showlegend=True, visible="legendonly")
    return len(days)


def holiday_note(ka):
    st.caption(T(ka, "ფერადი ზოლი - უქმე დღე (შრომის კოდექსი, მ. 20, და მთავრობის ერთჯერადი გადაწყვეტილებები).",
                 "Shaded band - public holiday (Labour Code, Art. 20, and one-off government days off)."))


def _no_store(ka):
    empty(ka, "ოპერატიული მონაცემთა ბაზა დაკავშირებული არ არის: შედარება ამ დროისთვის არ ჩანს.",
          "The live database is not connected: no comparison is shown yet.")


def _range(ka, key, last, default_days, max_days=None, first=None):
    start_default = last - timedelta(days=default_days - 1)
    picked = st.date_input(T(ka, "პერიოდი", "Period"), value=(start_default, last), min_value=first, max_value=last, key=key)
    start, end = picked if isinstance(picked, (tuple, list)) and len(picked) == 2 else (start_default, last)
    if max_days and (end - start).days + 1 > max_days:
        start = end - timedelta(days=max_days - 1)
        st.caption(T(ka, f"ნაჩვენებია ბოლო {max_days} დღე.", f"Showing the last {max_days} days."))
    return start, end


# ---------------- Overview ----------------

def overview(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "მიმოხილვა", "Overview"))
    live, da = ctx.live or {}, ctx.day_ahead or {}
    items = []
    if live.get("latest_value") is not None:
        slot = str(live.get("latest_slot", "")).replace("T", " ")
        items.append((T(ka, "ახლა · სსე", "Now · GSE"), fmt(live["latest_value"]),
                      T(ka, "მგვტ", "MW") + (" · " + slot[-5:] if slot else "")))
    today = [d for d in da.get("days", []) if d["date"] == str(_today())]
    if today:
        values = today[0]["values"]
        peak = max(range(24), key=lambda i: values[i])
        items.append((T(ka, "დღევანდელი გეგმა · პიკი", "Today's plan · peak"), fmt(values[peak]),
                      T(ka, f"საათი {peak + 1}", f"hour {peak + 1}")))
    if ctx.frame is not None:
        t = derived.tables(ctx.archive.sha256, ctx.frame, origin=ctx.archive.origin)
        year = int(t["annual"].index.max())
        row = t["annual"].loc[year]
        items += [(T(ka, f"{year}: საშუალო", f"{year}: mean"), fmt(row["mean"]), unit_label(ka)),
                  (T(ka, f"{year}: პიკი", f"{year}: peak"), fmt(row.peak), str(row.peak_date))]
    if items:
        cards(items)
    if ctx.dsn:
        store_freshness(ctx)
    today_chart(ctx)
    if ctx.frame is None:
        if not items:
            empty(ka, "მონაცემები დაკავშირებული არ არის: ციფრები არ ჩანს.", "Data is not connected: no figures are shown.")
        return
    days = t["days"]["mean"].iloc[-365:]
    fig = go.Figure()
    fig.add_scatter(x=days.index, y=days, name=T(ka, "დღიური საშუალო", "Daily mean"), line=dict(color=COLORS[2], width=1))
    fig.add_scatter(x=days.index, y=days.rolling(7).mean(), name=T(ka, "7-დღიანი საშუალო", "7-day mean"), line=dict(color=TEAL, width=2.5))
    mark_holidays(fig, days.index.min(), days.index.max(), ka)
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, "ბოლო 365 დღე", "Last 365 days"), 380), "sv_year")
    holiday_note(ka)


def today_traces(frame, da_days, today, ka=True):
    """[(name, x, y, colour, dash)] for today and tomorrow: today's actual (store), today's plan
    (store, else the GSE feed) and tomorrow's plan (GSE feed)."""
    traces, tomorrow = [], str(today + timedelta(days=1))
    feed = {d["date"]: d["values"] for d in da_days or []}
    hours = [pd.Timestamp(str(today)) + pd.Timedelta(hours=h) for h in range(24)]
    if frame is not None and not frame.empty:
        part = frame[frame.date == str(today)]
        if part.actual.notna().any():
            traces.append((T(ka, "ფაქტი", "Actual"), part.time, part.actual, WHITE, None))
        if part.plan.notna().any():
            traces.append((T(ka, "გეგმა, დღეს", "Plan, today"), part.time, part.plan, TEAL, "dot"))
    if str(today) in feed and not any(t[0] == T(ka, "გეგმა, დღეს", "Plan, today") for t in traces):
        traces.append((T(ka, "გეგმა, დღეს", "Plan, today"), hours, feed[str(today)], TEAL, "dot"))
    if tomorrow in feed:
        traces.append((T(ka, "გეგმა, ხვალ", "Plan, tomorrow"), [h + pd.Timedelta(days=1) for h in hours], feed[tomorrow], MUTED, "dot"))
    return traces


CURRENT_HOUR_FRESH_MINUTES = 15   # newest live slot must be at most this old for a current-hour marker


def current_hour(live_hours, frame, now, latest_slot):
    """The live bucket of the hour in progress now (Asia/Tbilisi) when it is still INCOMPLETE and
    the feed is fresh: (hour start, mean of the slots present, slots present). Display only; never
    stored, scored or treated as an hourly fact (ported from #58).
    `now` must be timezone-aware. Suppressed (None) when the feed's newest slot is absent or older
    than CURRENT_HOUR_FRESH_MINUTES, when the bucket is not the current hour, when it is complete,
    or when that hour is already stored as complete."""
    from src.live import TBILISI
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    local = now.astimezone(TBILISI).replace(tzinfo=None)
    if not latest_slot:
        return None
    # latest_slot: a naive Asia/Tbilisi slot key "YYYY-MM-DDTHH:MM" (src.live.slot_key), as in hourly
    latest = datetime.fromisoformat(str(latest_slot)[:16])
    if latest.tzinfo is not None:
        latest = latest.astimezone(TBILISI).replace(tzinfo=None)
    age = (local - latest).total_seconds() / 60
    if not 0 <= age <= CURRENT_HOUR_FRESH_MINUTES:
        return None
    # The current hour is the clock hour containing `now`: [start, start + 1 h), label start.hour + 1.
    # Live buckets use the experimental "end" slot grouping (src/live/hourly.expected_slots):
    # label h holds the naive Tbilisi slot keys (h-1):03 .. h:00, so the :00 slot closes the
    # PREVIOUS label. The marker therefore needs the newest slot to fall inside the current
    # bucket (start < latest_slot <= now); at exactly :00 no such slot exists yet and the marker
    # is suppressed rather than relabelling the previous, possibly incomplete, bucket.
    start = local.replace(minute=0, second=0, microsecond=0)
    if not start < latest <= local:
        return None
    day, label = start.date().isoformat(), start.hour + 1
    for h in live_hours or []:
        if h.get("date") != day or h.get("hour_label") != label:
            continue
        if h.get("complete"):
            return None
        if frame is not None and not frame.empty and \
                frame[(frame.date == day) & (frame.hour == label)].actual.notna().any():
            return None
        return pd.Timestamp(start), h["mean"], h["slots"]
    return None


def today_chart(ctx):
    """Today's actual and today's and tomorrow's GSE plan, full width."""
    ka, today = ctx.ka, _today()
    frame = cached_plan(ctx.dsn, str(today), str(today)) if ctx.dsn else None
    traces = today_traces(frame, (ctx.day_ahead or {}).get("days"), today, ka)
    if not traces:
        return
    fig = go.Figure()
    for name, x, y, colour, dash in traces:
        fig.add_scatter(x=x, y=y, name=name, line=dict(color=colour, width=2.5 if dash is None else 2, dash=dash))
    direct = direct_hours(ctx, frame, today)
    if direct:
        x = [pd.Timestamp(str(today)) + pd.Timedelta(hours=h - 1) for h in sorted(direct)]
        fig.add_scatter(x=x, y=[direct[h] for h in sorted(direct)], mode="lines+markers",
                        name=T(ka, "ფაქტი, პირდაპირ სსე-დან (არქივში ჯერ არ არის)", "Actual, direct from GSE (not yet archived)"),
                        line=dict(color=WHITE, width=2, dash="dash"), marker=dict(size=6))
    from src.live import TBILISI
    live = ctx.live or {}
    cur = current_hour(live.get("hours"), frame, datetime.now(TBILISI), live.get("latest_slot"))
    if cur:
        x, y, n = cur
        fig.add_scatter(x=[x], y=[y], mode="markers", marker=dict(color=WHITE, size=10, symbol="circle-open"),
                        name=T(ka, f"მიმდინარე საათი, არასრული ({n}/20, შუალედური საშუალო)",
                               f"Current hour, incomplete ({n}/20, interim mean)"))
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, "დღეს და ხვალ", "Today and tomorrow"), 340), "sv_today")


def direct_hours(ctx, frame, today):
    """Recent complete hours missing from the store, read straight from GSE (display only).
    Only where the app already reads GSE directly (public view with the approved direct feed)."""
    if not (ctx.live or {}).get("direct"):
        return {}
    from src.live import TBILISI
    stored = set()
    if frame is not None and not frame.empty:
        part = frame[(frame.date == str(today)) & frame.actual.notna()]
        stored = set(int(h) for h in part.hour)
    now = datetime.now(TBILISI).replace(tzinfo=None)
    from src.live.direct_fill import missing_hours
    hours = tuple(missing_hours(str(today), stored, now))
    return cached_direct(str(today), hours) if hours else {}


@st.cache_data(ttl=180, max_entries=8, show_spinner=False)
def cached_direct(day, hours):
    from src.live.direct_fill import fill
    try:
        return fill(day, list(hours))
    except Exception:
        return {}


# ---------------- Consumption history ----------------

def consumption(ctx):
    ka = ctx.ka
    st.subheader(T(ka, "ისტორიული მოხმარება", "Historical consumption"))
    if ctx.frame is None:
        empty(ka, "ისტორიული მონაცემები დაკავშირებული არ არის: ციფრები არ ჩანს.", "Historical data is not connected: no figures are shown.")
        return
    frame = ctx.frame
    first, last = frame.source_date.min().date(), frame.source_date.max().date()
    left, right = st.columns([2, 1])
    with left:
        start, end = _range(ka, "cs_range", last, 30, first=first)
    with right:
        span = (end - start).days + 1
        options = ["hour", "day", "month"]
        level = st.radio(T(ka, "დეტალიზაცია", "Resolution"), options, horizontal=True, key="cs_level",
                         index=0 if span <= 31 else (1 if span <= 730 else 2),
                         format_func=lambda v: {"hour": T(ka, "საათი", "Hour"), "day": T(ka, "დღე", "Day"),
                                                "month": T(ka, "თვე", "Month")}[v])
    part = frame[(frame.source_date.dt.date >= start) & (frame.source_date.dt.date <= end)]
    if part.empty:
        empty(ka, "ამ პერიოდში მონაცემები არ არის.", "No data in this period.")
        return
    x = part.source_date + pd.to_timedelta(part.source_hour - 1, unit="h")
    series = pd.Series(part.source_value.to_numpy(), index=x)
    fig = go.Figure()
    if level == "hour":
        fig.add_scatter(x=series.index, y=series, name=T(ka, "საათობრივი", "Hourly"), line=dict(color=TEAL, width=1.6))
    else:
        rule = "D" if level == "day" else "MS"
        g = series.resample(rule)
        fig.add_scatter(x=g.max().index, y=g.max(), name=T(ka, "მაქსიმუმი", "Max"), line=dict(color=VIOLET, width=1))
        fig.add_scatter(x=g.min().index, y=g.min(), name=T(ka, "მინიმუმი", "Min"), line=dict(color=COLORS[2], width=1),
                        fill="tonexty", fillcolor="rgba(155,107,255,0.10)")
        fig.add_scatter(x=g.mean().index, y=g.mean(), name=T(ka, "საშუალო", "Mean"), line=dict(color=TEAL, width=2.5))
    if level != "month":
        mark_holidays(fig, pd.Timestamp(start), pd.Timestamp(end), ka)
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, f"{start} - {end}", 440), "cs_main")
    def when(row):
        return T(ka, f"{row.source_date.date()} · საათი {row.source_hour}", f"{row.source_date.date()} · hour {row.source_hour}")
    cards([(T(ka, "საშუალო", "Mean"), fmt(series.mean()), unit_label(ka)),
           (T(ka, "პიკი", "Peak"), fmt(series.max()), when(part.loc[part.source_value.idxmax()])),
           (T(ka, "მინიმუმი", "Minimum"), fmt(series.min()), when(part.loc[part.source_value.idxmin()])),
           (T(ka, "საათები", "Hours"), fmt(len(series), 0), "")])
    if level != "month":
        holiday_note(ka)
    t = derived.tables(ctx.archive.sha256, frame, origin=ctx.archive.origin)
    a = t["annual"]
    fig = go.Figure()
    fig.add_bar(x=[str(y) for y in a.index], y=a["mean"], name=T(ka, "საშუალო", "Mean"), marker_color=TEAL)
    fig.add_bar(x=[str(y) for y in a.index], y=a["peak"], name=T(ka, "პიკი", "Peak"), marker_color=VIOLET)
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, "წლების მიხედვით", "By year"), 320), "cs_years")
    if not bool(a["complete"].iloc[-1]):
        st.caption(T(ka, f"{a.index.max()} ნაწილობრივი წელია.", f"{a.index.max()} is a partial year."))


# ---------------- Plan vs actual ----------------

GAP_HOURS_LABEL = 24


def collector_text(ka, beat):
    """Collector heartbeat line, kept apart from the stored-slot receipt time."""
    from src.live import TBILISI
    if beat is None:
        return T(ka, "კოლექტორის ბოლო წარმატებული ციკლი: არ იწერება (db/005 არ არის გამოყენებული)",
                 "Collector last successful cycle: not recorded (db/005 not applied)")
    if beat[0] == "error":
        return T(ka, f"კოლექტორის სტატუსი ვერ წავიკითხე ({beat[1]})",
                 f"Collector status could not be read ({beat[1]})")
    ok, last = beat
    fmt = lambda t: t.astimezone(TBILISI).strftime("%H:%M") if t else "-"
    # "recorded": a cycle that cannot reach the database cannot record itself
    return T(ka, f"კოლექტორის ბოლო წარმატებული ციკლი {fmt(ok)} · ბოლო ჩაწერილი ციკლი {fmt(last)}",
             f"Collector last successful cycle {fmt(ok)} · last recorded cycle {fmt(last)}")


@st.cache_data(ttl=120, max_entries=4, show_spinner=False)
def cached_checkpoint(dsn):
    from src.dashboard.operations import connection
    from src.live.fastsync import checkpoint, heartbeat, holes
    try:
        with connection(dsn) as conn:
            key, received = checkpoint(conn)
            return key, received, len(holes(conn, key)), heartbeat(conn)
    except Exception:
        return None


def store_freshness(ctx):
    """Stored actual series vs the 15-minute acceptance limit (Issue #54). Separates a collection
    delay (missed or late scheduled runs) from the normal completed-hour delay."""
    from src.live import TBILISI
    from src.live.fastsync import freshness
    ka, cp = ctx.ka, cached_checkpoint(ctx.dsn)
    if not cp:
        return
    beat = collector_text(ka, cp[3] if len(cp) > 3 else None)
    f = freshness(cp[0], cp[1])
    if f["state"] == "empty":
        st.caption(beat)               # an active collector is visible even before the first slot
        return
    received = cp[1].astimezone(TBILISI).strftime("%H:%M") if cp[1] else "-"
    text = (T(ka, "ბაზაში ბოლო 3-წუთიანი ჩანაწერი ", "Latest stored 3-minute slot ") + cp[0][-5:]
            + T(ka, " · მიღებულია ", " · received ") + received
            + T(ka, f" · ჩამორჩენა {f['source_lag_minutes']:.0f} წთ (ზღვარი {f['limit_minutes']})",
                f" · lag {f['source_lag_minutes']:.0f} min (limit {f['limit_minutes']})"))
    if f["state"] == "ok":
        st.caption(text)
    elif f["state"] == "stale":
        st.warning(T(ka, "შეგროვება დაგვიანებულია: ", "Collection delayed: ") + text)
    else:
        st.error(T(ka, "არქივში ახალი ჩანაწერი 35 წუთზე მეტია არ შესულა; ფაქტის ხაზი მოძველებულია: ",
                     "No new record reached the archive for over 35 minutes; the Actual line is out of date: ") + text)
    st.caption(beat)
    gap = cp[2] if len(cp) > 2 else 0
    if gap:
        st.warning(T(ka, f"არქივში ბოლო {GAP_HOURS_LABEL} საათში აკლია {gap} 3-წუთიანი ჩანაწერი (აღდგენა მიმდინარეობს ავტომატურად, ციკლში მაქს. 40)",
                     f"Archive is missing {gap} 3-minute records in the last {GAP_HOURS_LABEL} h (recovered automatically, up to 40 per cycle)"))


@st.cache_data(ttl=300, max_entries=16, show_spinner=False)
def cached_plan(dsn, start, end):
    from src.compare_live import plan_vs_actual
    from src.dashboard.operations import connection
    try:
        with connection(dsn) as conn:
            return plan_vs_actual(conn, start, end)
    except Exception:
        return None


@st.cache_data(ttl=300, max_entries=16, show_spinner=False)
def cached_forecast(dsn, lead, start, end):
    from src.compare_live import forecast_vs_actual
    from src.dashboard.operations import connection
    try:
        with connection(dsn) as conn:
            return forecast_vs_actual(conn, lead, start, end)
    except Exception:
        return None


def _metric_cards(ka, m):
    cards([(T(ka, "საშუალო აბსოლუტური ცდომილება (MAE)", "Mean absolute error (MAE)"), fmt(m["MAE"]), unit_label(ka)),
           ("WAPE", "-" if m["WAPE %"] is None else fmt(m["WAPE %"], 2) + "%", T(ka, "ცდომილების ჯამი / ფაქტის ჯამი", "error sum / actual sum")),
           (T(ka, "საშუალო გადახრა", "Bias"), fmt(m["bias"]), T(ka, "დადებითი - გეგმა/პროგნოზი მეტია", "positive - plan/forecast above actual")),
           (T(ka, "შედარებული საათები", "Hours compared"), fmt(m["hours"], 0), "")])


def plan_fact(ctx):
    from src.compare_live import MAX_DAYS, metrics
    ka = ctx.ka
    st.subheader(T(ka, "გეგმა და ფაქტი", "Plan vs actual"))
    st.caption(T(ka, "სსე-ის დღით ადრე გეგმა (სამიზნე დღის დაწყებამდე მიღებული ვერსია) და ფაქტობრივი საათობრივი მოხმარება.",
                 "GSE's day-ahead plan (the version received before the target day began) against actual hourly consumption."))
    if not ctx.dsn:
        _no_store(ka)
        today_chart(ctx)
        return
    start, end = _range(ka, "pf_range", _today(), 7, MAX_DAYS)
    frame = cached_plan(ctx.dsn, str(start), str(end))
    if frame is None or frame.empty:
        empty(ka, "ამ პერიოდისთვის მონაცემები ჯერ არ დაგროვილა.", "No records have accumulated for this period yet.")
        return
    _metric_cards(ka, metrics(frame.plan, frame.actual))
    fig = go.Figure()
    fig.add_scatter(x=frame.time, y=frame.actual, name=T(ka, "ფაქტი", "Actual"), line=dict(color=WHITE, width=2.5))
    fig.add_scatter(x=frame.time, y=frame.plan, name=T(ka, "სსე-ის გეგმა", "GSE plan"), line=dict(color=TEAL, width=2, dash="dot"))
    mark_holidays(fig, pd.Timestamp(start), pd.Timestamp(end), ka)
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, "გეგმა და ფაქტი, საათობრივად", "Plan and actual, hourly"), 420), "pf_main")
    err = frame.plan - frame.actual
    fig = go.Figure(go.Bar(x=frame.time, y=err, marker_color=[TEAL if v >= 0 else VIOLET for v in err.fillna(0)],
                           name=T(ka, "გეგმა - ფაქტი", "Plan - actual")))
    fig.update_yaxes(title_text=unit_label(ka))
    chart(style(fig, T(ka, "გადახრა (გეგმა - ფაქტი)", "Deviation (plan - actual)"), 260), "pf_err")
    st.caption(T(ka, "საათი = 20 სამწუთიანი ჩანაწერის საშუალო; არასრული საათი შედარებაში არ შედის. საათის დასასრულის წესი პირობითია.",
                 "Hour = mean of 20 three-minute records; incomplete hours are left out. The hour-ending convention is provisional."))
    st.download_button("CSV", frame.to_csv(index=False), f"plan-vs-actual-{start}-{end}.csv", key="pf_csv")


# ---------------- Forecast vs actual ----------------

def forecast_fact(ctx):
    from src.compare_live import LEAD_NAMES, MAX_DAYS, metrics
    ka = ctx.ka
    st.subheader(T(ka, "პროგნოზი და ფაქტი", "Forecast vs actual"))
    lead = st.radio(T(ka, "რამდენით ადრე", "Lead time"), list(LEAD_NAMES), index=2, horizontal=True, key="ff_lead",
                    format_func=lambda k: LEAD_NAMES[k][0 if ka else 1])
    if not ctx.dsn:
        _no_store(ka)
    else:
        start, end = _range(ka, "ff_range", _today(), 7, MAX_DAYS)
        frame = cached_forecast(ctx.dsn, lead, str(start), str(end))
        if frame is None or frame.empty:
            empty(ka, "ამ ჰორიზონტზე და პერიოდში გაცემული პროგნოზები ჯერ არ არის.", "No forecasts were issued for this lead time and period yet.")
        else:
            models = sorted(frame.model.unique())
            chosen = st.multiselect(T(ka, "მოდელები", "Models"), models, default=models, key="ff_models")
            fig = go.Figure()
            base = frame.drop_duplicates("time").sort_values("time")
            fig.add_scatter(x=base.time, y=base.actual, name=T(ka, "ფაქტი", "Actual"), line=dict(color=WHITE, width=2.5))
            if lead == "da":
                fig.add_scatter(x=base.time, y=base.plan, name=T(ka, "სსე-ის გეგმა", "GSE plan"), line=dict(color=TEAL, width=2, dash="dot"))
            rows = []
            for i, m in enumerate(chosen):
                part = frame[frame.model == m]
                fig.add_scatter(x=part.time, y=part.forecast, name=m, line=dict(color=COLORS[(i + 1) % len(COLORS)], width=1.6))
                rows.append({T(ka, "მოდელი", "Model"): m, **metrics(part.forecast, part.actual)})
            if lead == "da":
                rows.append({T(ka, "მოდელი", "Model"): T(ka, "სსე-ის გეგმა", "GSE plan"), **metrics(base.plan, base.actual)})
            mark_holidays(fig, pd.Timestamp(start), pd.Timestamp(end), ka)
            fig.update_yaxes(title_text=unit_label(ka))
            chart(style(fig, T(ka, "პროგნოზი და ფაქტი", "Forecast and actual"), 440), "ff_main")
            if rows:
                table = pd.DataFrame(rows)
                st.dataframe(table.style.format({"MAE": fmt, "RMSE": fmt, "bias": fmt,
                                                 "WAPE %": lambda v: fmt(v, 2), "hours": lambda v: fmt(v, 0)}), hide_index=True)
            cutoff = sorted({v.split("/")[1] for v in frame.model_version if v.startswith("archive-v1/")})
            st.caption(T(ka, "live_week_ratio იყენებს GSE-ის ცოცხალ საათობრივ ფაქტს (ერთი კვირის წინანდელი იგივე საათი × ბოლო 3 საათის დონე). დანარჩენი საცდელი მოდელები მხოლოდ ისტორიულ არქივს იყენებენ" + (f" (ბოლო დღე {cutoff[-1]})" if cutoff else "") +
                         ". პროგნოზი აღებულია უახლესი გაცემიდან, რომელიც სამიზნე საათამდე არჩეული დროით ადრე გაიცა.",
                         "live_week_ratio uses GSE live hourly actuals (same hour one week earlier × level of the last 3 hours). The other experimental models use the historical archive only" + (f" (last day {cutoff[-1]})" if cutoff else "") +
                         ". Each value comes from the latest issue made at least the chosen lead time before the hour."))
            st.download_button("CSV", frame.to_csv(index=False), f"forecast-vs-actual-{lead}-{start}-{end}.csv", key="ff_csv")
    if ctx.public and ctx.archive is not None and ctx.archive.origin == "published":
        with st.expander(T(ka, "ისტორიული ტესტი (2021-2026, ექვსი მოდელი)", "Historical backtest (2021-2026, six models)")):
            from src.dashboard.compare import render
            render(ctx, "fc")
