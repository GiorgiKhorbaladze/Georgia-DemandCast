"""Pre-registered fixed day-ahead study (owner request 2026-12-26): DemandCast candidates vs the
GSE day-ahead plan on the same hours, with the same actuals, as of the same issue time.

Protocol, fixed BEFORE looking at any result of this script (registered 2026-12-26, FREEZE below):
- Target day D, all 24 hour labels. Study cutoff: D-1 at ISSUE_LOCAL = 17:00 Tbilisi (13:00 UTC; owner-confirmed day-ahead cutoff, 2026-12-26),
  i.e. a forecast counts as day-ahead only if issued by then. The report lists when GSE plan files
  were actually received (and their source Last-Modified), so the claim is limited to "both
  forecasts with the data available at the 17:00 cutoff". Every input is rebuilt from records RECEIVED by that moment
  (GSE 3-minute actuals, GSE plan files, Open-Meteo snapshots); nothing later is used.
- GSE plan: the latest version received before our issue time ("same cutoff"), and separately
  the latest received before D starts ("GSE final") for reference. Our superiority is judged
  only against "same cutoff"; days without such a version are reported and excluded.
- Truth: complete hours (20/20 slots; 3-minute slots grouped by the experimental "end"
  convention, see src/compare_live.py) from the latest versions; one series for every model.
  Units as stored (MW hourly mean; MWh for the daily energy = sum of 24 hourly means x 1 h).
  Hour label h = GSE index h-1, interval start, Asia/Tbilisi (owner-confirmed). Still open: the
  demand perimeter and the 3-minute slot-to-hour grouping.
- Scored hours: only where truth, the same-cutoff GSE plan and every candidate exist.
- Development = target days before FREEZE (already seen, never called a test).
  Holdout = target days on or after FREEZE: the only period on which a claim may be made.
- These are REPLAYS (synthesised issue times), not prospective issues; prospective results
  are the forecasts actually stored in the registry and are scored on the dashboard.

Candidates (all constants fixed a priori; none is tuned on any period):
- weekly_naive       y(t - 168 h)
- median3w           median of y(t - 168 h), y(t - 336 h), y(t - 504 h)
- live_week_ratio    the deployed model's own code (src.live_model.values), as of the cutoff
- live_nowcast       src.live_nowcast.forecast with the 3-minute records received by the cutoff
- live_xgboost       src.live_xgb.predict_at: trained and fed only on hours complete as of the
                     cutoff (same receipt cutoff as every other input); missing when too little
                     history (MIN_ROWS) or a needed hour is absent
- live_sarimax       src.live_sarimax.predict_at (pre-registered 2026-12-26, added after the
                     first runs of this study; its own spec is fixed in that module)
- median3w_bias      median3w x median of (actual / median3w) over the 7 previous complete days
                     (robust level correction; days whose median3w is computable as of the issue)
- median3w_temp      median3w + b * dHDD, dHDD = HDD of the target's forecast temperature minus the
                     mean HDD of the three reference hours. Target hour: the snapshot with the latest
                     received_utc <= issue cutoff. Reference (past) hours: the snapshot with the latest
                     received_utc <= min(cutoff, that hour's start), i.e. the shortest-lead FORECAST of
                     it, so target and references are both forecasts, not one forecast vs analysis.
                     HDD = max(0, 18 - T), T = mean of Tbilisi, Kutaisi, Batumi. b is fitted by
                     least squares on the 14 previous days available at issue (walk-forward, needs
                     >= 7 days); otherwise the candidate is missing that day.
Radiation is collected since 2026-12-26 and is not used (no history yet).
"""
import sys
from datetime import date, datetime, timedelta, timezone
from math import fsum
from statistics import median

from src.compare_live import _by_key, actuals, days_between, hour_start
from src.live import TBILISI
from src.score_live import _latest

FREEZE = date(2026, 12, 27)
ISSUE_LOCAL = (17, 0)                  # owner-confirmed day-ahead cutoff: D-1 17:00 Asia/Tbilisi
H = timedelta(hours=1)
WEEK = timedelta(hours=168)
MODELS = ("weekly_naive", "median3w", "live_week_ratio", "live_nowcast", "live_xgboost", "live_sarimax",
          "median3w_bias", "median3w_temp")
BASE_T = 18.0


def issue_time(day):
    """Aware UTC issue moment for target day `day` (ISO)."""
    d = date.fromisoformat(day) - timedelta(days=1)
    return datetime(d.year, d.month, d.day, *ISSUE_LOCAL, tzinfo=TBILISI).astimezone(timezone.utc)


