"""Temperature sensitivity of demand, degree days and regional weighting (research, private outputs).

    python -m src.weather.analysis --archive data/processed/demand.csv --out data/weather/analysis

Daily model fitted on the training years only and checked on a later holdout year:
    mean_d = level_year + weekday effects + b_heat * max(Tb_heat - T_d, 0) + b_cool * max(T_d - Tb_cool, 0)
T_d is the daily mean of a weighted regional temperature from the Open-Meteo archive
(reanalysis: fine for sensitivity, NOT a forecast input). Balance points Tb_heat <= Tb_cool
are chosen on the training years by grid search. Slopes are in source units per degree C;
the unit itself is UNCONFIRMED. Weightings compared: equal, Tbilisi only, and non-negative
least squares on training years. Population weights need verified Geostat figures, which
are not used here. No holiday list is applied (see src/calendar_ge.py, unverified).
"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from src.archive import load
from src.weather import openmeteo

ROOT = Path(__file__).resolve().parents[2]
HEAT_GRID = np.arange(10.0, 20.5, 0.5)
COOL_GRID = np.arange(16.0, 26.5, 0.5)


def degree_days(temp, base_heat=18.0, base_cool=22.0):
    """Heating and cooling degree values of a temperature series (same index)."""
    return pd.DataFrame({"hdd": (base_heat - temp).clip(lower=0), "cdd": (temp - base_cool).clip(lower=0)})


def daily_temperature(weather, weights):
    """weather: long table (time, region, temperature_2m). weights: {region: w}, normalised here."""
    total = sum(weights.values())
    wide = weather.pivot_table(index="time", columns="region", values="temperature_2m")
    national = sum(wide[r] * (w / total) for r, w in weights.items() if w)
    return national.groupby(national.index.normalize()).mean()


def daily_demand(frame):
    data = frame.copy()
    return data.groupby("source_date").source_value.mean()


def design(days, temp, base_heat, base_cool):
    """Regression matrix: year levels, weekday effects (Mon reference), HDD, CDD."""
    index = days.index
    years = pd.get_dummies(index.year, prefix="y").astype(float)
    weekdays = pd.get_dummies(index.day_of_week, prefix="wd").astype(float).drop(columns="wd_0", errors="ignore")
    dd = degree_days(temp.reindex(index), base_heat, base_cool)
    matrix = pd.concat([years.set_axis(index), weekdays.set_axis(index), dd], axis=1)
    return matrix


def fit(days, temp, base_heat, base_cool):
    x = design(days, temp, base_heat, base_cool)
    ok = x.notna().all(axis=1) & days.notna()
    coef, *_ = np.linalg.lstsq(x[ok].to_numpy(), days[ok].to_numpy(), rcond=None)
    fitted = x[ok].to_numpy() @ coef
    resid = days[ok].to_numpy() - fitted
    r2 = 1 - (resid ** 2).sum() / ((days[ok] - days[ok].mean()) ** 2).sum()
    return dict(zip(x.columns, coef)), r2


def predict(coef, days_index, temp, base_heat, base_cool, level):
    """Holdout prediction with the year level replaced by `level` (the last training year's)."""
    dd = degree_days(temp.reindex(days_index), base_heat, base_cool)
    weekday = np.array([coef.get(f"wd_{d}", 0.0) for d in days_index.day_of_week])
    return level + weekday + coef["hdd"] * dd.hdd.to_numpy() + coef["cdd"] * dd.cdd.to_numpy()


def search(days, temp):
    """Balance points with the best training R2 (heat <= cool)."""
    best = None
    for bh in HEAT_GRID:
        for bc in COOL_GRID:
            if bc < bh:
                continue
            coef, r2 = fit(days, temp, bh, bc)
            if best is None or r2 > best[2]:
                best = (bh, bc, r2, coef)
    return best


def nnls_weights(days, weather, regions, base_heat=16.0, base_cool=22.0):
    """Region weights >= 0 explaining weekday-adjusted daily demand by regional HDD and CDD,
    fitted on the given (training) days; normalised to sum 1."""
    from scipy.optimize import nnls
    wide = weather.pivot_table(index="time", columns="region", values="temperature_2m")
    daily = wide.groupby(wide.index.normalize()).mean().reindex(days.index)
    adjusted = days - days.groupby(days.index.day_of_week).transform("mean") - days.groupby(days.index.year).transform("mean")
    heat = (base_heat - daily[regions]).clip(lower=0)
    cool = (daily[regions] - base_cool).clip(lower=0)
    # demand rises with HDD and CDD: model adjusted = sum_r w_r * (a*HDD_r + c*CDD_r); split a, c by sign
    x = np.column_stack([heat.to_numpy(), cool.to_numpy()])
    ok = ~np.isnan(x).any(axis=1) & adjusted.notna().to_numpy()
    y = adjusted.to_numpy()[ok]
    coef, _ = nnls(x[ok], y - y.mean())
    k = len(regions)
    raw = coef[:k] / (coef[:k].sum() or 1) + coef[k:] / (coef[k:].sum() or 1)
    return {r: float(w) for r, w in zip(regions, raw / (raw.sum() or 1))}


def evaluate(days, weather, weights, train_years, test_year, errors=False):
    temp = daily_temperature(weather, weights)
    train = days[days.index.year.isin(train_years)]
    test = days[days.index.year == test_year]
    bh, bc, r2, coef = search(train, temp)
    level = coef[f"y_{max(train_years)}"]
    pred = predict(coef, test.index, temp, bh, bc, level)
    err = test.to_numpy() - pred
    return {"base_heat": float(bh), "base_cool": float(bc), "train_r2": float(r2),
            "heat_slope_per_degC": float(coef["hdd"]), "cool_slope_per_degC": float(coef["cdd"]),
            "holdout_year": test_year, "holdout_mae": float(np.nanmean(np.abs(err))),
            "holdout_bias": float(np.nanmean(-err)), "holdout_days": int(np.isfinite(err).sum()),
            **({"_errors": pd.Series(err, index=test.index)} if errors else {})}


def compare_weightings(days, weather, weightings, train_years, test_year):
    """Evaluate each weighting, then score all of them on the SAME holdout days: those where
    every weighting has a finite error (QA #11, P3: per-weighting MAE could drop different
    NaN days and compare different samples). The selection on this holdout is exploratory:
    the holdout year is used to choose, so it is not an independent validation of the choice."""
    results = {name: dict(evaluate(days, weather, w, train_years, test_year, errors=True), weights=w)
               for name, w in weightings.items()}
    frame = pd.DataFrame({name: r.pop("_errors") for name, r in results.items()})
    common = frame.dropna()
    for name, r in results.items():
        r["common_days"] = int(len(common))
        r["common_mae"] = float(common[name].abs().mean()) if len(common) else float("nan")
        r["common_bias"] = float((-common[name]).mean()) if len(common) else float("nan")
    scored = [k for k in results if np.isfinite(results[k]["common_mae"])]
    best = min(scored, key=lambda k: results[k]["common_mae"]) if scored else None
    summary = {"holdout_days_total": int(len(frame)), "common_days": int(len(common)),
               "selection": "exploratory (chosen on the holdout year itself; not independent validation)"}
    return results, best, summary


def yearly_slopes(days, temp, base_heat, base_cool):
    rows = {}
    for year in sorted(set(days.index.year)):
        part = days[days.index.year == year]
        coef, r2 = fit(part, temp, base_heat, base_cool)
        rows[year] = {"heat_slope": coef["hdd"], "cool_slope": coef["cdd"], "r2": r2}
    return pd.DataFrame(rows).T


def run(archive, out, first=2021, last=2025, cache=openmeteo.CACHE):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    start, end = openmeteo.years_range(first, last)
    regions = list(openmeteo.REGIONS)
    weather = openmeteo.frame(regions, start, end, "archive", cache=cache)
    days = daily_demand(load(archive))
    train_years, test_year = list(range(first, last)), last
    train_days = days[days.index.year.isin(train_years)]
    weightings = {"equal": {r: 1.0 for r in regions}, "tbilisi_only": {"tbilisi": 1.0},
                  "nnls_train": nnls_weights(train_days, weather, regions)}
    results, best, comparison = compare_weightings(days, weather, weightings, train_years, test_year)
    temp = daily_temperature(weather, weightings[best])
    slopes = yearly_slopes(days, temp, results[best]["base_heat"], results[best]["base_cool"])
    previous = openmeteo.frame(regions[:1], start, end, "previous_runs", lead_days=1, cache=cache)
    archive_cov = openmeteo.coverage(weather)
    forecast_cov = openmeteo.coverage(previous)
    report = {"status": "research; MW as stored (owner-specified unit), series composition UNCONFIRMED; reanalysis temperatures (not forecast inputs); "
                        "no holidays applied; " + openmeteo.ATTRIBUTION,
              "train_years": train_years, "holdout_year": test_year, "weightings": results, "best_by_common_holdout_mae": best,
              "comparison": comparison,
              "previous_day1_coverage_tbilisi": forecast_cov.round(4).to_dict(orient="index")}
    (out / "sensitivity.json").write_text(json.dumps(report, indent=2, default=float))
    slopes.to_csv(out / "yearly_slopes.csv")
    archive_cov.to_csv(out / "archive_coverage.csv")
    return report, slopes


def main(argv=None):
    parser = argparse.ArgumentParser(description="Temperature sensitivity of demand (research)")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/processed/demand.csv")
    parser.add_argument("--out", type=Path, default=ROOT / "data/weather/analysis")
    args = parser.parse_args(argv)
    report, _ = run(args.archive, args.out)
    print(json.dumps({k: report[k] for k in ("best_by_common_holdout_mae", "comparison", "train_years", "holdout_year")}))


if __name__ == "__main__":
    main()
