"""ACTUAL-weather association study (research only; Open-Meteo archive = reanalysis, i.e. weather as
it happened, NOT a forecast available at any cutoff). Results describe statistical association in
a linear model, not causal effects of a city's weather on demand, and must never be presented as
forecast skill.

    python -m src.weather.actual_study --archive demand.csv

Hourly load regressed on hour x weekday dummies, holidays and a linear trend, plus temperature
terms of one configuration (HDD 16.5 / CDD 19 degC, as in the tournament features), optionally
with temperature lags of 6, 12, 24, 48 and 72 hours. Fitted on 2021-2023, scored on 2024 (MAE,
RMSE in source units), overall and by season. Weighted temperatures use simplex weights fitted on
the training years only.
"""
import argparse
import json

import numpy as np
import pandas as pd

CITIES = ("tbilisi", "rustavi", "kutaisi", "batumi", "zugdidi")
LAGS = (6, 12, 24, 48, 72)
SEASONS = {"winter": (12, 1, 2), "spring": (3, 4, 5), "summer": (6, 7, 8), "autumn": (9, 10, 11)}


def load_archive_temps(folder="data/weather/archive"):
    out = {}
    for c in CITIES:
        p = json.load(open(f"{folder}/{c}_2021-01-01_2025-12-31_temperature_2m-relative_humidity_2m.json"))["hourly"]
        out[c] = pd.Series(p["temperature_2m"], index=pd.to_datetime(p["time"]), dtype=float)
    return pd.DataFrame(out)


def terms(t, tag):
    return {f"{tag}_t": t, f"{tag}_hdd": np.clip(16.5 - t, 0, None), f"{tag}_cdd": np.clip(t - 19.0, 0, None)}


def design(times, temps, config, lags=(), weights=None, holidays=()):
    d = pd.DatetimeIndex(times)
    x = pd.get_dummies(pd.Series(d.hour * 7 + d.day_of_week, index=d).astype(str), prefix="hw", dtype=float)
    x["hol"] = np.isin(d.normalize(), pd.DatetimeIndex(list(holidays))).astype(float)
    x["trend"] = (d - d[0]).days / 365.0
    t = temps.reindex(d)
    if config == "none":
        return x
    if config in CITIES:
        scalar = t[config]
        cols = terms(scalar, config)
    elif config == "mean5":
        scalar = t.mean(axis=1)
        cols = terms(scalar, "mean5")
    elif config == "separate5":
        scalar = t.mean(axis=1)
        cols = {k: v for c in CITIES for k, v in terms(t[c], c).items()}
    elif config == "terms5":
        scalar = t.mean(axis=1)
        cols = {"t": scalar, "hdd": np.clip(16.5 - t, 0, None).mean(axis=1), "cdd": np.clip(t - 19.0, 0, None).mean(axis=1)}
    elif config == "weighted5":
        scalar = t @ weights
        cols = terms(scalar, "w5")
    else:
        raise ValueError(config)
    for k, v in cols.items():
        x[k] = np.asarray(v, float)
    full = temps.mean(axis=1) if config not in CITIES else temps[config]
    if config == "weighted5":
        full = temps @ weights
    for lag in lags:
        x[f"t_lag{lag}"] = full.reindex(d - pd.Timedelta(hours=lag)).to_numpy()
    return x


def fit_score(x, y, train, test):
    ok = ~x.isna().any(axis=1).to_numpy() & ~np.isnan(y)
    a = np.c_[np.ones(len(x)), x.to_numpy(float)]
    b = np.linalg.lstsq(a[train & ok], y[train & ok], rcond=None)[0]
    e = a @ b - y
    return e, ok


def city_weights(times, temps, y, train, holidays):
    from scipy.optimize import minimize
    def sse(z):
        w = np.exp(z) / np.exp(z).sum()
        e, ok = fit_score(design(times, temps, "weighted5", (), w, holidays), y, train, train)
        return float((e[train & ok] ** 2).sum())
    z = minimize(sse, np.zeros(len(CITIES)), method="Nelder-Mead", options={"maxiter": 400}).x
    return np.exp(z) / np.exp(z).sum()


