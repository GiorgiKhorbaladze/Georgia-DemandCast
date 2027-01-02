"""Tournament models. Every model sees only the series up to each cutoff.

Hourly models predict (cutoff, target) pairs:
- daily_naive, weekly_naive, naive_blend: last known same hour (day / week), their mean;
- ridge, lightgbm, xgboost, catboost: direct models on data.features (one model per
  horizon, lead as a feature), refitted on an expanding window of past (cutoff, target)
  pairs whose targets are at or before the refit cutoff;
- ets, sarima, prophet: daily means of fully known days, forecast per origin, then spread
  over hours with the mean normalised profile of the last four known same weekdays.
Optional libraries that are missing raise ImportError, recorded as "not run".
"""
import warnings

import numpy as np
import pandas as pd

from src.forecast.data import features

CATEGORICAL = ["hour_label", "weekday", "month"]
GBM_PARAMS = {"n_estimators": 400, "learning_rate": 0.05}


import os as _os
# CPU threads per gradient-boosting fit (DEMANDCAST_THREADS, default 2): bounded so two tournament
# processes on one machine cannot oversubscribe the CPU (2027-01-02: parallel runs stalled at n_jobs=4).
THREADS = max(1, int(_os.environ.get("DEMANDCAST_THREADS", "2")))

class Model:
    name = "model"
    needs_fit = False
    uses_weather = False

    def fit(self, series, cutoffs, targets, weather=None):
        return self

    def predict(self, series, cutoffs, targets, weather=None):
        raise NotImplementedError


class DailyNaive(Model):
    name = "daily_naive"

    def predict(self, series, cutoffs, targets, weather=None):
        return features(series, cutoffs, targets)["day_lag_0"].to_numpy()


class WeeklyNaive(Model):
    name = "weekly_naive"

    def predict(self, series, cutoffs, targets, weather=None):
        return features(series, cutoffs, targets)["week_lag_0"].to_numpy()


class NaiveBlend(Model):
    name = "naive_blend"

    def predict(self, series, cutoffs, targets, weather=None):
        f = features(series, cutoffs, targets)
        return ((f["day_lag_0"] + f["week_lag_0"]) / 2).to_numpy()


class _Direct(Model):
    needs_fit = True

    def __init__(self, weather=False):
        self.uses_weather = weather
        if weather:
            self.name = self.name + "_weather"

    def _x(self, series, cutoffs, targets, weather):
        f = features(series, cutoffs, targets, weather if self.uses_weather else None)
        return f

    def fit(self, series, cutoffs, targets, weather=None, weights=None):
        """weights: optional per-pair sample weights (blackout treatment C); None = equal."""
        x = self._x(series, cutoffs, targets, weather)
        y = series.values[targets]
        ok = x.notna().all(axis=1).to_numpy()
        self._fit(x[ok], y[ok], None if weights is None else np.asarray(weights, float)[ok])
        return self

    def predict(self, series, cutoffs, targets, weather=None):
        x = self._x(series, cutoffs, targets, weather)
        out = np.full(len(x), np.nan)
        ok = x.notna().all(axis=1).to_numpy()
        if ok.any():
            out[ok] = self._predict(x[ok])
        return out


class Ridge(_Direct):
    name = "ridge"

    def _design(self, x):
        dummies = pd.get_dummies(x[CATEGORICAL].astype(int).astype(str), dtype=float)
        dummies = dummies.reindex(columns=self.columns_, fill_value=0.0) if hasattr(self, "columns_") else dummies
        numeric = x.drop(columns=CATEGORICAL)
        return dummies, numeric

    def _fit(self, x, y, w=None):
        from sklearn.linear_model import Ridge as SkRidge
        dummies, numeric = self._design(x)
        self.columns_ = list(dummies.columns)
        self.mean_, self.std_ = numeric.mean(), numeric.std().replace(0, 1)
        design = np.hstack([dummies.to_numpy(), ((numeric - self.mean_) / self.std_).to_numpy()])
        self.model_ = SkRidge(alpha=1.0).fit(design, y, sample_weight=w)

    def _predict(self, x):
        dummies, numeric = self._design(x)
        design = np.hstack([dummies.to_numpy(), ((numeric - self.mean_) / self.std_).to_numpy()])
        return self.model_.predict(design)


