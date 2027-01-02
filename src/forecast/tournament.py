"""Historical forecast tournament with common information cutoffs (research, private outputs).

    python -m src.forecast.tournament --archive data/processed/demand.csv --period validation
    python -m src.forecast.tournament --archive ... --period test        # run once, configuration frozen

HISTORICAL BACKTEST, not a record of forecasts issued in real time: actuals are assumed
available `latency` hours after the hour (default 0, as in Issue #6's experiment), and
weather inputs come from Open-Meteo `previous_runs` vintages (approximate run times).
Periods are defined by TARGET time: validation = targets in 2024, test = targets in 2025.
Hyperparameters are fixed in code before any run; nothing is tuned on either period.

Horizons (hour labels are source labels; interval convention UNCONFIRMED):
- rolling24: cutoff every hour, targets the next 24 hours;
- day_ahead: cutoff at hour label DA_CUTOFF_LABEL of D-1 (minus latency), targets the 24 hours of D;
  default 17 = the last hour ending at the owner-confirmed D-1 17:00 decision time (12 = the
  earlier, stricter design, kept for the sensitivity comparison);
- d7: cutoff at the end of D-1, targets D .. D+6 hourly;
- d30: cutoff at the end of D-1 every 7th day, targets the next 30 days hourly;
- m12: monthly sums of source values (unit UNCONFIRMED), cutoff at a month end, months 1-12 ahead.
Metrics: MAE, RMSE, WAPE, bias (forecast - actual), and per target day the daily peak
magnitude error and the peak timing error (hours between the hour labels of the maxima).
"""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import time
import warnings

import numpy as np
import pandas as pd

from src.forecast import models as M
from src.forecast.data import from_archive

ROOT = Path(__file__).resolve().parents[2]
PERIODS = {"validation": ("2024-01-01", "2024-12-31"), "test": ("2025-01-01", "2025-12-31"),
           # additional independent historical test: never used for training choices, model or
           # setting selection; models and parameters stay exactly as frozen for 2025
           "test2026": ("2026-01-01", "2026-12-10")}  # owner/CENTRAL decision: final 2026 workbook
# Blackout treatments (src/events.py): A all actuals; B flagged hours excluded as training targets;
# C flagged training targets down-weighted; D research series with ESTIMATED normal values for
# flagged hours (features and training targets). Evaluation is always against the actual values.
TREATMENTS = ("A", "B", "C", "D")
DOWN_WEIGHT = 0.1
MIN_HISTORY = 5 * 168  # positions before the first usable cutoff
STATUS = ("HISTORICAL BACKTEST (simulated cutoffs; actuals assumed available after `latency` hours); "
          "unit UNCONFIRMED; hour labels are source labels (interval convention UNCONFIRMED)")


@dataclass
class Horizon:
    name: str
    eval_stride: int = 1      # origins (rolling24) or days (others) between evaluated cutoffs
    train_stride: int = 1
    refit_days: int = 30      # direct models are refitted this often (expanding window)
    models: tuple = ()


HORIZONS = {
    "rolling24": Horizon("rolling24", eval_stride=1, train_stride=6, refit_days=91,
                         models=("daily_naive", "weekly_naive", "naive_blend", "ridge", "lightgbm", "xgboost", "catboost",
                                 "ridge_weather", "lightgbm_weather", "xgboost_weather", "catboost_weather")),
    "day_ahead": Horizon("day_ahead", refit_days=30,
                         models=("daily_naive", "weekly_naive", "naive_blend", "ridge", "lightgbm", "xgboost", "catboost",
                                 "ridge_weather", "lightgbm_weather", "xgboost_weather", "catboost_weather",
                                 "elasticnet", "elasticnet_weather",
                                 "ets", "sarima", "sarimax_weather", "prophet", "lstm", "gru")),
    "d7": Horizon("d7", refit_days=91, models=("daily_naive", "weekly_naive", "naive_blend", "ridge", "lightgbm",
                                               "xgboost", "catboost", "ets", "sarima", "prophet")),
    "d30": Horizon("d30", eval_stride=7, train_stride=7, refit_days=91,
                   models=("daily_naive", "weekly_naive", "naive_blend", "ridge", "lightgbm", "ets", "sarima", "prophet")),
}


DA_CUTOFF_LABEL = 17   # hour label h = interval (h-1):00-h:00 Tbilisi; label 17 ends at 17:00 (owner decision)


