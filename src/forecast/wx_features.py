"""Hourly demand features with weather (Issue #55, stage 2). Research only: no model, champion,
live forecast or database uses this module yet.

Inputs are plain pandas objects on an hourly Asia/Tbilisi index:
- `demand`: Series of the GSE published consumption, values untouched;
- `temps`: DataFrame, one column per city (tbilisi, rustavi, kutaisi, batumi, zugdidi), deg C.

Weather provenance is carried in `frame.attrs["weather_source"]`:
- "actual_archive": observed-like reanalysis. EXPLANATORY RESEARCH ONLY. It was not
  available at forecast time and must never build a day-ahead / issued-forecast result;
  `require_issued()` enforces this.
- "issued_vintage": forecasts received before the cutoff (src/weather/ecmwf.py).

Fold boundary: city weights and the HDH/CDH thresholds are learned by `fit_weather_params()`
from rows strictly before `fit_end` only (train for fitting, a later validation slice for
choosing thresholds). Rows at or after `fit_end` are never read during fitting.

Demand lags and rolling statistics only look backward (the rolling window ends at t-1).
Which lags a horizon may use is decided by `lags_for_horizon()`: a lag shorter than the
horizon is not known at issue time.
"""
import numpy as np
import pandas as pd

from src.calendar_ge import holiday_dates

CITIES = ("tbilisi", "rustavi", "kutaisi", "batumi", "zugdidi")
SOURCES = ("actual_archive", "issued_vintage")
HEAT_GRID = tuple(np.arange(12.0, 20.5, 1.0))
COOL_GRID = tuple(np.arange(18.0, 26.5, 1.0))
DEMAND_LAGS = (1, 2, 24)
ROLL_WINDOWS = (6, 24)
TEMP_MEANS = (24, 48, 72)
SEASONS = {12: "winter", 1: "winter", 2: "winter", 3: "spring", 4: "spring", 5: "spring",
           6: "summer", 7: "summer", 8: "summer", 9: "autumn", 10: "autumn", 11: "autumn"}


def tag(frame, source):
    if source not in SOURCES:
        raise ValueError(f"weather_source must be one of {SOURCES}")
    frame.attrs["weather_source"] = source
    return frame


def require_issued(frame):
    """Guard for day-ahead / issued-forecast evaluation: actual weather is refused."""
    if frame.attrs.get("weather_source") != "issued_vintage":
        raise ValueError("issued-forecast evaluation needs weather_source='issued_vintage'; "
                         "actual-weather features are explanatory research only")
    return frame


def _hourly(index):
    if not isinstance(index, pd.DatetimeIndex) or index.has_duplicates or not index.is_monotonic_increasing:
        raise ValueError("expected a sorted, unique DatetimeIndex")
    if len(index) > 1 and (index[1:] - index[:-1] != pd.Timedelta(hours=1)).any():
        raise ValueError("expected consecutive hourly steps (reindex gaps to NaN first)")


def city_temperatures(temps):
    missing = [c for c in CITIES if c not in temps]
    if missing:
        raise ValueError(f"missing cities: {missing}")
    _hourly(temps.index)
    return temps[list(CITIES)].add_prefix("t_")


def weighted_temperature(temps, weights):
    w = pd.Series(weights, dtype=float).reindex(list(CITIES)).fillna(0.0)
    if (w < 0).any() or not np.isclose(w.sum(), 1.0):
        raise ValueError("weights must be non-negative and sum to 1")
    return temps[list(CITIES)].mul(w, axis=1).sum(axis=1, min_count=len(CITIES))


def degree_hours(temp, heat_base, cool_base):
    return pd.DataFrame({"hdh": (heat_base - temp).clip(lower=0), "cdh": (temp - cool_base).clip(lower=0)})


def _daily_design(demand, temp, heat_base, cool_base):
    day = demand.index.normalize()
    d = demand.groupby(day).mean()
    dh = degree_hours(temp, heat_base, cool_base).groupby(day).mean()
    x = pd.DataFrame({"hdd": dh.hdh, "cdd": dh.cdh}, index=d.index)
    dow = pd.get_dummies(d.index.dayofweek, prefix="dow", drop_first=True).set_index(d.index).astype(float)
    x = pd.concat([pd.Series(1.0, index=d.index, name="const"), x, dow], axis=1)
    ok = x.notna().all(axis=1) & d.notna()
    return x[ok], d[ok]


def _lsq(x, y):
    coef, *_ = np.linalg.lstsq(x.to_numpy(), y.to_numpy(), rcond=None)
    return coef


def _weights(demand, temps, heat_base, cool_base):
    from scipy.optimize import nnls
    day = demand.index.normalize()
    d = demand.groupby(day).mean()
    adj = d - d.groupby(d.index.dayofweek).transform("mean")
    cols = []
    for c in CITIES:
        dh = degree_hours(temps[c], heat_base, cool_base).groupby(day).mean()
        cols += [dh.hdh.rename(f"h_{c}"), dh.cdh.rename(f"c_{c}")]
    x = pd.concat(cols, axis=1).reindex(d.index)
    ok = x.notna().all(axis=1) & adj.notna()
    coef, _ = nnls(x[ok].to_numpy(), (adj[ok] - adj[ok].mean()).to_numpy())
    raw = np.array([coef[2 * i] + coef[2 * i + 1] for i in range(len(CITIES))])
    if raw.sum() <= 0:
        return {c: 1.0 / len(CITIES) for c in CITIES}
    return {c: float(v) for c, v in zip(CITIES, raw / raw.sum())}