def local(day, hour):
    return datetime.fromisoformat(day) + H * (hour - 1)


def k(t):
    return str(t.date()), t.hour + 1


def gse_plan(records, day, cutoff):
    """{hour: value} of the latest GSE plan for `day` received by `cutoff`, or None."""
    entry = _latest(_by_key(records)["forecast", day], cutoff, 24)
    return None if entry is None else {h: float(v) for h, v in enumerate(entry[1], 1)}


def _median3(hours, t):
    vals = [hours.get(k(t - WEEK * n)) for n in (1, 2, 3)]
    return None if None in vals else median(vals)


def temperatures(snapshots):
    """{local naive hour start: [(received_utc, mean T of the 3 cities)]} from snapshots
    (received_utc, payload); malformed snapshots are skipped."""
    out = {}
    for received, payload in snapshots:
        try:
            rows = payload["data"]
            times = rows[0]["hourly"]["time"]
            temps = [r["hourly"]["temperature_2m"] for r in rows]
            if len(rows) != 3 or any(len(t) != len(times) for t in temps):
                continue
        except (KeyError, TypeError, IndexError):
            continue
        for i, stamp in enumerate(times):
            vals = [t[i] for t in temps]
            if all(isinstance(v, (int, float)) for v in vals):
                out.setdefault(datetime.fromisoformat(stamp), []).append((received.astimezone(timezone.utc), fsum(vals) / 3))
    return out


def forecast_temp(temps, t, cutoff):
    """T forecast for hour start `t` (value labelled at t) from the snapshot with the latest
    received_utc <= cutoff."""
    known = [(r, v) for r, v in temps.get(t, []) if r <= cutoff]
    return max(known, key=lambda e: e[0])[1] if known else None


def short_lead_temp(temps, t, cutoff):
    """For a past hour: the latest snapshot received by both the cutoff and the hour's start (the
    shortest-lead forecast of it)."""
    start = t.replace(tzinfo=TBILISI).astimezone(timezone.utc)
    known = [(r, v) for r, v in temps.get(t, []) if r <= cutoff and r <= start]
    return max(known, key=lambda e: e[0])[1] if known else None


def hdd(v):
    return max(0.0, BASE_T - v)


def candidates(hours, temps, day, cutoff, history, records=None):
    """{model: {hour: value}} for target day `day`, inputs as of `cutoff` (aware UTC).
    `history`: {day: {hour: (actual, median3w, dHDD or None)}} of earlier days known at cutoff."""
    cut_local = cutoff.astimezone(TBILISI).replace(tzinfo=None)
    days_back = sorted(d for d in history if d < day)[-7:]
    ratios = [a / m for d in days_back for a, m, _ in history[d].values() if m]
    bias = median(ratios) if len(days_back) == 7 and ratios else None
    pairs = [(x, a - m) for d in sorted(d for d in history if d < day)[-14:]
             for a, m, x in history[d].values() if x is not None]
    n_days = len({d for d in sorted(history)[-14:] if any(v[2] is not None for v in history[d].values())})
    b = None
    if n_days >= 7:
        sxx = fsum(x * x for x, _ in pairs)
        b = fsum(x * y for x, y in pairs) / sxx if sxx > 0 else 0.0
    out = {m: {} for m in MODELS}
    targets = [local(day, h) for h in range(1, 25)]
    grid = [(f"{day}/{h}", "forecast") for h in range(1, 25)]
    from src import live_model, live_nowcast, live_xgb
    vals, _ = live_model.values(hours, grid, cut_local)
    if vals is not None:
        out["live_week_ratio"] = dict(zip(range(1, 25), vals))
    nc = live_nowcast.forecast(hours, live_nowcast.slots(records or [], cutoff), cut_local, targets)
    if nc is not None:
        out["live_nowcast"] = dict(zip(range(1, 25), nc["live_nowcast"]))
    recent = live_model.last_complete(hours, cut_local)
    if recent is not None:
        try:
            xg = live_xgb.predict_at(hours, recent[0], targets)
        except ImportError:
            xg = None                      # xgboost not installed: candidate missing
        if xg is not None:
            out["live_xgboost"] = dict(zip(range(1, 25), xg))
        try:
            from src import live_sarimax
            sx = live_sarimax.predict_at(hours, recent[0], targets)
        except ImportError:
            sx = None                      # statsmodels not installed: candidate missing
        if sx is not None:
            out["live_sarimax"] = dict(zip(range(1, 25), sx))
    for h in range(1, 25):
        t = local(day, h)
        w1, m3 = hours.get(k(t - WEEK)), _median3(hours, t)
        if w1 is not None:
            out["weekly_naive"][h] = w1
        if m3 is None:
            continue
        out["median3w"][h] = m3
        if bias is not None:
            out["median3w_bias"][h] = m3 * bias
        x = dhdd(temps, t, cutoff)
        if b is not None and x is not None:
            out["median3w_temp"][h] = m3 + b * x
    return out


