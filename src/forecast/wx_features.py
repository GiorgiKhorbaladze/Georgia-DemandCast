"""Hourly demand features with weather (Issue #55, stage 2). Research only: no model, champion,
live forecast or database uses this module yet.

Inputs are plain pandas objects on an hourly Asia/Tbilisi index:
- `demand`: Series of the GSE published consumption, values untouched;
- `temps`: DataFrame, one column per city (tbilisi, rustavi, kutaisi, batumi, zugdidi), deg C.

Weather provenance is carried in `frame.attrs["weather_source"]`:
- "actual_archive": observed-like reanalysis. EXPLANATORY RESEARCH ONLY. It was not
  available at forecast time and must never build a day-ahead / issued-forecast result;
  `require_issued()` enforces this.
- "issued_vintage": ECMWF IFS forecasts received before an explicit cutoff. The temperatures
  are built here from the ECMWF snapshot dicts themselves (`issued_temperatures()`), never from
  a caller's table plus a label: each snapshot must carry its issue/receipt metadata, match its
  payload hash, be issued no later than received, not be `issued_uncertain`, and be received at
  or before the cutoff; a late or unverifiable snapshot is refused. Only valid times after a
  snapshot's issue time count as forecasts. The cutoff is always supplied by the caller: this
  module does not choose one.

Fold boundary: city weights and the HDH/CDH thresholds are learned by `fit_weather_params()`
from rows strictly before `fit_end` only (train for fitting, a later validation slice for
choosing thresholds). Rows at or after `fit_end` are never read during fitting.
An issued_vintage build also refuses params whose `fit_end` is missing, naive, or later than
the end of its origin hour or its cutoff (`check_params_at_issue()`). The returned
`tuning_mae_daily` is a threshold-selection score on the slice that chose the thresholds:
optimistic, never an out-of-sample result.

Demand lags and rolling statistics only look backward (the rolling window ends at t-1).
`build()` requires the lead of every target row, in whole hours after the last demand hour
known at issue time (`lead_hours`: one int for a fixed horizon, or a Series per row, e.g. from
`leads_from_origin()`). For a row with lead L, lag k is kept only if k >= L
(`lags_for_horizon()`), and the rolling statistics (which end at t-1) only if L <= 1; all others
are NaN. So no demand value from inside the forecast horizon enters a target row.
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
    if frame.attrs.get("weather_source") != "issued_vintage" or "vintage" not in frame.attrs:
        raise ValueError("issued-forecast evaluation needs weather_source='issued_vintage'; "
                         "actual-weather features are explanatory research only")
    need = ("issue_cutoff_utc", "issue_origin", "weather_received_utc", "weather_issued_utc", "lead_hours")
    if any(c not in frame for c in need):
        raise ValueError("issued frame lacks row-level provenance")
    used = frame.weather_received_utc.notna()
    if (frame.weather_received_utc[used] > frame.issue_cutoff_utc[used]).any():
        raise ValueError("a row uses a weather snapshot received after its own issue cutoff")
    valid = frame.index.tz_convert("UTC")
    if (frame.weather_issued_utc[used] >= valid[used]).any():
        raise ValueError("a row uses a snapshot value that is not a forecast for its valid time")
    if (frame.issue_origin + pd.Timedelta(hours=1) > frame.issue_cutoff_utc).any():
        raise ValueError("a row's origin hour is not complete at its cutoff")
    return frame


def stack_issues(frames):
    """Combine single-issue issued_vintage builds into one table (e.g. training over many past
    issues). Each frame is checked first; rows keep their own issue cutoff and snapshot provenance,
    so require_issued() on the result re-checks every row."""
    frames = [require_issued(f) for f in frames]
    if not frames:
        raise ValueError("no issues to stack")
    out = pd.concat(frames, axis=0)
    out.attrs = {"weather_source": "issued_vintage", "vintage": [f.attrs["vintage"] for f in frames],
                 "params": [f.attrs["params"] for f in frames]}
    return require_issued(out)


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

    `tuning_mae_daily` is the MAE of the grid-selected pair on that same validation slice: a
    THRESHOLD-SELECTION (tuning) score, optimistically biased because the slice chose the pair.
    It is not an out-of-sample or test score and must not be reported as forecast accuracy.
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
            "validation_days": validation_days, "tuning_mae_daily": mae,
            "tuning_mae_note": "in-sample threshold-selection score, not out-of-sample accuracy"}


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


def leads_from_origin(index, origin):
    """Per-row lead in whole hours after `origin`, the start of the last demand hour known at
    issue time (tz-aware). Rows at or before the origin get lead <= 0 and are refused by build()."""
    if origin.tzinfo is None:
        raise ValueError("origin must be timezone-aware")
    steps = (index - origin) / pd.Timedelta(hours=1)
    if not np.allclose(steps, np.round(steps)):
        raise ValueError("origin must be on the hourly grid")
    return pd.Series(np.round(steps).astype(int), index=index)


def _leads(index, lead_hours):
    if isinstance(lead_hours, (int, np.integer)) and not isinstance(lead_hours, bool):
        lead = pd.Series(int(lead_hours), index=index)
    elif isinstance(lead_hours, pd.Series):
        if not lead_hours.index.equals(index):
            raise ValueError("lead_hours must be aligned to the demand index")
        if lead_hours.isna().any() or not pd.api.types.is_integer_dtype(lead_hours):
            raise ValueError("lead_hours must be whole hours for every row")
        lead = lead_hours.astype(int)
    else:
        raise ValueError("lead_hours is required: an int or a Series aligned to the index")
    if (lead < 1).any():
        raise ValueError("every target row needs lead >= 1 (its value is not known at issue time)")
    return lead


def horizon_safe(features, lead):
    """Mask demand features unknown at issue time for each row's lead (NaN, columns kept)."""
    out = features.copy()
    for k in DEMAND_LAGS:
        out.loc[lead > k, f"lag{k}"] = np.nan                  # kept only if k >= lead
    roll = [c for c in out if c.startswith("roll")]
    out.loc[lead > 1, roll] = np.nan                           # window ends at t-1
    return out