class LightGBM(_Direct):
    name = "lightgbm"

    def _fit(self, x, y, w=None):
        import lightgbm
        self.model_ = lightgbm.LGBMRegressor(**GBM_PARAMS, num_leaves=63, verbose=-1, n_jobs=THREADS).fit(x, y, sample_weight=w)

    def _predict(self, x):
        return self.model_.predict(x)


class XGBoost(_Direct):
    name = "xgboost"

    def _fit(self, x, y, w=None):
        import xgboost
        self.model_ = xgboost.XGBRegressor(**GBM_PARAMS, max_depth=8, tree_method="hist", n_jobs=THREADS).fit(x, y, sample_weight=w)

    def _predict(self, x):
        return self.model_.predict(x)


class CatBoost(_Direct):
    name = "catboost"

    def _fit(self, x, y, w=None):
        import catboost
        self.model_ = catboost.CatBoostRegressor(iterations=GBM_PARAMS["n_estimators"], learning_rate=0.08, depth=8,
                                                 verbose=False, thread_count=THREADS, allow_writing_files=False).fit(x, y, sample_weight=w)

    def _predict(self, x):
        return self.model_.predict(x)


# ---------- daily statistical models, spread over hours ----------

def known_daily_means(series, cutoff):
    """Daily means of days fully known at the cutoff, as a date-indexed Series."""
    full_days = (cutoff + 1) // 24
    values = series.values[: full_days * 24].reshape(full_days, 24).mean(axis=1)
    return pd.Series(values, index=series.dates[:full_days])


def profile(series, cutoff, target_day_index):
    """Mean normalised 24-hour shape of the last four known days with the target's weekday."""
    full_days = (cutoff + 1) // 24
    weekday = series.dates[target_day_index].day_of_week
    rows = [d for d in range(full_days - 1, -1, -1) if series.dates[d].day_of_week == weekday][:4]
    block = series.values.reshape(-1, 24)[rows]
    return (block / block.mean(axis=1, keepdims=True)).mean(axis=0)


class _Daily(Model):
    history_days = 730

    def predict(self, series, cutoffs, targets, weather=None):
        out = np.full(len(targets), np.nan)
        frame = pd.DataFrame({"c": cutoffs, "t": targets, "i": np.arange(len(targets))})
        for cutoff, group in frame.groupby("c"):
            daily = known_daily_means(series, cutoff).iloc[-self.history_days:]
            last_day = (cutoff + 1) // 24 - 1
            target_days = group.t.to_numpy() // 24
            steps = int(target_days.max() - last_day)
            means = np.asarray(self._forecast(daily, steps), dtype=float)
            for day in np.unique(target_days):
                rows = group[target_days == day]
                shape = profile(series, cutoff, day)
                out[rows.i.to_numpy()] = means[day - last_day - 1] * shape[rows.t.to_numpy() % 24]
        return out


class ETS(_Daily):
    name = "ets"

    def _forecast(self, daily, steps):
        from statsmodels.tsa.holtwinters import ExponentialSmoothing
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fit = ExponentialSmoothing(daily.to_numpy(), trend="add", damped_trend=True, seasonal="add",
                                       seasonal_periods=7).fit()
        return fit.forecast(steps)


class SARIMA(_Daily):
    name = "sarima"
    history_days = 365

    def _forecast(self, daily, steps):
        from statsmodels.tsa.statespace.sarimax import SARIMAX
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fit = SARIMAX(daily.to_numpy(), order=(1, 0, 1), seasonal_order=(1, 0, 1, 7), trend="c").fit(disp=False)
        return fit.forecast(steps)


