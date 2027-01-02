"""Plan vs actual and forecast vs actual over a user-chosen window, from the read-only store.

Actual = mean of the 20 three-minute GSE slots of an hour (hour END, an experimental
convention shared with src/score_live.py); an hour with any slot missing is left out,
never filled. Plan = GSE's day-ahead series as received before the target day began.
Forecasts = experimental DemandCast issues, the latest one issued at least the chosen
lead time before the hour started. Values are compared as stored; nothing is rescaled.
"""
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from math import fsum, isfinite

import pandas as pd

from src.live import TBILISI
from src.live.hourly import expected_slots
from src.score_live import LIVE, _latest

# key: (registry horizon, minimum lead in hours; "decision" = issued on D-1 at or before 17:00:00
# Tbilisi, the owner-confirmed Day-Ahead decision time, with GSE's plan as received by that same
# instant; "legacy1200" = the earlier experimental D-1 12:00 rule, kept only as a labelled variant).
# Lead = hour start - issued_at. The d7 batch is issued hourly and covers the 168 hours after
# its input cutoff, so its last target starts under 167 h after issue: a full 7-day (168 h)
# lead never exists. The longest lead offered is therefore 6 days (>= 144 h), named as such.
LEADS = {"h1": ("rolling24", 1), "h6": ("rolling24", 6), "da": ("day_ahead", "decision"), "d6": ("d7", 144),
         "da1200": ("day_ahead", "legacy1200")}
LEAD_NAMES = {"h1": ("1 სთ-ით ადრე", "1 hour ahead"), "h6": ("6 სთ-ით ადრე", "6 hours ahead"),
              "da": ("დღით ადრე", "Day-ahead"), "d6": ("6 დღით ადრე", "6 days ahead"),
              "da1200": ("დღით ადრე (ძველი 12:00 წესი)", "Day-ahead (legacy 12:00 rule)")}


def decision_time(day, rule="decision"):
    """D-1 17:00:00 Tbilisi (or D-1 12:00:00 for the legacy variant) for target day `day`, in UTC."""
    hours = 7 if rule == "decision" else 12
    return hour_start(day, 1).astimezone(timezone.utc) - timedelta(hours=hours)
MAX_DAYS = 31

ISSUED = """
SELECT model, model_version, target, issued_at, value::float8
FROM demandcast.issued
WHERE horizon=%s AND timing='forecast' AND split_part(target,'/',1) BETWEEN %s AND %s
"""


def hour_start(day, hour):
    return datetime.fromisoformat(day).replace(tzinfo=TBILISI) + timedelta(hours=hour - 1)


def _by_key(records):
    out = defaultdict(list)
    for kind, key, stamp, values in records:
        out[kind, key].append((stamp.astimezone(timezone.utc), values))
    return out


def actuals(records, days, now):
    """{(day, hour): mean} for complete hours only."""
    by_key, out = _by_key(records), {}
    for day in days:
        for hour in range(1, 25):
            if hour_start(day, hour) + timedelta(hours=1) > now:
                continue
            slots = expected_slots(day, hour, "end")
            samples = [_latest(by_key["actual", s], now, 1) for s in slots]
            # As in score_live._match: a record received before its own slot is invalid.
            if all(e is not None and e[0] >= datetime.fromisoformat(s).replace(tzinfo=TBILISI)
                   for s, e in zip(slots, samples)):
                out[day, hour] = fsum(e[1][0] for e in samples) / len(slots)
    return out


def plans(records, days, rule=None):
    """{(day, hour): GSE plan}. rule None: the latest version received before the day began (the
    plan-vs-actual page); "decision"/"legacy1200": the latest version received by that Day-Ahead
    decision time, the same information limit as our own Day-Ahead issue."""
    by_key, out = _by_key(records), {}
    for day in days:
        limit = hour_start(day, 1).astimezone(timezone.utc) if rule is None else decision_time(day, rule)
        entry = _latest(by_key["forecast", day], limit, 24)
        if entry is not None:
            for hour, value in enumerate(entry[1], 1):
                out[day, hour] = float(value)
    return out


def pick_issues(rows, lead):
    """{(model, day, hour): (value, issued_at, model_version)}: per target, the latest issue that
    respects the lead time. rows: (model, model_version, target, issued_at, value)."""
    best = {}
    for model, version, target, issued, value in rows:
        day, label = target.split("/")
        hour = int(label)
        start = hour_start(day, hour)
        issued = issued.astimezone(timezone.utc)
        if isinstance(lead, str):
            d1 = hour_start(day, 1).astimezone(timezone.utc) - timedelta(days=1)       # D-1 00:00 Tbilisi
            limit = decision_time(day, lead)
            ok = d1 <= issued and (issued <= limit if lead == "decision" else issued < limit)
        else:
            ok = issued <= start - timedelta(hours=lead)
        if not ok or not isfinite(value):
            continue
        key = (model, day, hour)
        if key not in best or issued > best[key][1]:
            best[key] = (float(value), issued, version)
    return best


def days_between(start, end):
    return [str(d.date()) for d in pd.date_range(start, end)]


def _records(conn, days):
    end = (datetime.fromisoformat(days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:00")
    return conn.execute(LIVE, (days[0], end)).fetchall()


def plan_vs_actual(conn, start, end, now=None):
    now = now or datetime.now(timezone.utc)
    days = days_between(start, end)[-MAX_DAYS:]
    records = _records(conn, days)
    act, plan = actuals(records, days, now), plans(records, days)
    keys = sorted(set(act) | set(plan))
    return pd.DataFrame([(d, h, hour_start(d, h).replace(tzinfo=None), act.get((d, h)), plan.get((d, h)))
                         for d, h in keys], columns=["date", "hour", "time", "actual", "plan"])


def forecast_vs_actual(conn, lead_key, start, end, now=None):
    now = now or datetime.now(timezone.utc)
    horizon, lead = LEADS[lead_key]
    days = days_between(start, end)[-MAX_DAYS:]
    records = _records(conn, days)
    act, plan = actuals(records, days, now), plans(records, days, lead if isinstance(lead, str) else None)
    picked = pick_issues(conn.execute(ISSUED, (horizon, days[0], days[-1])).fetchall(), lead)
    rows = [(m, d, h, hour_start(d, h).replace(tzinfo=None), v, act.get((d, h)), plan.get((d, h)), i, ver)
            for (m, d, h), (v, i, ver) in picked.items()]
    return pd.DataFrame(rows, columns=["model", "date", "hour", "time", "forecast", "actual", "plan",
                                       "issued_at", "model_version"]).sort_values(["model", "time"], ignore_index=True)


def metrics(pred, actual):
    """MAE, RMSE, WAPE %, bias over hours where both exist."""
    both = pd.DataFrame({"p": pred, "a": actual}).dropna()
    if both.empty:
        return {"hours": 0, "MAE": None, "RMSE": None, "WAPE %": None, "bias": None}
    e = both.p - both.a
    return {"hours": len(both), "MAE": e.abs().mean(), "RMSE": (e ** 2).mean() ** 0.5,
            "WAPE %": 100 * e.abs().sum() / both.a.abs().sum(), "bias": e.mean()}
