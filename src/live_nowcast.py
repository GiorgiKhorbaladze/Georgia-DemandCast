"""Experimental live nowcast (owner request 2026-12-25): week-earlier hour x recent level,
plus a latest-3-minute correction that fades with the lead time.

forecast(t) = actual(t - 168 h) * L * (1 + (c - 1) * exp(-lead / TAU))
  L    = (r3 + r24) / 2, r_n = sum of the last n complete hours / the same hours a week earlier
  c    = mean of the latest 3-minute slots of the hour in progress / the same slots a week
         earlier, divided by L (the part of the current level that L does not already carry)
  lead = hours from the issue time to the target hour start

The constants are fixed a priori (L weights 1/2, TAU = 3 h, at least MIN_SLOTS slots, newest slot
at most MAX_SLOT_AGE old); they are NOT fitted on the short live sample, so a backtest on that
sample is an honest out-of-sample check, still preliminary because the sample is small.
If the 3-minute data are stale or incomplete the correction is skipped (c = 1) and the reason is
logged; if a complete hour needed by L or the week-earlier reference is missing, the run is skipped.

Pre-registered candidate rule, NOT active (owner 2026-12-26): for day-ahead, no level correction,
i.e. live_nowcast equal to weekly_naive. Recorded before testing; to be evaluated on day-ahead
origins after this date only, then accepted or rejected by the owner. The code still applies L.

Not included yet, by design: weather (the stored Open-Meteo snapshots carry temperature and
humidity only, and src/weather_live.py limits them to display) and the rooftop solar estimate
(see SOLAR_SOURCES). Actuals: GSE gse channel, hour END convention, as in src/compare_live.py;
the demand perimeter and the hour convention remain unconfirmed.
"""
import sys
from datetime import datetime, timedelta, timezone
from math import exp, fsum

from src import pgstore
from src.compare_live import _by_key
from src.live import TBILISI
from src.live_model import RECENT, WEEK, key, last_complete, run
from src.score_live import _latest

MODEL = "live_nowcast"
PREFIX = "live-nowcast-v1"
H = timedelta(hours=1)
SLOT = timedelta(minutes=3)
TAU = 3.0             # hours: e-folding of the 3-minute correction
MIN_SLOTS = 5         # at least 15 minutes of the hour in progress
MAX_SLOT_AGE = timedelta(minutes=15)
DAY_HOURS = range(7, 19)   # hour starts 07:00-18:00 local count as "day" in the report (convention)

# Rooftop solar (net-metering micro-generation) installed capacity: sources found 2026-12-25 for a
# later, separately flagged estimate. Application-based figures; not generation, not used here.
SOLAR_SOURCES = (
    ("2024-12-31", 143.9, "IEA, Georgia Energy Profile - energy security (about 1 683 facilities)"),
    ("2025-12-31", 320.942, "GNERC Annual Report 2025 (2 497 plants, 320 942 kW)"),
    ("2025-12-31", 305.0, "Galt & Taggart, Georgia's Electricity Market Watch 2025 (2 427 plants; application data)"),
)


def slots(records, now):
    """{local naive slot end: value}: latest version received by `now`, never before its own slot."""
    out = {}
    for (kind, slot), entries in _by_key(records).items():
        if kind != "actual":
            continue
        entry = _latest(entries, now, 1)
        end = datetime.fromisoformat(slot)
        if entry is not None and entry[0] >= end.replace(tzinfo=TBILISI):
            out[end] = float(entry[1][0])
    return out


def correction(slot_values, now_local):
    """(c / 1 when skipped, reason or None). Uses the consecutive slots of the hour in progress."""
    start = now_local.replace(minute=0, second=0, microsecond=0)
    run_, t = [], start + SLOT
    while t <= now_local:
        if t in slot_values:
            run_.append(t)
        elif run_:
            break
        t += SLOT
    if not run_:
        return None, "no 3-minute slot in the hour in progress"
    if run_[0] != start + SLOT:
        return None, "first slots of the hour in progress missing"
    if now_local - run_[-1] > MAX_SLOT_AGE:
        return None, "latest 3-minute slot older than 15 min"
    if len(run_) < MIN_SLOTS:
        return None, f"only {len(run_)} slot(s) in the hour in progress"
    week = [slot_values.get(t - WEEK) for t in run_]
    if None in week or fsum(week) <= 0:
        return None, "week-earlier 3-minute slots missing"
    return fsum(slot_values[t] for t in run_) / fsum(week), None


def level(hours, newest):
    """(L, r3) from complete hours ending at `newest`, or None when an hour is missing."""
    def ratio(n):
        now = [hours.get(key(newest - H * k)) for k in range(n)]
        week = [hours.get(key(newest - H * k - WEEK)) for k in range(n)]
        if None in now or None in week or fsum(week) <= 0:
            return None
        return fsum(now) / fsum(week)
    r3, r24 = ratio(RECENT), ratio(24)
    return None if r3 is None or r24 is None else ((r3 + r24) / 2, r3)


def forecast(hours, slot_values, now_local, targets):
    """{'live_nowcast', 'live_nowcast_no3m', 'live_week_ratio', 'weekly_naive'}: lists aligned with
    `targets` (hour starts), plus 'note'; None when a needed complete hour is missing."""
    recent = last_complete(hours, now_local)
    if recent is None:
        return None
    lv = level(hours, recent[0])
    refs = [hours.get(key(t - WEEK)) for t in targets]
    if lv is None or None in refs:
        return None
    big, r3 = lv
    c, note = correction(slot_values, now_local)
    c = 1.0 if c is None else c / big
    out = {"weekly_naive": refs, "live_week_ratio": [r * r3 for r in refs],
           "live_nowcast_no3m": [r * big for r in refs], "live_nowcast": [], "note": note, "newest": recent[0]}
    for t, r in zip(targets, refs):
        lead = max((t - now_local) / H, 0.0)
        out["live_nowcast"].append(r * big * (1 + (c - 1) * exp(-lead / TAU)))
    return out