def _utc(text, name):
    try:
        t = pd.Timestamp(text)
    except (TypeError, ValueError):
        raise ValueError(f"snapshot {name} is missing or not a timestamp")
    if t.tzinfo is None:
        raise ValueError(f"snapshot {name} must be timezone-aware")
    return t.tz_convert("UTC")


def verify_snapshot(snap, cutoff):
    """(issued, received) of an ECMWF snapshot that is verifiably usable at `cutoff`; raises otherwise."""
    import hashlib
    import json
    from src.weather import ecmwf
    if not isinstance(snap, dict):
        raise ValueError("snapshot must be the dict produced by src.weather.ecmwf.snapshot()")
    for key in ("model", "issued_utc", "issued_uncertain", "received_utc", "payload_sha256", "data", "cities"):
        if key not in snap:
            raise ValueError(f"snapshot lacks {key}")
    if snap["model"] != ecmwf.MODEL or list(snap["cities"]) != list(ecmwf.CITIES):
        raise ValueError("snapshot is not an ECMWF IFS five-city snapshot")
    if snap["issued_uncertain"] is not False:
        raise ValueError("snapshot issue time is uncertain")
    issued, received = _utc(snap["issued_utc"], "issued_utc"), _utc(snap["received_utc"], "received_utc")
    if issued > received:
        raise ValueError("snapshot issued after it was received")
    if received > cutoff:
        raise ValueError(f"late vintage: received {received.isoformat()} after cutoff {cutoff.isoformat()}")
    raw = json.dumps(snap["data"], sort_keys=True, separators=(",", ":"), allow_nan=False)
    if hashlib.sha256(raw.encode()).hexdigest() != snap["payload_sha256"]:
        raise ValueError("snapshot payload does not match its sha256")
    ecmwf.validate(snap["data"], len(snap["data"][0]["hourly"]["time"]))
    return issued, received


def issued_temperatures(snapshots, cutoff, index):
    """City temperatures on `index` from verified snapshots received at or before `cutoff`:
    for each valid time, the latest-received snapshot whose issue time precedes it; NaN where no
    forecast exists. Returns (temps, provenance)."""
    cutoff = pd.Timestamp(cutoff)
    if cutoff.tzinfo is None:
        raise ValueError("cutoff must be timezone-aware and supplied by the caller")
    cutoff = cutoff.tz_convert("UTC")
    if not snapshots:
        raise ValueError("issued_vintage needs at least one snapshot")
    checked = sorted(((verify_snapshot(s, cutoff), s) for s in snapshots), key=lambda x: x[0][1])
    temps = pd.DataFrame(np.nan, index=index, columns=list(CITIES))
    nat = pd.Series(pd.NaT, index=index, dtype="datetime64[ns, UTC]")
    rows = pd.DataFrame({"weather_issued_utc": nat, "weather_received_utc": nat.copy(),
                         "weather_sha256": pd.Series(None, index=index, dtype=object)})
    for (issued, received), snap in checked:                   # later receipt overwrites earlier
        valid = pd.DatetimeIndex(snap["data"][0]["hourly"]["time"]).tz_localize("Asia/Tbilisi")
        for city, row in zip(CITIES, snap["data"]):
            s = pd.Series(row["hourly"]["temperature_2m"], index=valid, dtype=float)
            s = s[(s.index > issued) & s.index.isin(index)].dropna()
            temps.loc[s.index, city] = s.values
            rows.loc[s.index, ["weather_issued_utc", "weather_received_utc"]] = [issued, received]
            rows.loc[s.index, "weather_sha256"] = snap["payload_sha256"]
    prov = {"cutoff_utc": cutoff.isoformat(),
            "snapshots": [{"issued_utc": i.isoformat(), "received_utc": r.isoformat(),
                           "payload_sha256": s["payload_sha256"]} for (i, r), s in checked]}
    rows["issue_cutoff_utc"] = cutoff
    return temps, prov, rows


