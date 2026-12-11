"""Append-only registry of issued (prospective) forecasts, kept apart from backtests.

One JSON line per forecast value:
    issued_at (UTC, when the forecast was produced), model, model_version, input_cutoff
    (last observation used: date and hour label), weather_vintage (or "none"),
    target_date, target_hour_label, horizon, value.
Records are never edited or deleted; a re-issue is a new line with a later issued_at.
Prospective accuracy uses only records whose target was observed after issued_at and
the first issue per (model, horizon, target) at or before the horizon's decision time.

Not activated: nothing schedules issues and no store is configured (CENTRAL decision).
The file is private (data/forecasts/registry.jsonl, ignored by Git).
"""
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "data/forecasts/registry.jsonl"
FIELDS = ["issued_at", "model", "model_version", "input_cutoff_date", "input_cutoff_hour_label", "weather_vintage",
          "target_date", "target_hour_label", "horizon", "value"]


def model_version(name, params, code_sha):
    """A stable identifier: model name, code commit and a hash of the parameters."""
    blob = json.dumps(params, sort_keys=True, default=str).encode()
    return f"{name}@{code_sha[:12]}+{hashlib.sha256(blob).hexdigest()[:8]}"


def issue(path, model, version, cutoff, targets, values, horizon, weather_vintage="none", issued_at=None):
    """cutoff: (date, hour_label). targets: [(date, hour_label)]. Every target must be after the cutoff."""
    issued_at = issued_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff_key = (pd.Timestamp(cutoff[0]), int(cutoff[1]))
    lines = []
    for (date, label), value in zip(targets, values):
        if (pd.Timestamp(date), int(label)) <= cutoff_key:
            raise ValueError(f"target {date} h{label} is not after the input cutoff {cutoff}")
        if value is None or not np.isfinite(value):
            raise ValueError("forecast values must be finite")
        lines.append(json.dumps({"issued_at": issued_at, "model": model, "model_version": version,
                                 "input_cutoff_date": str(pd.Timestamp(cutoff[0]).date()),
                                 "input_cutoff_hour_label": int(cutoff[1]), "weather_vintage": weather_vintage,
                                 "target_date": str(pd.Timestamp(date).date()), "target_hour_label": int(label),
                                 "horizon": horizon, "value": float(value)}))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("".join(line + "\n" for line in lines))
    return len(lines)


def read(path):
    path = Path(path)
    if not path.exists():
        return pd.DataFrame(columns=FIELDS)
    return pd.DataFrame([json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()],
                        columns=FIELDS)


def evaluate(path, frame):
    """Prospective metrics per (model, horizon) against the archive frame; first issue per target only."""
    records = read(path)
    if records.empty:
        return pd.DataFrame()
    records = records.sort_values("issued_at").drop_duplicates(["model", "horizon", "target_date", "target_hour_label"])
    actual = frame.assign(target_date=frame.source_date.dt.strftime("%Y-%m-%d"), target_hour_label=frame.source_hour)[
        ["target_date", "target_hour_label", "source_value"]]
    joined = records.merge(actual, on=["target_date", "target_hour_label"], how="inner")
    if joined.empty:
        return pd.DataFrame()
    joined["error"] = joined.value - joined.source_value
    grouped = joined.groupby(["model", "horizon"])
    return pd.DataFrame({"n": grouped.size(), "mae": grouped.error.apply(lambda e: e.abs().mean()),
                         "rmse": grouped.error.apply(lambda e: float(np.sqrt((e ** 2).mean()))),
                         "wape_pct": grouped.apply(lambda g: g.error.abs().sum() / g.source_value.abs().sum() * 100,
                                                   include_groups=False),
                         "bias": grouped.error.mean()})