def values(hours, grid, now_local, records=None, now=None):
    """live_model.run hook."""
    targets = []
    for target, _ in grid:
        day, label = target.split("/")
        targets.append(datetime.fromisoformat(day) + H * (int(label) - 1))
    out = forecast(hours, slots(records or [], now), now_local, targets)
    if out is None:
        return None, None
    if out["note"]:
        print(f"::notice::{MODEL}: 3-minute correction skipped ({out['note']})")
    return out["live_nowcast"], out["newest"]


values.uses_records = True

MODELS = ("live_nowcast", "live_nowcast_no3m", "live_week_ratio", "weekly_naive")


def backtest(records, days, origins):
    """Replays issues at each origin (aware UTC) using only records received by then. Rows for
    leads 1, 6 and 24 h (target = first hour starting at least that long after the origin) and,
    for origins from 08:00:00 to 17:00:00 local inclusive, day-ahead (the 24 hours of the next day)."""
    import pandas as pd
    from src.compare_live import actuals
    truth = actuals(records, days, max(o for o in origins) + timedelta(days=3))
    rows = []
    for origin in origins:
        local = origin.astimezone(TBILISI).replace(tzinfo=None)
        hours = actuals(records, days, origin)
        sv = slots(records, origin)
        base = local.replace(minute=0, second=0, microsecond=0)
        sets = {f"{k}h": [base + H * (k + (local > base))] for k in (1, 6, 24)}
        if pgstore.in_da_window(local):
            sets["day_ahead"] = [datetime.combine(local.date() + timedelta(days=1), datetime.min.time()) + H * k
                                 for k in range(24)]
        for horizon, targets in sets.items():
            out = forecast(hours, sv, local, targets)
            if out is None:
                continue
            for i, t in enumerate(targets):
                actual = truth.get(key(t))
                if actual is None:
                    continue
                rows.append({"horizon": horizon, "origin": local, "target": t, "actual": actual,
                             "month": t.strftime("%Y-%m"), "part": "day" if t.hour in DAY_HOURS else "night",
                             "corrected": out["note"] is None, "skip": out["note"] or "", **{m: out[m][i] for m in MODELS}})
    return pd.DataFrame(rows)


def report(frame):
    """Markdown: aggregate metrics only (no hourly values), per horizon, then month and day/night."""
    from src.compare_live import metrics
    lines = [f"Preliminary: {frame.origin.nunique()} origins, {len(frame)} common (origin, target) pairs. "
             "Constants fixed a priori, not fitted on this sample.", ""]
    head = "| horizon | split | model | hours | MAE | RMSE | WAPE % | bias |\n|---|---|---|---|---|---|---|---|"
    lines.append(head)
    for horizon in ("1h", "6h", "24h", "day_ahead"):
        sub = frame[frame.horizon == horizon]
        if sub.empty:
            continue
        splits = [("all", sub)] + [(m, g) for m, g in sub.groupby("month")] + [(p, g) for p, g in sub.groupby("part")]
        for name, g in splits:
            for m in MODELS:
                r = metrics(g[m], g.actual)
                lines.append(f"| {horizon} | {name} | {m} | {r['hours']} | {r['MAE']:.1f} | {r['RMSE']:.1f} | "
                             f"{r['WAPE %']:.2f} | {r['bias']:.1f} |")
    share = frame.corrected.mean() * 100
    lines += ["", f"3-minute correction applied on {share:.0f}% of rows (skipped when stale or incomplete)."]
    for reason, n in frame[~frame.corrected].groupby("skip").origin.nunique().items():
        lines.append(f"- skipped at {n} origin(s): {reason}")
    return "\n".join(lines)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    from src import pgstore
    if argv[:1] == ["backtest"]:
        from src.compare_live import days_between
        from src.score_live import LIVE
        back = int(argv[1]) if len(argv) > 1 else 14
        with pgstore.connect() as conn:
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
            local = now.astimezone(TBILISI).replace(tzinfo=None)
            days = days_between(local.date() - timedelta(days=back + 9), local.date())
            end = (datetime.fromisoformat(days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:00")
            records = conn.execute(LIVE, (days[0], end)).fetchall()
            # Origins: an hourly grid at the median minute of the real live_week_ratio issue times,
            # so the 3-minute data available match the sync's timing while every hour (and the
            # 08-12 day-ahead window) is covered; minute 25 when there are no real issues yet.
            minutes = sorted(r[0].astimezone(timezone.utc).minute for r in conn.execute(
                "SELECT issued_at FROM forecast_batches WHERE model='live_week_ratio' AND horizon='rolling24' "
                "AND issued_at >= %s", (now - timedelta(days=back),)).fetchall())
        minute = minutes[len(minutes) // 2] if minutes else 25
        first = (now - timedelta(days=back)).replace(minute=minute, second=0, microsecond=0)
        origins = [first + H * k for k in range(back * 24) if first + H * k < now - timedelta(hours=2)]
        print(f"Origins: {len(origins)} hourly at minute {minute} "
              f"({'median of ' + str(len(minutes)) + ' real issues' if minutes else 'default'}).\n")
        frame = backtest(records, days, origins)
        print(report(frame) if not frame.empty else "backtest: not enough complete live hours")
        return
    with pgstore.connect() as conn:
        ids = run(conn, model=MODEL, predict=values, prefix=PREFIX)
        print(f"{MODEL}: issued {len(ids)} batch(es)")


if __name__ == "__main__":
    main()