class SARIMAXTemp(_Daily):
    """SARIMA on daily means with the daily mean forecast temperature as exogenous input, plus
    heating/cooling terms max(0, 18 - T) and max(0, T - 22) (fixed bases, not tuned). The history
    and the target days both use the weather vintage array (forecasts issued before each cutoff);
    a target day without a complete vintage is left unforecast (NaN), never filled."""
    name = "sarimax"
    history_days = 365

    @staticmethod
    def _exog(t):
        t = np.asarray(t, float)
        return np.c_[t, np.maximum(0, 18 - t), np.maximum(0, t - 22)]

    def predict(self, series, cutoffs, targets, weather=None):
        from statsmodels.tsa.statespace.sarimax import SARIMAX as SM
        out = np.full(len(targets), np.nan)
        if weather is None:
            return out
        daily_t = np.asarray(weather, float).reshape(-1, 24)
        daily_t = np.where(np.isnan(daily_t).any(axis=1), np.nan, daily_t.mean(axis=1))
        frame = pd.DataFrame({"c": cutoffs, "t": targets, "i": np.arange(len(targets))})
        for cutoff, group in frame.groupby("c"):
            daily = known_daily_means(series, cutoff).iloc[-self.history_days:]
            last_day = (cutoff + 1) // 24 - 1
            hist_idx = np.arange(last_day - len(daily) + 1, last_day + 1)
            target_days = group.t.to_numpy() // 24
            steps = int(target_days.max() - last_day)
            fut_idx = np.arange(last_day + 1, last_day + steps + 1)
            th, tf = daily_t[hist_idx], daily_t[fut_idx] if fut_idx.max() < len(daily_t) else np.array([np.nan])
            if np.isnan(tf).any() or np.isnan(th).mean() > 0.1:
                continue
            # days without a vintage: the demand observation is treated as missing (the Kalman filter
            # skips it), so the placeholder exogenous value there never enters the fit; the time axis
            # stays aligned. Nothing is imputed into the forecast inputs.
            endog = daily.to_numpy().copy()
            endog[np.isnan(th)] = np.nan
            xh, xf = self._exog(np.nan_to_num(th, nan=0.0)), self._exog(tf)
            cols = xh[~np.isnan(th)].std(axis=0) > 1e-9          # e.g. the cooling term is all zero in winter
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    fit = SM(endog, exog=xh[:, cols] if cols.any() else None, order=(1, 0, 1),
                             seasonal_order=(1, 0, 1, 7), trend="c").fit(disp=False)
                    means = fit.forecast(steps, exog=xf[:, cols] if cols.any() else None)
            except (np.linalg.LinAlgError, ValueError):
                self.failed_origins = getattr(self, "failed_origins", 0) + 1   # left NaN; shows as coverage < 1
                continue
            for day in np.unique(target_days):
                rows = group[target_days == day]
                shape = profile(series, cutoff, day)
                out[rows.i.to_numpy()] = means[day - last_day - 1] * shape[rows.t.to_numpy() % 24]
        return out


class ElasticNet(Ridge):
    """Same design as Ridge; L1+L2 penalty with fixed alpha=0.5, l1_ratio=0.5 on standardised
    numeric inputs (set in advance, not tuned on scored data)."""
    name = "elasticnet"

    def _fit(self, x, y, w=None):
        from sklearn.linear_model import ElasticNet as SkEN
        dummies, numeric = self._design(x)
        self.columns_ = list(dummies.columns)
        self.mean_, self.std_ = numeric.mean(), numeric.std().replace(0, 1)
        design = np.hstack([dummies.to_numpy(), ((numeric - self.mean_) / self.std_).to_numpy()])
        self.model_ = SkEN(alpha=0.5, l1_ratio=0.5, max_iter=5000).fit(design, y, sample_weight=w)


class Prophet(_Daily):
    name = "prophet"

    def _forecast(self, daily, steps):
        import logging
        from prophet import Prophet as P
        logging.getLogger("cmdstanpy").setLevel(logging.ERROR)
        model = P(weekly_seasonality=True, yearly_seasonality=True, daily_seasonality=False)
        model.fit(pd.DataFrame({"ds": daily.index, "y": daily.to_numpy()}))
        future = model.make_future_dataframe(periods=steps, include_history=False)
        return model.predict(future).yhat.to_numpy()


HOURLY = {m.name: m for m in (DailyNaive, WeeklyNaive, NaiveBlend, Ridge, ElasticNet, LightGBM, XGBoost, CatBoost,
                              ETS, SARIMA, SARIMAXTemp, Prophet)}
