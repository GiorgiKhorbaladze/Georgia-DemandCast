"""Segment analysis and a combined ranking of tournament forecasts (research; historical backtest).

    python -m src.forecast.evaluate FORECASTS.csv.gz --archive demand.csv [--models ...]

Everything is computed on the COMMON sample: target hours that every listed model forecast, so
models are compared on the same hours. Segments (by target hour, Tbilisi hour labels):
winter (Dec-Feb), summer (Jun-Aug), workday (Mon-Fri, not a public holiday), weekend/holiday,
peak (each day's highest actual hour) and minimum (each day's lowest actual hour).
Metrics: MAE, RMSE, WAPE, bias (forecast - actual), daily-energy absolute error (|sum of 24 hours
forecast - actual|, MWh per day, only for complete days), daily-peak MAE (MW) and peak-hour error.
Ranking: each model's rank on each of MAE, RMSE, WAPE, |bias|, daily-energy MAE and daily-peak MAE
(1 = best), averaged with equal weight; ties share the lower rank. The weighting is fixed here in
advance and is a summary device, not a selection rule.
"""
import argparse
import json

import numpy as np
import pandas as pd

RANK_KEYS = ("mae", "rmse", "wape_pct", "abs_bias", "daily_energy_mae", "daily_peak_mae")


def _metrics(a, f):
    e = f - a
    return {"n": int(len(a)), "mae": float(np.abs(e).mean()), "rmse": float(np.sqrt((e ** 2).mean())),
            "wape_pct": float(np.abs(e).sum() / np.abs(a).sum() * 100), "bias": float(e.mean())}


def full_days(frame):
    """Boolean per row: its day has all 24 distinct target hours in the (common) sample."""
    day = frame.target // 24
    return (frame.groupby(day).target.transform("nunique") == 24).to_numpy()


def segments(frame, dates, holidays=()):
    """Masks over rows. Peak/minimum hours are defined only on FULL days of the common sample (a
    partial day's highest row is not its peak); ties resolve to the earliest hour."""
    day = frame.target // 24
    d = pd.DatetimeIndex(dates[day.to_numpy()])
    hol = np.isin(d.normalize(), pd.DatetimeIndex(list(holidays)))
    full = full_days(frame)
    rank_hi = frame.groupby(day).actual.rank(method="first", ascending=False).to_numpy()
    rank_lo = frame.groupby(day).actual.rank(method="first", ascending=True).to_numpy()
    return {"all": np.ones(len(frame), bool), "winter": np.isin(d.month, (12, 1, 2)),
            "summer": np.isin(d.month, (6, 7, 8)), "workday": (d.day_of_week < 5) & ~hol,
            "weekend_holiday": (d.day_of_week >= 5) | hol, "peak_hour": full & (rank_hi == 1),
            "min_hour": full & (rank_lo == 1)}


def _nan_none(x):
    return None if x is None or not np.isfinite(x) else float(x)


def daily(frame, model):
    """Complete days only (24 distinct target hours); rows sorted by target, so the peak hour does
    not depend on row order."""
    frame = frame.sort_values("target", kind="stable")
    g = frame.assign(day=frame.target // 24).groupby("day")
    full = g.target.nunique() == 24
    if not full.any():
        return {"days": 0, "daily_energy_mae": None, "daily_energy_bias": None, "daily_peak_mae": None,
                "daily_peak_bias": None, "peak_hour_mae_h": None}
    energy = (g[model].sum() - g.actual.sum())[full]
    peak = (g[model].max() - g.actual.max())[full]
    hour_err = (g.apply(lambda x: abs(int(np.argmax(x[model].to_numpy())) - int(np.argmax(x.actual.to_numpy())))))[full]
    return {"days": int(full.sum()), "daily_energy_mae": float(energy.abs().mean()),
            "daily_energy_bias": float(energy.mean()), "daily_peak_mae": float(peak.abs().mean()),
            "daily_peak_bias": float(peak.mean()), "peak_hour_mae_h": float(hour_err.mean())}


def evaluate(frame, dates, models, holidays=(), dedupe=None):
    """Metrics on the COMMON hours (rows where every model and the actual exist). Each target hour
    must appear once: a multi-origin frame (rolling / 7-day) raises unless dedupe='last_cutoff'
    (per target, the origin with the latest cutoff, i.e. the shortest lead) is chosen explicitly."""
    frame = frame.sort_values(["target"] + (["cutoff"] if "cutoff" in frame else []), kind="stable")
    if frame.target.duplicated().any():
        if dedupe != "last_cutoff":
            raise ValueError("duplicate target hours (several origins): pass dedupe='last_cutoff' or select one lead")
        frame = frame.drop_duplicates("target", keep="last")
    rows = len(frame)
    f = frame.dropna(subset=list(models) + ["actual"]).reset_index(drop=True)
    out = {"forecast_rows": int(rows), "common_hours": int(len(f)), "common_full_days": int(full_days(f).sum() // 24) if len(f) else 0,
           "models": list(models), "segments": {}, "overall": {}, "ranking": []}
    if f.empty:
        out["overall"] = {m: {"n": 0} for m in models}
        return out
    seg = segments(f, dates, holidays)
    for name, mask in seg.items():
        if not mask.any():
            out["segments"][name] = {m: {"n": 0} for m in models}          # no hours in this segment
            continue
        out["segments"][name] = {m: _metrics(f.actual[mask].to_numpy(), f[m][mask].to_numpy()) for m in models}
    for m in models:
        row = dict(out["segments"]["all"][m], **daily(f, m))
        row["abs_bias"] = abs(row["bias"])
        out["overall"][m] = row
    for m in models:
        out["overall"][m] = {k: (_nan_none(v) if isinstance(v, float) else v) for k, v in out["overall"][m].items()}
    table = pd.DataFrame(out["overall"]).T
    if table[list(RANK_KEYS)].isna().any().any():                  # e.g. no complete day: no ranking
        return out
    ranks = table[list(RANK_KEYS)].astype(float).rank(method="min")
    table["mean_rank"] = ranks.mean(axis=1)
    out["ranking"] = [{"model": m, "mean_rank": float(r), **{k: int(ranks.loc[m, k]) for k in RANK_KEYS}}
                      for m, r in table.mean_rank.sort_values(kind="stable").items()]
    return out


def main(argv=None):
    from src.forecast.data import from_archive
    from src.calendar_ge import holiday_dates
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("forecasts")
    p.add_argument("--archive", required=True)
    p.add_argument("--models", nargs="+")
    p.add_argument("--dedupe", choices=["last_cutoff"])
    a = p.parse_args(argv)
    frame = pd.read_csv(a.forecasts)
    models = a.models or [c for c in frame.columns if c not in ("cutoff", "target", "actual")]
    series = from_archive(a.archive)
    hol = holiday_dates(sorted({d.year for d in series.dates}))
    print(json.dumps(evaluate(frame, series.dates, models, hol, a.dedupe), indent=1, allow_nan=False))


if __name__ == "__main__":
    main()