def fit_weather_params(demand, temps, fit_end, validation_days=60):
    """Learn city weights and HDH/CDH thresholds from rows strictly before `fit_end`.

    The last `validation_days` before `fit_end` are the validation slice. Weights and degree
    regressions are fitted on the earlier (train) rows only, and the thresholds are chosen
    by validation MAE of daily mean demand. Returns a dict with `fit_end` recorded.
    """
    fit_end = pd.Timestamp(fit_end)
    if fit_end.tzinfo is None and demand.index.tz is not None:
        raise ValueError("fit_end must be timezone-aware like the data")
    demand = demand[demand.index < fit_end]
    temps = temps[temps.index < fit_end]
    val_start = fit_end - pd.Timedelta(days=validation_days)
    tr, va = demand.index < val_start, demand.index >= val_start
    if tr.sum() < 24 * 60 or va.sum() < 24 * 14:
        raise ValueError("not enough train/validation history before fit_end")
    best = None
    for hb in HEAT_GRID:
        for cb in COOL_GRID:
            if cb <= hb:
                continue
            w = _weights(demand[tr], temps[tr], hb, cb)
            t_all = weighted_temperature(temps, w)
            xt, yt = _daily_design(demand[tr], t_all[tr], hb, cb)
            xv, yv = _daily_design(demand[va], t_all[va], hb, cb)
            if len(xt) < 30 or len(xv) < 7:
                continue
            coef = _lsq(xt, yt)
            mae = float(np.abs(xv.reindex(columns=xt.columns, fill_value=0.0).to_numpy() @ coef - yv.to_numpy()).mean())
            if best is None or mae < best[0]:
                best = (mae, hb, cb, w)
    if best is None:
        raise ValueError("no threshold pair could be fitted")
    mae, hb, cb, w = best
    return {"heat_base": float(hb), "cool_base": float(cb), "weights": w, "fit_end": fit_end.isoformat(),
            "validation_days": validation_days, "validation_mae_daily": mae}


def temperature_features(temps, params):
    t = weighted_temperature(temps, params["weights"])
    out = pd.DataFrame({"t_w": t, "t_mean5": temps[list(CITIES)].mean(axis=1, skipna=False)})
    out = out.join(degree_hours(t, params["heat_base"], params["cool_base"]))
    out["t_delta1"] = t.diff(1)
    out["t_delta24"] = t.diff(24)
    for n in TEMP_MEANS:
        out[f"t_mean{n}h"] = t.rolling(n, min_periods=n).mean()   # trailing: ends at t
    return out


def calendar_features(index):
    local = index.tz_convert("Asia/Tbilisi") if index.tz is not None else index
    holidays = set(holiday_dates())
    out = pd.DataFrame(index=index)
    out["hour"] = local.hour
    out["dow"] = local.dayofweek
    out["month"] = local.month
    out["season"] = [SEASONS[m] for m in local.month]
    out["holiday"] = np.array([d in holidays for d in local.date], dtype=int)
    out["weekend"] = (local.dayofweek >= 5).astype(int)
    out["workday"] = ((out.weekend == 0) & (out.holiday == 0)).astype(int)
    out["hour_sin"], out["hour_cos"] = np.sin(2 * np.pi * local.hour / 24), np.cos(2 * np.pi * local.hour / 24)
    doy = local.dayofyear
    out["doy_sin"], out["doy_cos"] = np.sin(2 * np.pi * doy / 365.25), np.cos(2 * np.pi * doy / 365.25)
    return out


def interactions(temp_feats, cal):
    out = pd.DataFrame(index=temp_feats.index)
    for s in ("winter", "spring", "summer", "autumn"):
        m = (cal.season == s).astype(float)
        out[f"hdh_x_{s}"] = temp_feats.hdh * m
        out[f"cdh_x_{s}"] = temp_feats.cdh * m
    out["hdh_x_hour_sin"] = temp_feats.hdh * cal.hour_sin
    out["hdh_x_hour_cos"] = temp_feats.hdh * cal.hour_cos
    out["cdh_x_hour_sin"] = temp_feats.cdh * cal.hour_sin
    out["cdh_x_hour_cos"] = temp_feats.cdh * cal.hour_cos
    out["t_w_sq"] = temp_feats.t_w ** 2
    return out


def demand_features(demand, lags=DEMAND_LAGS, windows=ROLL_WINDOWS):
    _hourly(demand.index)
    out = pd.DataFrame(index=demand.index)
    for k in lags:
        out[f"lag{k}"] = demand.shift(k)
    past = demand.shift(1)
    for n in windows:
        out[f"roll{n}_mean"] = past.rolling(n, min_periods=n).mean()
        out[f"roll{n}_std"] = past.rolling(n, min_periods=n).std()
    return out


def lags_for_horizon(horizon_hours, lags=DEMAND_LAGS):
    """Lags usable when the target is `horizon_hours` after the last known hour."""
    return tuple(k for k in lags if k >= horizon_hours)


def build(demand, temps, params, source):
    """Feature table for one fold (params from fit_weather_params on that fold)."""
    _hourly(demand.index)
    if not temps.index.equals(demand.index):
        raise ValueError("demand and temperature indexes differ")
    t = temperature_features(temps, params)
    cal = calendar_features(demand.index)
    frame = pd.concat([city_temperatures(temps), t, cal, interactions(t, cal), demand_features(demand)], axis=1)
    frame.attrs["params"] = params
    return tag(frame, source)
