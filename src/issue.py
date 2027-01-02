"""Experimental archive-only issuance, using the database's UTC clock.

The registry input_cutoff is a grid boundary. The archive's last full day and
digest in model_version identify the actual data vintage. No weather predictors,
live series or GSE projections enter these baseline models. Monthly values are
sums over full calendar months, including the current month as a nowcast.
"""
import datetime as dt
import gzip
import hashlib
import io
from pathlib import Path

import numpy as np
import pandas as pd

from src import pgstore, public
from src.live_model import issue_one
from src.live import TBILISI

ARCHIVE = Path(__file__).resolve().parents[1] / "published" / "hourly.csv.gz"
MODELS = ("weekly_naive", "four_week_mean", "calendar_ridge")


def archive():
    raw = gzip.decompress(ARCHIVE.read_bytes())
    digest = hashlib.sha256(raw).hexdigest()
    if not public.approved("hourly_release", digest):
        raise ValueError("Unapproved archive")
    df = pd.read_csv(io.BytesIO(raw), parse_dates=["source_date"])
    days = pd.date_range(df.source_date.min(), df.source_date.max())
    if (len(days) < 366 or not np.array_equal(days.repeat(24), df.source_date)
            or not np.array_equal(np.tile(np.arange(1, 25), len(days)), df.source_hour)):
        raise ValueError("Expected complete ordered hourly archive")
    y = df.source_value.to_numpy(float).reshape(-1, 24)
    if not np.isfinite(y).all() or (y <= 0).any():
        raise ValueError("Invalid source values")
    return days, y, digest


def features(days):
    phase = np.asarray(days.dayofyear) * (2 * np.pi / 365.25)
    return np.column_stack([np.ones(len(days)), np.eye(7)[days.dayofweek],
                            *[f(k * phase) for k in range(1, 5) for f in (np.cos, np.sin)]])


def predictions(days, y, future):
    """Daily vectors. Weekly profiles repeat from the latest available same weekday."""
    if future.min() <= days[-1]:
        raise ValueError("Prediction overlaps archive")
    last = len(days) - 1 - (days[-1].weekday() - future.dayofweek.to_numpy()) % 7
    x = features(days)
    penalty = np.eye(x.shape[1]) * 5
    penalty[0, 0] = 0
    beta = np.linalg.solve(x.T @ x + penalty, x.T @ y)
    outputs = (y[last], np.mean([y[last - 7*k] for k in range(4)], axis=0), features(future) @ beta)
    if not np.isfinite(outputs).all() or np.min(outputs) <= 0:
        raise ValueError("Invalid prediction")
    return dict(zip(MODELS, outputs))


def horizon_values(horizon, grid, days, y):
    if horizon == "m12":
        first = pd.Timestamp(grid[0][0] + "-01")
        end = pd.Timestamp(grid[-1][0] + "-01") + pd.offsets.MonthEnd(0)
        # Use only complete preceding months for this model, even mid-month.
        n = days.searchsorted(first)
        dates = pd.date_range(first, end)
        profiles = predictions(days[:n], y[:n], dates)
        months = dates.strftime("%Y-%m")
        return {model: [float(values[months == month].sum()) for month, _ in grid]
                for model, values in profiles.items()}
    labels = [target.split("/") for target, _ in grid]
    dates = pd.DatetimeIndex([d for d, _ in labels])
    hours = np.array([int(h)-1 for _, h in labels])
    return {m: p[np.arange(len(grid)), hours].tolist() for m, p in predictions(days, y, dates).items()}


def horizons(local):
    result = list(pgstore.horizon_sizes())
    if not pgstore.in_da_window(local):  # 08:00:00 <= local <= 17:00:00 Tbilisi (db/008)
        result.remove("day_ahead")
    return result


def run(conn, weather_vintage="none"):
    """All-or-nothing on a fresh pgstore connection. Repeated runs in one window skip."""
    days, y, digest = archive()
    end = days[-1].date()
    ids = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(781445592)")
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        local = now.astimezone(TBILISI)
        if end >= local.date():
            raise ValueError("Current or future date in training archive")
        for h in horizons(local):
            cut, grid = pgstore.grid(h, now)
            boundary = local.replace(minute=0, second=0, microsecond=0)
            if h != "rolling24":
                boundary = boundary.replace(hour=0)
            if h == "m12":
                boundary = boundary.replace(day=1)
            found = {r[0] for r in conn.execute(
                "SELECT model FROM forecast_batches WHERE horizon=%s AND (input_cutoff=%s OR issued_at >= %s)",
                (h, cut, boundary))}
            if found.issuperset(MODELS):
                continue
            version_end = min(end, boundary.date() - dt.timedelta(days=1)) if h == "m12" else end
            version = f"archive-v1/{version_end}/{digest}"
            for model, vals in horizon_values(h, grid, days, y).items():
                if model in found:
                    continue
                values = [{"target": t, "timing": k, "value": v}
                          for (t, k), v in zip(grid, vals, strict=True)]
                run_id = issue_one(conn, model, version, h, cut, values)  # old 001 guard: skips Day-Ahead only
                if run_id:
                    ids.append(run_id)
    return {"issued": len(ids), "batches": ids, "archive_end": str(end)}