def dhdd(temps, t, cutoff):
    fc = forecast_temp(temps, t, cutoff)
    refs = [short_lead_temp(temps, t - WEEK * n, cutoff) for n in (1, 2, 3)]
    if fc is None or None in refs:
        return None
    return hdd(fc) - fsum(hdd(r) for r in refs) / 3


def study(records, snapshots, target_days, all_days, now):
    """Rows (day, hour, actual, gse_same, gse_final, models...). Every input as of issue_time(day)."""
    import pandas as pd
    truth = actuals(records, all_days, now)
    temps = temperatures(snapshots)
    rows = []
    for day in target_days:
        cutoff = issue_time(day)
        hours = actuals(records, all_days, cutoff)
        history = {}
        for d in all_days:
            if d >= day or hour_start(d, 24) + H > cutoff:
                continue
            hist = {}
            for h in range(1, 25):
                a, m3 = hours.get((d, h)), _median3(hours, local(d, h))
                if a is not None and m3 is not None:
                    # QA #41 P2: each training row uses ITS OWN D-1 cutoff (weather vintage as it
                    # was when that day would have been forecast), never the current cutoff.
                    hist[h] = (a, m3, dhdd(temps, local(d, h), issue_time(d)))
            if len(hist) == 24:
                history[d] = hist
        cands = candidates(hours, temps, day, cutoff, history, records)
        same, final = gse_plan(records, day, cutoff), gse_plan(records, day, hour_start(day, 1).astimezone(timezone.utc))
        for h in range(1, 25):
            rows.append({"day": day, "hour": h, "actual": truth.get((day, h)),
                         "gse_same": (same or {}).get(h), "gse_final": (final or {}).get(h),
                         **{m: cands[m].get(h) for m in MODELS}})
    return pd.DataFrame(rows)


def score(frame, cols):
    """MAE, RMSE, WAPE %, bias per column on rows where actual and ALL cols exist; plus daily
    energy MAE (MWh) and daily peak magnitude / timing errors on complete days."""
    from src.compare_live import metrics
    common = frame.dropna(subset=["actual", *cols])
    out = {}
    days = [d for d, g in common.groupby("day") if len(g) == 24]
    full = common[common.day.isin(days)]
    for c in cols:
        m = metrics(common[c], common.actual)
        if days:
            g = full.groupby("day")
            m["energy MAE MWh"] = (g[c].sum() - g.actual.sum()).abs().mean()
            m["peak MAE"] = (g[c].max() - g.actual.max()).abs().mean()
            m["peak hour MAE"] = (g.apply(lambda x: x.loc[x[c].idxmax(), "hour"]) -
                                  g.apply(lambda x: x.loc[x.actual.idxmax(), "hour"])).abs().mean()
        out[c] = m
    return out, len(common), len(days)


def receipts(rows, target_days):
    """Markdown lines on GSE plan file timing: rows (key, received_utc, source_last_modified_utc)."""
    import pandas as pd
    out = ["GSE plan files (kind 'forecast'), per target day D: first receipt and source Last-Modified,"
           " local time relative to D 00:00 (negative = on D-1).", ""]
    f = pd.DataFrame(rows, columns=["day", "received", "modified"])
    f = f[f.day.isin(target_days)]
    if f.empty:
        return out + ["- none in the window"]
    def rel(day, stamp):
        if stamp is None or pd.isna(stamp):
            return None
        return (stamp.astimezone(TBILISI).replace(tzinfo=None) - datetime.fromisoformat(day)) / H
    first = f.groupby("day").apply(lambda g: rel(g.name, g.received.min()))
    mod = f.groupby("day").apply(lambda g: rel(g.name, g.modified.dropna().min()) if g.modified.notna().any() else None)
    cut = -(24 - ISSUE_LOCAL[0] - ISSUE_LOCAL[1] / 60)
    out.append(f"- days with a plan file: {first.size}; first receipt by the cutoff ({cut:+.1f} h): {(first <= cut).sum()}")
    out.append(f"- first receipt, hours from D 00:00: min {first.min():+.1f}, median {first.median():+.1f}, max {first.max():+.1f}")
    m = mod.dropna()
    if len(m):
        out.append(f"- source Last-Modified of the first version: min {m.min():+.1f}, median {m.median():+.1f}, "
                   f"max {m.max():+.1f} ({len(m)} days)")
    out.append(f"- versions per day: median {f.groupby('day').size().median():.0f}, max {f.groupby('day').size().max()}")
    return out