def plan(series, horizon, first_target_day, last_target_day, latency=0, stride=1, da_label=None):
    """Arrays (cutoffs, targets) for every evaluated origin whose targets fall in the day range."""
    lo, hi = series.position(first_target_day, 1), series.position(last_target_day, 24)
    cut, tgt = [], []
    if horizon == "rolling24":
        for c in range(max(lo - 24, MIN_HISTORY), hi, stride):
            t = np.arange(c + 1 + latency, c + 25 + latency)
            keep = (t >= lo) & (t <= hi)
            cut.append(np.full(keep.sum(), c)), tgt.append(t[keep])
    else:
        span = {"day_ahead": 1, "d7": 7, "d30": 30}[horizon]
        start_day = series.dates.get_loc(pd.Timestamp(first_target_day)) - (span - 1)
        end_day = series.dates.get_loc(pd.Timestamp(last_target_day))
        for d in range(max(start_day, 1), end_day + 1, stride):
            label = (da_label or DA_CUTOFF_LABEL) if horizon == "day_ahead" else 24
            c = (d - 1) * 24 + (label - 1) - latency
            if c < MIN_HISTORY:
                continue
            t = np.arange(d * 24, min((d + span) * 24, series.n))
            keep = (t >= lo) & (t <= hi)
            cut.append(np.full(keep.sum(), c)), tgt.append(t[keep])
    if not cut:
        return np.array([], int), np.array([], int)
    return np.concatenate(cut).astype(int), np.concatenate(tgt).astype(int)


def make_model(name):
    if name in ("lstm", "gru"):
        from src.forecast import rnn                 # optional torch; ImportError = "not run"
        return {"lstm": rnn.LSTM, "gru": rnn.GRU}[name]()
    weather = name.endswith("_weather")
    cls = M.HOURLY[name.removesuffix("_weather")]
    if not issubclass(cls, M._Direct):
        return cls()                     # daily models: SARIMAXTemp reads the weather array itself
    return cls(weather=weather)