def study(series, temps, holidays=()):
    times = pd.DatetimeIndex(np.repeat(series.dates, 24)) + pd.to_timedelta(np.tile(np.arange(24), len(series.dates)), "h")
    keep = (times.year >= 2021) & (times.year <= 2024)
    times, y = times[keep], series.values[keep].astype(float)
    train, test = (times.year <= 2023), (times.year == 2024)
    w = city_weights(times, temps, y, train, holidays)
    rows = {}
    configs = ["none", "tbilisi", "rustavi", "mean5", "separate5", "terms5", "weighted5"]
    for cfg in configs:
        for lags in ((), LAGS):
            e, ok = fit_score(design(times, temps, cfg, lags, w, holidays), y, train, test)
            m = test & ok
            res = {"n": int(m.sum()), "mae": float(np.abs(e[m]).mean()), "rmse": float(np.sqrt((e[m] ** 2).mean()))}
            for s, months in SEASONS.items():
                ms = m & np.isin(times.month, months)
                res[f"mae_{s}"] = float(np.abs(e[ms]).mean())
            rows[f"{cfg}{'+lags' if lags else ''}"] = res
    # marginal value of each single lag on top of mean5
    single = {}
    for lag in LAGS:
        e, ok = fit_score(design(times, temps, "mean5", (lag,), w, holidays), y, train, test)
        single[lag] = float(np.abs(e[test & ok]).mean())
    return {"label": "ACTUAL weather (reanalysis archive): association study, not forecast skill, not causal",
            "train": "2021-2023", "test": "2024", "weights_weighted5": dict(zip(CITIES, np.round(w, 3).tolist())),
            "configs": rows, "single_lag_mae_on_mean5": single}


def main(argv=None):
    from src.calendar_ge import holiday_dates
    from src.forecast.data import from_archive
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--archive", required=True)
    a = p.parse_args(argv)
    print(json.dumps(study(from_archive(a.archive), load_archive_temps(), holiday_dates()), indent=1))


if __name__ == "__main__":
    main()


def summer_study(series, temps, holidays=()):
    """Why temperature hurt summer 2024 in the linear study (ACTUAL weather, research only).
    Variants of the temperature term for the 5-city mean; every tuned choice (HDD/CDD thresholds,
    spline knots count) is selected on fit 2021-2022 / validate 2023, then refitted on 2021-2023 and
    scored once on 2024. Nothing is tuned on 2024."""
    times = pd.DatetimeIndex(np.repeat(series.dates, 24)) + pd.to_timedelta(np.tile(np.arange(24), len(series.dates)), "h")
    keep = (times.year >= 2021) & (times.year <= 2024)
    times, y = times[keep], series.values[keep].astype(float)
    base = design(times, temps, "none", (), None, holidays)
    t = temps.mean(axis=1).reindex(times).to_numpy()
    summer = np.isin(times.month, (6, 7, 8)).astype(float)
    hour = times.hour.to_numpy()

    def variant(kind, p):
        x = base.copy()
        if kind == "degree":
            h, c = p
            x["hdd"], x["cdd"] = np.clip(h - t, 0, None), np.clip(t - c, 0, None)
        elif kind == "season_x":                      # degree days interacted with summer and hour block
            h, c = p
            x["hdd"], x["cdd"] = np.clip(h - t, 0, None), np.clip(t - c, 0, None)
            x["cdd_summer"] = x["cdd"] * summer
            for b in range(4):
                x[f"cdd_h{b}"] = x["cdd"] * (hour // 6 == b)
        elif kind == "spline":                        # piecewise-linear spline with p knots at train quantiles
            knots = np.nanquantile(t[times.year <= 2022], np.linspace(0, 1, p + 2)[1:-1])
            x["t"] = t
            for j, k in enumerate(knots):
                x[f"s{j}"] = np.clip(t - k, 0, None)
        return x

    grids = {"degree": [(h, c) for h in (14, 15.5, 16.5, 18) for c in (16, 18, 19, 20, 22, 24)],
             "season_x": [(h, c) for h in (15.5, 16.5, 18) for c in (16, 18, 20, 22)],
             "spline": [3, 5, 8, 12]}
    fit_tr, val = times.year <= 2022, times.year == 2023
    full_tr, test = times.year <= 2023, times.year == 2024
    out = {}
    e0, ok0 = fit_score(base, y, full_tr, test)
    def scores(e, ok):
        m = test & ok
        r = {"mae": float(np.abs(e[m]).mean()), "rmse": float(np.sqrt((e[m] ** 2).mean()))}
        for s, months in SEASONS.items():
            r[f"mae_{s}"] = float(np.abs(e[m & np.isin(times.month, months)]).mean())
        return r
    out["no_weather"] = scores(e0, ok0)
    fixed, okf = fit_score(variant("degree", (16.5, 19.0)), y, full_tr, test)
    out["degree_fixed_16.5_19"] = scores(fixed, okf)
    for kind, grid in grids.items():
        best = min(grid, key=lambda p: (lambda e, ok: np.abs(e[val & ok]).mean())(*fit_score(variant(kind, p), y, fit_tr, val)))
        e, ok = fit_score(variant(kind, best), y, full_tr, test)
        out[f"{kind}_tuned"] = dict(scores(e, ok), chosen=best)
    yr = {int(yy): float(y[(times.year == yy) & np.isin(times.month, (6, 7, 8))].mean()) for yy in (2021, 2022, 2023, 2024)}
    tt = {int(yy): float(np.nanmean(t[(times.year == yy) & np.isin(times.month, (6, 7, 8))])) for yy in (2021, 2022, 2023, 2024)}
    return {"label": "ACTUAL weather, research only, not causal", "variants": out,
            "summer_mean_load_by_year": yr, "summer_mean_temp_by_year": tt}