def report(frame, receipt_lines=()):
    lines = ["Fixed day-ahead study (replay, registered 2026-12-26). Study cutoff: D-1 %02d:%02d Tbilisi "
             "(UTC+4) = D-1 %02d:%02d UTC. Owner-confirmed day-ahead cutoff (2026-12-26)."
             % (*ISSUE_LOCAL, ISSUE_LOCAL[0] - 4, ISSUE_LOCAL[1]), "", *receipt_lines, ""]
    lines.append(f"Target days: {frame.day.nunique()}; with a same-cutoff GSE plan: "
                 f"{frame.dropna(subset=['gse_same']).day.nunique()}; with GSE final: "
                 f"{frame.dropna(subset=['gse_final']).day.nunique()}.")
    for m in MODELS:
        lines.append(f"- {m}: available on {frame[m].notna().sum()} of {len(frame)} hours")
    for name, part in (("DEVELOPMENT (seen, not a test)", frame[frame.day < str(FREEZE)]),
                       ("HOLDOUT (from %s)" % FREEZE, frame[frame.day >= str(FREEZE)])):
        lines += ["", f"### {name}"]
        for label, cols in (("all candidates vs GSE same cutoff", ["gse_same", *MODELS]),
                            ("each candidate vs GSE same cutoff, pairwise", None)):
            if cols is None:
                lines.append("")
                lines.append(f"{label}:")
                for m in MODELS:
                    res, n, nd = score(part, ["gse_same", m])
                    if n:
                        g, c = res["gse_same"], res[m]
                        lines.append(f"- {m}: {n} common h / {nd} full days, MAE {c['MAE']:.1f} vs GSE {g['MAE']:.1f}, "
                                     f"RMSE {c['RMSE']:.1f} vs {g['RMSE']:.1f}, bias {c['bias']:+.1f} vs {g['bias']:+.1f}"
                                     + (" (fewer than 7 full days: no conclusion)" if nd < 7 else ""))
                    else:
                        lines.append(f"- {m}: 0 common hours - model {int(part[m].notna().sum())} h, GSE same-cutoff "
                                     f"{int(part.gse_same.notna().sum())} h, actual {int(part.actual.notna().sum())} h, "
                                     f"model and GSE together {int((part[m].notna() & part.gse_same.notna()).sum())} h")
                continue
            res, n, nd = score(part, cols)
            lines.append(f"{label}: {n} common hours, {nd} full days")
            if not n:
                continue
            lines.append("| model | MAE | RMSE | WAPE % | bias | energy MAE MWh | peak MAE | peak hour MAE |")
            lines.append("|---|---|---|---|---|---|---|---|")
            for c in cols:
                r = res[c]
                extra = (f"{r['energy MAE MWh']:.0f} | {r['peak MAE']:.1f} | {r['peak hour MAE']:.2f}"
                         if "peak MAE" in r else "- | - | -")
                lines.append(f"| {c} | {r['MAE']:.1f} | {r['RMSE']:.1f} | {r['WAPE %']:.2f} | {r['bias']:+.1f} | {extra} |")
    return "\n".join(lines)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    from src import pgstore
    from src.score_live import LIVE
    back = int(argv[0]) if argv else 30
    with pgstore.connect() as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
        today = now.astimezone(TBILISI).date()
        all_days = days_between(today - timedelta(days=back + 28), today)
        end = (datetime.fromisoformat(all_days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:00")
        records = conn.execute(LIVE, (all_days[0], end)).fetchall()
        receipt_rows = conn.execute("SELECT key, received_utc, source_last_modified_utc FROM demandcast.scoring_live "
                                    "WHERE kind='forecast' AND key >= %s", (all_days[0],)).fetchall()
        snapshots = conn.execute("SELECT received_utc, payload FROM demandcast.weather_snapshots "
                                 "WHERE received_utc >= %s", (now - timedelta(days=back + 28),)).fetchall()
    targets = [d for d in days_between(today - timedelta(days=back), today - timedelta(days=1))]
    frame = study(records, snapshots, targets, all_days, now)
    print(f"Weather snapshots read: {len(snapshots)}.")
    print(report(frame, receipts(receipt_rows, targets)))


if __name__ == "__main__":
    main()
