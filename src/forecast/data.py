"""Hourly series and leakage-free feature construction for the forecast tournament.

Index: flat position i = day_index * 24 + (hour_label - 1); hour labels 1-24 are source
labels (interval convention UNCONFIRMED), so no clock timestamps are built. An origin is a
cutoff position c: every value at position <= c is treated as known; nothing after c is
read when building features for a target position j > c. The assumed delay between an hour
and its availability (`latency`, hours) is applied by the caller when choosing c.
"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from src.archive import load


@dataclass
class Series:
    dates: pd.DatetimeIndex   # one per day
    values: np.ndarray        # flat, len = 24 * len(dates)

    @property
    def n(self):
        return len(self.values)

    def day(self, i):
        return self.dates[i // 24]

    def position(self, date, hour_label):
        return int(self.dates.get_loc(pd.Timestamp(date))) * 24 + hour_label - 1


def from_frame(frame):
    data = frame.sort_values(["source_date", "source_hour"])
    dates = pd.DatetimeIndex(data.source_date.drop_duplicates())
    counts = data.groupby("source_date").size()
    if (counts != 24).any() or not (data.source_hour.to_numpy() == np.tile(np.arange(1, 25), len(dates))).all():
        raise ValueError("Every day needs hour labels 1-24 exactly once")
    if (dates[1:] - dates[:-1] != pd.Timedelta(days=1)).any():
        raise ValueError("Dates must be consecutive")
    return Series(dates, data.source_value.to_numpy(dtype=float))


def from_archive(path):
    return from_frame(load(path))


def last_same_hour(series, cutoffs, targets, step=24, back=0):
    """Value at targets - step*(m + back), m the smallest multiple putting it at or before the cutoff."""
    lead = targets - cutoffs
    m = np.ceil(lead / step).astype(int) + back
    pos = targets - step * m
    out = np.full(len(targets), np.nan)
    ok = pos >= 0
    out[ok] = series.values[pos[ok]]
    return out


def window_mean(series, cutoffs, length):
    csum = np.concatenate([[0.0], np.cumsum(series.values)])
    start = np.maximum(cutoffs - length + 1, 0)
    return (csum[cutoffs + 1] - csum[start]) / (cutoffs + 1 - start)


def features(series, cutoffs, targets, weather=None):
    """Feature table for (cutoff, target) pairs using only values at positions <= cutoff.
    weather: optional array aligned with positions (a forecast vintage known at the cutoff)."""
    cutoffs, targets = np.asarray(cutoffs), np.asarray(targets)
    if (targets <= cutoffs).any():
        raise ValueError("targets must be after their cutoffs")
    days = series.dates[targets // 24]
    table = {
        "lead": targets - cutoffs,
        "hour_label": targets % 24 + 1,
        "weekday": days.day_of_week.to_numpy(),
        "month": days.month.to_numpy(),
        "doy_sin": np.sin(2 * np.pi * days.day_of_year.to_numpy() / 365.25),
        "doy_cos": np.cos(2 * np.pi * days.day_of_year.to_numpy() / 365.25),
        "last_value": series.values[cutoffs],
        "mean_24": window_mean(series, cutoffs, 24),
        "mean_168": window_mean(series, cutoffs, 168),
    }
    for k in range(4):
        table[f"day_lag_{k}"] = last_same_hour(series, cutoffs, targets, 24, k)
    for k in range(3):
        table[f"week_lag_{k}"] = last_same_hour(series, cutoffs, targets, 168, k)
    if weather is not None:
        w = weather if isinstance(weather, Weather) else Weather(np.asarray(weather, float))
        for j, col in enumerate(w.columns):
            temp = w.values[targets, j]
            if w.kind == "terms":                      # columns already are mean T / mean HDD / mean CDD
                table[col] = temp
                continue
            sfx = "" if len(w.columns) == 1 else f"_{col}"
            table["temp" + sfx] = temp
            table["hdd" + sfx] = np.clip(16.5 - temp, 0, None)
            table["cdd" + sfx] = np.clip(temp - 19.0, 0, None)
        for lag in w.lags:                             # temperature `lag` hours before the target
            src = np.maximum(targets - lag, 0)
            table[f"temp_lag{lag}"] = np.where(targets - lag >= 0, w.scalar()[src], np.nan)
    return pd.DataFrame(table)


class Weather:
    """Weather inputs aligned with positions. values: (n,) or (n, k) forecast-vintage temperatures
    known at each cutoff. kind 'temps': each column is a temperature (HDD/CDD derived per column);
    'terms': columns are precomputed terms used as given. lags: extra features, the scalar
    temperature (first column, or the column mean for several cities) `lag` hours before the target.
    A value after the cutoff is itself a forecast from the vintage, never an observation."""

    def __init__(self, values, columns=None, kind="temps", lags=()):
        v = np.asarray(values, float)
        self.values = v.reshape(-1, 1) if v.ndim == 1 else v
        self.columns = list(columns) if columns is not None else [f"c{j}" for j in range(self.values.shape[1])]
        self.kind, self.lags = kind, tuple(lags)

    def scalar(self):
        if self.kind == "terms":
            return self.values[:, 0]
        return self.values.mean(axis=1) if self.values.shape[1] > 1 else self.values[:, 0]

    def __getitem__(self, idx):                        # models that expect a 1-D temperature array
        return self.scalar()[idx]

    def __len__(self):
        return len(self.values)

    def __array__(self, dtype=None, copy=None):
        return np.asarray(self.scalar(), dtype=dtype)
