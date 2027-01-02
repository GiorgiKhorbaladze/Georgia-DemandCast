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


def segments(frame, dates, holidays=()):
    day = frame.target // 24
    d = pd.DatetimeIndex(dates[day.to_numpy()])
    hol = np.isin(d.normalize(), pd.DatetimeIndex(list(holidays)))
    rank_hi = frame.groupby(day).actual.rank(method="first", ascending=False)
    rank_lo = frame.groupby(day).actual.rank(method="first", ascending=True)
    return {"all": np.ones(len(frame), bool), "winter": np.isin(d.month, (12, 1, 2)),
            "summer": np.isin(d.month, (6, 7, 8)), "workday": (d.day_of_week < 5) & ~hol,
            "weekend_holiday": (d.day_of_week >= 5) | hol, "peak_hour": (rank_hi == 1).to_numpy(),
            "min_hour": (rank_lo == 1).to_numpy()}


def daily(frame, model):
    g = frame.assign(day=frame.target // 24).groupby("day")
    full = g.size() == 24
    energy = (g[model].sum() - g.actual.sum())[full]
    peak = (g[model].max() - g.actual.max())[full]
    hour_err = (g.apply(lambda x: abs(int(np.argmax(x[model].to_numpy())) - int(np.argmax(x.actual.to_numpy())))))[full]
    return {"days": int(full.sum()), "daily_energy_mae": float(energy.abs().mean()),
            "daily_energy_bias": float(energy.mean()), "daily_peak_mae": float(peak.abs().mean()),
            "daily_peak_bias": float(peak.mean()), "peak_hour_mae_h": float(hour_err.mean())}


def evaluate(frame, dates, models, holidays=()):
    f = frame.dropna(subset=list(models) + ["actual"]).reset_index(drop=True)
    seg = segments(f, dates, holidays)
    out = {"common_hours": int(len(f)), "models": list(models), "segments": {}, "overall": {}}
    for name, mask in seg.items():
        if not mask.any():
            out["segments"][name] = {m: {"n": 0} for m in models}          # no hours in this segment
            continue
        out["segments"][name] = {m: _metrics(f.actual[mask].to_numpy(), f[m][mask].to_numpy()) for m in models}
    for m in models:
        row = dict(out["segments"]["all"][m], **daily(f, m))
        row["abs_bias"] = abs(row["bias"])
        out["overall"][m] = row
    table = pd.DataFrame(out["overall"]).T
    ranks = table[list(RANK_KEYS)].rank(method="min")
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
    a = p.parse_args(argv)
    frame = pd.read_csv(a.forecasts)
    models = a.models or [c for c in frame.columns if c not in ("cutoff", "target", "actual")]
    series = from_archive(a.archive)
    hol = holiday_dates(sorted({d.year for d in series.dates}))
    print(json.dumps(evaluate(frame, series.dates, models, hol), indent=1))


if __name__ == "__main__":
    main()