def run_model(series, horizon, name, cutoffs, targets, latency=0, weather=None, treatment="A", flags=None):
    """Forecasts for all (cutoff, target) pairs; direct models are refitted every refit_days
    on pairs whose targets are at or before the first cutoff of each block.
    treatment B/C use `flags` (bool per position) only for training targets at or before the refit
    cutoff, i.e. events that had already happened; D expects `series` to be the research series."""
    model = make_model(name)
    if not model.needs_fit:
        return model.predict(series, cutoffs, targets, weather)
    out = np.full(len(targets), np.nan)
    block = HORIZONS[horizon].refit_days * 24
    order = np.unique(cutoffs)
    start = order[0]
    while start <= order[-1]:
        in_block = (cutoffs >= start) & (cutoffs < start + block)
        if in_block.any():
            first_cut = cutoffs[in_block].min()
            last_train_day = series.dates[first_cut // 24]
            tc, tt = plan(series, horizon, series.dates[MIN_HISTORY // 24 + 7], last_train_day, latency,
                          HORIZONS[horizon].train_stride)
            keep = tt <= first_cut  # only targets known at the refit cutoff
            weights = None
            if flags is not None and treatment == "B":
                keep &= ~flags[tt]
            elif flags is not None and treatment == "C":
                weights = np.where(flags[tt[keep]], DOWN_WEIGHT, 1.0)
            extra = {"weights": weights} if weights is not None else {}
            model.fit(series, tc[keep], tt[keep], weather, **extra)
            out[in_block] = model.predict(series, cutoffs[in_block], targets[in_block], weather)
        start += block
    return out


PEAK_WINDOW = 24  # hours in a peak window: a calendar day, or one rolling origin's 24 targets


def metrics(actual, forecast, cutoffs=None, targets=None, peak_by="day"):
    """Point metrics plus peak metrics. peak_by="day": per (origin, calendar day) with all 24
    labels forecast (fixed horizons). peak_by="origin": per rolling origin over its own 24 targets,
    whatever calendar days they span (QA #13: day grouping dropped every non-aligned rolling
    window). peak_windows / peak_windows_total / peak_coverage report how many were scored."""
    ok = ~np.isnan(forecast)
    a, f = actual[ok], forecast[ok]
    err = f - a
    result = {"n": int(ok.sum()), "coverage": float(ok.mean()) if len(ok) else 0.0,
              "mae": float(np.abs(err).mean()), "rmse": float(np.sqrt((err ** 2).mean())),
              "wape_pct": float(np.abs(err).sum() / np.abs(a).sum() * 100), "bias": float(err.mean())}
    if cutoffs is None:
        return result
    if peak_by == "origin":
        keys_all = [cutoffs]
        frame = pd.DataFrame({"c": cutoffs[ok], "pos": targets[ok], "a": a, "f": f})
        group = ["c"]
    elif peak_by == "day":
        keys_all = [cutoffs, targets // 24]
        frame = pd.DataFrame({"c": cutoffs[ok], "day": targets[ok] // 24, "pos": targets[ok] % 24, "a": a, "f": f})
        group = ["c", "day"]
    else:
        raise ValueError(f"peak_by must be 'day' or 'origin', not {peak_by!r}")
    total = int(len(pd.DataFrame(dict(zip(group, keys_all))).drop_duplicates()))
    full = frame[frame.groupby(group).pos.transform("size") == PEAK_WINDOW]
    result.update(peak_windows=0, peak_windows_total=total, peak_coverage=0.0)
    if len(full):
        g = full.groupby(group)
        peak_a, peak_f = g.a.max(), g.f.max()
        idx_a = full.loc[g.a.idxmax(), "pos"].to_numpy()
        idx_f = full.loc[g.f.idxmax(), "pos"].to_numpy()
        result.update(peak_mae=float((peak_f - peak_a).abs().mean()), peak_bias=float((peak_f - peak_a).mean()),
                      peak_timing_mae_hours=float(np.abs(idx_f - idx_a).mean()), days=int(len(peak_a)),
                      peak_windows=int(len(peak_a)), peak_coverage=float(len(peak_a) / total) if total else 0.0)
    return result


def interval_table(actual, forecast, targets, levels=(0.8, 0.95)):
    """Empirical residual quantiles per target hour label (calibration on one period)."""
    resid = pd.Series(actual - forecast).dropna()
    hours = pd.Series(targets % 24)[resid.index]
    table = {}
    for level in levels:
        lo, hi = (1 - level) / 2, 1 - (1 - level) / 2
        q = resid.groupby(hours.to_numpy()).quantile([lo, hi]).unstack()
        table[level] = q.rename(columns={lo: "lo", hi: "hi"})
    return table


def interval_coverage(table, actual, forecast, targets):
    out = {}
    hours = targets % 24
    for level, q in table.items():
        lo = forecast + q["lo"].reindex(hours).to_numpy()
        hi = forecast + q["hi"].reindex(hours).to_numpy()
        ok = ~np.isnan(forecast)
        inside = (actual[ok] >= lo[ok]) & (actual[ok] <= hi[ok])
        out[str(level)] = {"coverage": float(inside.mean()), "mean_width": float((hi - lo)[ok].mean())}
    return out


# ---------- monthly (m12) ----------

def monthly_totals(series):
    """Monthly sums of complete months only: a month the archive does not cover in full (e.g.
    October 2026, published to the 21st) is dropped, never compared as if it were whole."""
    frame = pd.DataFrame({"date": np.repeat(series.dates, 24), "v": series.values})
    month = frame.date.dt.to_period("M")
    sums, hours = frame.groupby(month).v.sum(), frame.groupby(month).v.size()
    complete = hours == hours.index.days_in_month * 24
    return sums[complete]


def monthly_forecast(name, history, steps):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if name == "seasonal_naive":
            return np.array([history.iloc[-12 + (k % 12)] for k in range(steps)])
        if name == "ets":
            from statsmodels.tsa.holtwinters import ExponentialSmoothing
            return ExponentialSmoothing(history.to_numpy(), trend="add", damped_trend=True, seasonal="mul",
                                        seasonal_periods=12).fit().forecast(steps)
        if name == "sarima":
            from statsmodels.tsa.statespace.sarimax import SARIMAX
            return SARIMAX(history.to_numpy(), order=(0, 1, 1), seasonal_order=(0, 1, 1, 12)).fit(disp=False).forecast(steps)
        if name == "prophet":
            import logging
            from prophet import Prophet
            logging.getLogger("cmdstanpy").setLevel(logging.ERROR)
            m = Prophet(yearly_seasonality=True, weekly_seasonality=False, daily_seasonality=False)
            m.fit(pd.DataFrame({"ds": history.index.to_timestamp(), "y": history.to_numpy()}))
            future = pd.DataFrame({"ds": pd.period_range(history.index[-1] + 1, periods=steps, freq="M").to_timestamp()})
            return m.predict(future).yhat.to_numpy()
    raise KeyError(name)


def run_monthly(series, period, names=("seasonal_naive", "ets", "sarima", "prophet")):
    totals = monthly_totals(series)
    first, last = (pd.Period(p, "M") for p in PERIODS[period])
    results = {}
    for name in names:
        started = time.process_time()
        rows = []
        try:
            for origin in totals.index:
                if origin >= last or origin < totals.index[0] + 24:
                    continue
                history = totals[:origin]
                steps = 12
                fc = monthly_forecast(name, history, steps)
                for k in range(steps):
                    target = origin + 1 + k
                    if first <= target <= last and target in totals.index:
                        rows.append((k + 1, totals[target], fc[k]))
        except ImportError as exc:
            results[name] = {"status": f"not run: {exc}"}
            continue
        frame = pd.DataFrame(rows, columns=["lead", "a", "f"])
        result = metrics(frame.a.to_numpy(), frame.f.to_numpy())
        result["by_lead_mae"] = frame.assign(e=(frame.f - frame.a).abs()).groupby("lead").e.mean().round(1).to_dict()
        result["cpu_seconds"] = round(time.process_time() - started, 2)
        results[name] = result
    return results


# ---------- weather vintage ----------

def weather_vintage(series, lead_days=2, region="tbilisi"):
    """Temperature per position from Open-Meteo previous_runs (forecast `lead_days` days before),
    averaged over the two clock hours around each hour label. BOTH endpoints are required: if either
    is missing (including a failed-chunk boundary) the value is NaN, never the other endpoint alone.
    Open-Meteo previous_runs run times are approximate: NOT proven pre-cutoff vintages."""
    from src.weather import openmeteo
    start, end = series.dates[0].date(), series.dates[-1].date()
    table = openmeteo.frame([region], start, end, "previous_runs", lead_days=lead_days)
    for f in table.attrs.get("failed_chunks", []):
        print(f"weather chunk missing (left NaN, not filled): {f[0]} {f[1]}..{f[2]}: {f[3]}")
    hourly = table.set_index("time").temperature_2m
    clock = pd.DatetimeIndex(np.repeat(series.dates, 24)) + pd.to_timedelta(np.tile(np.arange(24), len(series.dates)), "h")
    before = hourly.reindex(clock).to_numpy()
    after = hourly.reindex(clock + pd.Timedelta(hours=1)).to_numpy()
    return (before + after) / 2.0                  # NaN if either endpoint is NaN


CITIES = ("tbilisi", "rustavi", "kutaisi", "batumi", "zugdidi")
WEATHER_CONFIGS = ("tbilisi", "rustavi", "mean5", "separate5", "terms5", "weighted5")


MIN_WEIGHT_DAYS = 365


def fit_city_weights(series, temps, before_day):
    """Simplex weights of the city temperatures, fitted ONLY on days before `before_day` (the first
    scored day): minimise the squared error of a daily-mean-load regression on weekday dummies,
    trend and HDD/CDD (16.5 / 19 degC, as in the features) of the weighted temperature."""
    from scipy.optimize import minimize
    # Frozen on complete days strictly before D-1 of the first scored day D: no actual of D-1
    # (whose hours after the 17:00 / latency cutoff are not known at the first decision) is used.
    before_day = before_day - 1
    days = np.arange(before_day)
    load = series.values[: before_day * 24].reshape(-1, 24).mean(axis=1)      # NaN if any hour missing
    t = temps[: before_day * 24].reshape(before_day, 24, -1).mean(axis=1)
    ok = ~np.isnan(t).any(axis=1) & ~np.isnan(load)
    if ok.sum() < MIN_WEIGHT_DAYS:
        raise ValueError(f"weighted5: only {int(ok.sum())} complete load+weather days before the period "
                         f"(need {MIN_WEIGHT_DAYS}); not fitted")
    wd = np.eye(7)[series.dates[:before_day].day_of_week.to_numpy()]
    base = np.c_[wd, days / 365.0][ok]
    y, t = load[ok], t[ok]

    def sse(z):
        w = np.exp(z) / np.exp(z).sum()
        tw = t @ w
        x = np.c_[base, np.clip(16.5 - tw, 0, None), np.clip(tw - 19.0, 0, None)]
        b = np.linalg.lstsq(x, y, rcond=None)[0]
        return float(((x @ b - y) ** 2).sum())
    z = minimize(sse, np.zeros(t.shape[1]), method="Nelder-Mead", options={"maxiter": 2000, "xatol": 1e-4}).x
    return np.exp(z) / np.exp(z).sum()


def weather_config(series, config, first_scored_day, lags=(), lead_days=2):
    """Weather inputs for one configuration, from Open-Meteo previous_runs day-`lead_days`
    forecasts per city (issued before the D-1 cutoff; run times approximate, NOT proven vintages).
    Missing hours stay NaN (those pairs are then not forecast by weather models)."""
    from src.forecast.data import Weather
    if config in ("tbilisi", "rustavi"):
        return Weather(weather_vintage(series, lead_days, config), [config], lags=lags), None
    temps = np.column_stack([weather_vintage(series, lead_days, c) for c in CITIES])
    if config == "mean5":
        return Weather(temps.mean(axis=1), ["mean5"], lags=lags), None
    if config == "separate5":
        return Weather(temps, list(CITIES), lags=lags), None
    if config == "terms5":
        terms = np.c_[temps.mean(axis=1), np.clip(16.5 - temps, 0, None).mean(axis=1),
                      np.clip(temps - 19.0, 0, None).mean(axis=1)]
        return Weather(terms, ["temp", "hdd", "cdd"], kind="terms", lags=lags), None
    if config == "weighted5":
        w = fit_city_weights(series, temps, first_scored_day)
        return Weather(temps @ w, ["weighted5"], lags=lags), dict(zip(CITIES, np.round(w, 3).tolist()))
    raise ValueError(f"unknown weather config {config!r}; one of {WEATHER_CONFIGS}")


def ensembles(forecasts, validation_mae=None):
    """Equal mean of the direct ML models, and of all non-naive models present."""
    out = {}
    ml = [forecasts[k] for k in ("ridge", "lightgbm", "xgboost", "catboost") if k in forecasts]
    if len(ml) >= 2:
        out["ensemble_ml_mean"] = np.nanmean(np.vstack(ml), axis=0)
    stat = [forecasts[k] for k in ("ets", "sarima", "prophet") if k in forecasts]
    if ml and stat:
        out["ensemble_all_mean"] = np.nanmean(np.vstack(ml + stat), axis=0)
    return out


def run(archive, period, horizons=None, latency=1, out=None, use_weather=True, only=None,
        weather_cfg="tbilisi", lags=()):
    series = from_archive(archive)
    first, last = PERIODS[period]
    weather, city_weights = None, None
    if use_weather:
        try:
            weather, city_weights = weather_config(series, weather_cfg, series.position(first, 1) // 24, lags)
        except Exception as exc:  # network or cache problem: weather models are then not run
            print(f"weather unavailable: {exc}")
    report = {"status": STATUS, "period": period, "target_range": [first, last], "latency_hours": latency,
              "day_ahead_cutoff_label": DA_CUTOFF_LABEL, "weather_config": weather_cfg if use_weather else "none",
              "temperature_lags_h": list(lags),
              "city_weights": city_weights,
              "weather": f"Open-Meteo previous_runs day 2 ({weather_cfg}), mean of the two clock hours around each label; "
                         "run times approximate, not proven pre-cutoff vintages"
                         if weather is not None else "not used", "horizons": {}}
    store = {}
    for hname in horizons or HORIZONS:
        h = HORIZONS[hname]
        cutoffs, targets = plan(series, hname, first, last, latency, h.eval_stride)
        actual = series.values[targets]
        peak_by = "origin" if hname == "rolling24" else "day"
        forecasts, results = {}, {}
        for name in h.models:
            if only and name not in only:
                continue
            if name.endswith("_weather") and weather is None:
                results[name] = {"status": "not run: no weather vintage"}
                continue
            started, wall = time.process_time(), time.time()
            try:
                fc = run_model(series, hname, name, cutoffs, targets, latency, weather)
            except ImportError as exc:
                results[name] = {"status": f"not run: {exc}"}
                continue
            forecasts[name] = fc
            results[name] = dict(metrics(actual, fc, cutoffs, targets, peak_by), cpu_seconds=round(time.process_time() - started, 1),
                                 wall_seconds=round(time.time() - wall, 1))
            print(f"{period} {hname} {name}: MAE {results[name]['mae']:.1f} ({results[name]['cpu_seconds']} s CPU)", flush=True)
        for name, fc in ensembles(forecasts).items():
            forecasts[name] = fc
            results[name] = metrics(actual, fc, cutoffs, targets, peak_by)
        if forecasts:  # fair comparison: the pairs every model forecast
            common = ~np.isnan(np.vstack(list(forecasts.values()))).any(axis=0)
            for name, fc in forecasts.items():
                masked = np.where(common, fc, np.nan)
                results[name]["common_pairs"] = {k: v for k, v in metrics(actual, masked, cutoffs, targets, peak_by).items()
                                                 if k in ("n", "mae", "rmse", "wape_pct", "bias", "peak_mae",
                                                          "peak_timing_mae_hours", "peak_windows", "peak_coverage")}
        report["horizons"][hname] = {"pairs": int(len(targets)), "origins": int(len(np.unique(cutoffs))),
                                     "peak_by": peak_by, "models": results}
        store[hname] = (cutoffs, targets, actual, forecasts)
    if not only or "monthly" in only:
        report["horizons"]["m12"] = {"models": run_monthly(series, period)}
    if out:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        (out / f"tournament_{period}.json").write_text(json.dumps(report, indent=2))
        for hname, (c, t, a, fcs) in store.items():
            frame = pd.DataFrame({"cutoff": c, "target": t, "actual": a, **fcs})
            frame.to_csv(out / f"forecasts_{period}_{hname}.csv.gz", index=False)
    return report, store


def calibrate_intervals(folder, horizons=("rolling24", "day_ahead", "d7", "d30"), levels=(0.8, 0.95)):
    """Residual-quantile intervals per hour label, calibrated on the validation forecasts and
    scored on the test forecasts (both written by run). Writes intervals.json."""
    folder = Path(folder)
    report = {}
    for h in horizons:
        val, test = (folder / f"forecasts_{p}_{h}.csv.gz" for p in ("validation", "test"))
        if not (val.exists() and test.exists()):
            continue
        v, t = pd.read_csv(val), pd.read_csv(test)
        report[h] = {}
        for name in [c for c in v.columns if c not in ("cutoff", "target", "actual") and c in t.columns]:
            table = interval_table(v.actual.to_numpy(), v[name].to_numpy(), v.target.to_numpy(), levels)
            report[h][name] = {
                "validation": interval_coverage(table, v.actual.to_numpy(), v[name].to_numpy(), v.target.to_numpy()),
                "test": interval_coverage(table, t.actual.to_numpy(), t[name].to_numpy(), t.target.to_numpy())}
    (folder / "intervals.json").write_text(json.dumps(report, indent=2))
    return report


def main(argv=None):
    global DA_CUTOFF_LABEL
    parser = argparse.ArgumentParser(description="Historical forecast tournament (research)")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/processed/demand.csv")
    parser.add_argument("--period", choices=list(PERIODS), default="validation")
    parser.add_argument("--horizons", nargs="*", choices=list(HORIZONS))
    parser.add_argument("--latency", type=int, default=1,
                        help="hours before an actual hour is usable (owner decision 2027-01-02: 1 = main "
                             "protocol; 0 = optimistic, 2 = conservative scenario)")
    parser.add_argument("--no-weather", action="store_true")
    parser.add_argument("--weather-config", default="tbilisi", choices=WEATHER_CONFIGS)
    parser.add_argument("--temp-lags", type=int, nargs="*", default=[], help="e.g. 6 12 24 48 72")
    parser.add_argument("--da-cutoff-label", type=int, default=17, choices=range(1, 25),
                        help="D-1 hour label of the Day-Ahead cutoff (17: owner decision D-1 17:00; 12: earlier design)")
    parser.add_argument("--out", type=Path, default=ROOT / "data/forecasts/tournament")
    parser.add_argument("--intervals", action="store_true",
                        help="only calibrate intervals on validation forecasts and score them on test forecasts in --out")
    args = parser.parse_args(argv)
    if args.intervals:
        print(json.dumps(calibrate_intervals(args.out), indent=1)[:2000])
        return
    DA_CUTOFF_LABEL = args.da_cutoff_label
    run(args.archive, args.period, args.horizons, args.latency, args.out, not args.no_weather,
        weather_cfg=args.weather_config, lags=tuple(args.temp_lags))


if __name__ == "__main__":
    main()
