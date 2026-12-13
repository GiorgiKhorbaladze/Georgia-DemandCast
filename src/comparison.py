"""Retrospective hourly comparison on the approved public snapshot, never live issuance."""
import gzip
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd

from src import datasource, public, published
from src.archive import PRECISION

FILE = Path(__file__).resolve().parents[1] / "published" / "comparison.csv.gz"
KEYS = ["date", "hour", "actual"]
WINDOWS = (7, 30, 90, 365)


def _ordered(df):
    if (list(df.columns[:3]) != KEYS or len(df.columns) < 4 or not df.columns.is_unique
            or not all(isinstance(c, str) and c.strip() for c in df.columns)):
        raise ValueError("Invalid comparison columns")
    frame = df.copy()
    frame["date"] = pd.to_datetime(frame["date"], format="%Y-%m-%d")
    if (frame.date.isna().any() or not frame.date.equals(frame.date.dt.normalize())
            or not frame.hour.isin(range(1, 25)).all()
            or frame.duplicated(["date", "hour"]).any()):
        raise ValueError("Invalid or duplicate comparison hour")
    return frame.sort_values(["date", "hour"], ignore_index=True)


def load():
    """Verify the decompressed file and every date, hour and actual against the last year."""
    raw = gzip.decompress(FILE.read_bytes())
    if not public.approved("comparison", datasource.digest(raw)):
        raise ValueError("Comparison not approved or integrity check failed")
    df = _ordered(pd.read_csv(BytesIO(raw), **PRECISION))
    archive = published.archive()
    if archive is None:
        raise ValueError("Hourly release unavailable")
    source = archive.frame.sort_values(["source_date", "source_hour"]).tail(365 * 24)
    if (len(df) != 365 * 24 or df.date.nunique() != 365
            or (df.date.max() - df.date.min()).days != 364
            or not np.array_equal(df.date, source.source_date)
            or not np.array_equal(df.hour, source.source_hour)
            or not np.array_equal(df.actual, source.source_value)
            or not np.isfinite(df.iloc[:, 2:].to_numpy(dtype=float)).all()):
        raise ValueError("Incomplete comparison or inconsistent public targets")
    return df


def leaderboard(df, days):
    """Last N common complete days. Errors use forecast minus actual, percentages use ×100.

    MAPE excludes zero actuals. Both-zero pairs contribute zero to sMAPE.
    WAPE and MAPE are undefined for an all-zero window. Daily peak ties use
    the earliest source hour label. Timing errors are absolute within each day.
    """
    if days not in WINDOWS:
        raise ValueError("Unsupported comparison window")
    frame = _ordered(df)
    values = frame.iloc[:, 2:].to_numpy(dtype=float, na_value=np.nan)
    valid = pd.Series(np.isfinite(values).all(axis=1))
    complete = valid.groupby(frame.date).transform("sum").eq(24)
    if complete.sum() < days * 24:
        raise ValueError("Insufficient complete days for comparison")
    sample = values[complete.to_numpy()][-days * 24:]
    actual, forecast = sample[:, :1], sample[:, 1:]
    error = forecast - actual
    absolute = np.abs(error)
    nonzero = actual[:, 0] != 0
    denom = np.abs(actual) + np.abs(forecast)
    symmetric = np.divide(absolute, denom, out=np.zeros_like(error), where=denom > 0)
    targets = actual.reshape(days, 24, 1)
    predictions = forecast.reshape(days, 24, -1)
    result = pd.DataFrame({
        "Model": frame.columns[3:],
        "MAE": absolute.mean(axis=0),
        "RMSE": np.sqrt(np.square(error).mean(axis=0)),
        "MAPE": (100 * (absolute[nonzero] / np.abs(actual[nonzero])).mean(axis=0)
                 if nonzero.any() else np.nan),
        "sMAPE": 200 * symmetric.mean(axis=0),
        "WAPE": 100 * absolute.sum(axis=0) / np.abs(actual).sum() if nonzero.any() else np.nan,
        "Bias": error.mean(axis=0),
        "Peak MAE": np.abs(predictions.max(axis=1) - targets.max(axis=1)).mean(axis=0),
        "Peak timing MAE (h)": np.abs(predictions.argmax(axis=1) - targets.argmax(axis=1)).mean(axis=0),
    })
    return result.sort_values(["MAE", "Model"], ignore_index=True)
