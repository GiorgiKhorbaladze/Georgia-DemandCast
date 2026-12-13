"""Offline historical replay: python -m src.comparison_build (requirements-forecast.txt).

This is exploratory, not independent validation or issued forecasts. The published
snapshot has no receipt vintages. For target day D assume all source labels through
D-2 inclusive are known. Forecast all 24 labels directly, with no weather or event
registry. No interval or unit conversion. Refit every 28 target days. Fixed weights
are illustrative and are not optimized on the replay. Publication is a separate
owner decision. Reference build uses scikit-learn 1.8.0.
"""
import gzip
import hashlib
import io
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesRegressor, HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

from src import public

DATA = Path(__file__).resolve().parents[1] / "published"
DATES = pd.date_range("2021-01-01", "2026-12-10")
TEST_DAYS = 365
REFIT = 28


def archive():
    raw = gzip.decompress((DATA / "hourly.csv.gz").read_bytes())
    if not public.approved("hourly_release", hashlib.sha256(raw).hexdigest()):
        raise ValueError("Unapproved or modified source")
    frame = pd.read_csv(io.BytesIO(raw), dtype=str)
    if (list(frame) != ["source_date", "source_hour", "source_value"]
            or not np.array_equal(frame.source_date, DATES.strftime("%Y-%m-%d").repeat(24))
            or not np.array_equal(frame.source_hour, np.tile(np.arange(1, 25).astype(str), len(DATES)))):
        raise ValueError("Expected one ordered row per day and source label")
    values = frame.source_value.to_numpy(float).reshape(-1, 24)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("Invalid observation")
    return frame, values


def features(values, days):
    """Every data-dependent term uses complete days strictly before D-1."""
    if days.min() < 28:
        raise ValueError("Insufficient history")
    weekly = values[days - 7]
    average = np.mean([values[days - k] for k in range(2, 9)], axis=0)
    profiles = [values[days - k] for k in (2, 3, 4, 7, 14, 21, 28)]
    dates = DATES[days]
    phase = 2 * np.pi * dates.dayofyear.to_numpy() / 365.25
    calendar = np.column_stack([np.eye(7)[dates.dayofweek], np.sin(phase), np.cos(phase)])
    daily = np.column_stack([calendar, *profiles, average])
    hourly = np.column_stack([
        np.tile(np.arange(24), len(days)), calendar.repeat(24, axis=0),
        *[p.ravel() for p in profiles], average.ravel(),
        profiles[0].mean(axis=1).repeat(24), weekly.mean(axis=1).repeat(24),
        average.mean(axis=1).repeat(24),
    ])
    return weekly, average, daily, hourly


def predict_block(values, days):
    first = days[0]
    train = np.arange(28, first - 1)  # last training target = first - 2
    _, _, daily, hourly = features(values, train)
    y = values[train]
    weekly, average, x_day, x_hour = features(values, days)
    ridge = make_pipeline(StandardScaler(), Ridge(alpha=60)).fit(daily, y).predict(x_day)
    trees = ExtraTreesRegressor(n_estimators=100, min_samples_leaf=3, max_features=.4,
                                random_state=42, n_jobs=2).fit(daily, y).predict(x_day)
    gbm = HistGradientBoostingRegressor(max_iter=100, max_leaf_nodes=24, learning_rate=.08,
                                        early_stopping=False, random_state=42)
    boosted = gbm.fit(hourly, y.ravel()).predict(x_hour).reshape(-1, 24)
    return np.column_stack([p.ravel() for p in (weekly, average, ridge, trees, boosted)])


def build():
    frame, values = archive()
    test = np.arange(len(values) - TEST_DAYS, len(values))
    with threadpool_limits(limits=2):
        predictions = np.vstack([predict_block(values, test[i:i + REFIT])
                                 for i in range(0, TEST_DAYS, REFIT)])
    if not np.isfinite(predictions).all() or (predictions <= 0).any():
        raise ValueError("Invalid model output")
    result = frame.tail(TEST_DAYS * 24).copy()
    result.columns = ["date", "hour", "actual"]
    result[["weekly_naive", "moving_average", "ridge", "extra_trees", "hist_gbm"]] = predictions
    result["ensemble"] = .3 * result.ridge + .3 * result.extra_trees + .4 * result.hist_gbm
    raw = result.to_csv(index=False, float_format="%.6f", lineterminator="\n").encode("ascii")
    (DATA / "comparison.csv.gz").write_bytes(gzip.compress(raw, mtime=0))
    print("Decompressed SHA-256", hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    build()