def check_params_at_issue(params, origin, cutoff):
    """Parameters may only use demand known at the issue: fit_end (exclusive bound of the rows
    fitted) must be timezone-aware and no later than the end of the origin hour, and not after
    the cutoff. Raises otherwise."""
    raw = params.get("fit_end") if isinstance(params, dict) else None
    if raw is None:
        raise ValueError("issued_vintage needs params from fit_weather_params with fit_end")
    try:
        fit_end = pd.Timestamp(raw)
    except (TypeError, ValueError):
        raise ValueError("params fit_end is not a timestamp")
    if fit_end.tzinfo is None:
        raise ValueError("params fit_end must be timezone-aware")
    if fit_end > pd.Timestamp(origin) + pd.Timedelta(hours=1) or fit_end > pd.Timestamp(cutoff):
        raise ValueError(f"params fitted on data after the issue (fit_end {fit_end.isoformat()})")
    return fit_end


def build(demand, temps, params, source, *, lead_hours=None, origin=None, snapshots=None, cutoff=None):
    """Feature table for one fold (params from fit_weather_params on that fold).

    actual_archive: `temps` is the caller's archive table (explanatory only); snapshots/cutoff
    must be absent. issued_vintage: `temps` must be None; temperatures are built from verified
    `snapshots` received at or before the caller's explicit `cutoff`.

    issued_vintage is ONE issue: `origin` (start of the last demand hour known at that issue,
    whose hour must end at or before `cutoff`) is required and the leads are derived from it;
    a `lead_hours` that disagrees is refused. Several historical issues are built one call each
    and combined with `stack_issues()`; every row carries its own issue cutoff and the receipt
    time and sha256 of the snapshot that supplied its weather, and require_issued() checks
    receipt <= that row's cutoff on every row."""
    _hourly(demand.index)
    if source == "issued_vintage":
        if origin is None or cutoff is None:
            raise ValueError("issued_vintage is one issue: origin and cutoff are both required")
        cut = pd.Timestamp(cutoff)
        if cut.tzinfo is None:
            raise ValueError("cutoff must be timezone-aware and supplied by the caller")
        derived = leads_from_origin(demand.index, origin)
        if lead_hours is not None and not _leads(demand.index, lead_hours).equals(_leads(demand.index, derived)):
            raise ValueError("lead_hours disagree with the issue origin (one origin per issued build)")
        if origin + pd.Timedelta(hours=1) > cut:
            raise ValueError("origin hour must be complete at the cutoff")
        check_params_at_issue(params, origin, cut)
        lead_hours = derived
    if lead_hours is None:
        raise ValueError("lead_hours is required for actual_archive")
    lead = _leads(demand.index, lead_hours)
    rows = None
    if source == "issued_vintage":
        if temps is not None:
            raise ValueError("issued_vintage builds temperatures from snapshots; pass temps=None")
        if cutoff is None:
            raise ValueError("issued_vintage needs an explicit cutoff")
        temps, prov, rows = issued_temperatures(snapshots, cutoff, demand.index)
        prov["origin"] = pd.Timestamp(origin).isoformat()
    elif source == "actual_archive":
        if snapshots is not None or cutoff is not None:
            raise ValueError("actual_archive is explanatory only: snapshots/cutoff do not apply")
        if temps is None or not temps.index.equals(demand.index):
            raise ValueError("demand and temperature indexes differ")
        prov = None
        if origin is not None:
            raise ValueError("origin applies to issued_vintage only")
    else:
        raise ValueError(f"weather_source must be one of {SOURCES}")
    t = temperature_features(temps, params)
    cal = calendar_features(demand.index)
    frame = pd.concat([city_temperatures(temps), t, cal, interactions(t, cal),
                       horizon_safe(demand_features(demand), lead)], axis=1)
    frame["lead_hours"] = lead
    if rows is not None:
        frame = frame.join(rows)
        frame["issue_origin"] = pd.Timestamp(origin)
    frame.attrs["params"] = params
    frame = tag(frame, source)
    if prov is not None:
        frame.attrs["vintage"] = prov
    return frame
