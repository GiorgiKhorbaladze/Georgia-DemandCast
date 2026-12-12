"""Append-only registry of issued (prospective) forecasts, kept apart from backtests.

One JSON line per forecast value:
    issued_at (UTC, when the forecast was produced), model, model_version, input_cutoff
    (last observation used: date and hour label), weather_vintage (or "none"),
    target_date, target_hour_label, horizon, value.
Records are never edited or deleted; a re-issue is a new line with a later issued_at.
Prospective accuracy uses only records issued after their input cutoff and before their
target began (and, for Day-Ahead, before D-1 12:00 local), the first such issue per
(model, horizon, target). Batches are written whole or not at all.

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


TBILISI_UTC_OFFSET_HOURS = 4  # Georgia has no daylight saving time
# Values per issued batch: a batch is the whole forecast of one origin, never a part of it.
BATCH_SIZE = {"rolling24": 24, "day_ahead": 24, "d7": 7 * 24, "d30": 30 * 24}
# Latest issue time for a target day D, as (days before D, local hour) - fixed Day-Ahead decision.
DECISION = {"day_ahead": (1, 12)}


def _utc(stamp):
    return pd.Timestamp(stamp).tz_convert("UTC") if pd.Timestamp(stamp).tzinfo else pd.Timestamp(stamp).tz_localize("UTC")


def label_start_utc(date, label):
    """Conservative start of an hour label in UTC: local midnight + (label - 1) h, minus UTC+4.
    The hour convention is UNCONFIRMED; taking the earlier bound makes the check strict."""
    local = pd.Timestamp(date).normalize() + pd.Timedelta(hours=int(label) - 1)
    return (local - pd.Timedelta(hours=TBILISI_UTC_OFFSET_HOURS)).tz_localize("UTC")


def label_end_utc(date, label):
    return label_start_utc(date, label) + pd.Timedelta(hours=1)


def decision_utc(horizon, date):
    if horizon not in DECISION:
        return None
    days, hour = DECISION[horizon]
    local = pd.Timestamp(date).normalize() - pd.Timedelta(days=days) + pd.Timedelta(hours=hour)
    return (local - pd.Timedelta(hours=TBILISI_UTC_OFFSET_HOURS)).tz_localize("UTC")


def eligible(record):
    """'' if a record may enter prospective scoring, else the reason it may not."""
    issued = _utc(record["issued_at"])
    if label_end_utc(record["input_cutoff_date"], record["input_cutoff_hour_label"]) > issued:
        return "cutoff_after_issue"  # the stated input could not have been available yet
    if issued >= label_start_utc(record["target_date"], record["target_hour_label"]):
        return "issued_after_target_start"
    decision = decision_utc(record["horizon"], record["target_date"])
    if decision is not None and issued > decision:
        return "issued_after_decision_time"
    return ""


def issue(path, model, version, cutoff, targets, values, horizon, weather_vintage="none", clock=None):
    """Append one complete batch. cutoff: (date, hour_label); targets: [(date, hour_label)].
    issued_at is always the clock at the time of the call (no back-dating; `clock` is for tests).
    The batch is checked whole before anything is written: equal lengths, the horizon's full size,
    unique targets, all after the cutoff, finite values, the input cutoff already over, and every
    target (and the horizon's decision time) still ahead."""
    now = _utc(clock() if clock else datetime.now(timezone.utc))
    issued_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    targets, values = list(targets), list(values)
    if horizon not in BATCH_SIZE:
        raise ValueError(f"unknown horizon {horizon!r}")
    if len(targets) != len(values):
        raise ValueError(f"{len(targets)} targets but {len(values)} values")
    if len(targets) != BATCH_SIZE[horizon]:
        raise ValueError(f"{horizon} needs a complete batch of {BATCH_SIZE[horizon]} values, got {len(targets)}")
    keys = [(pd.Timestamp(d).normalize(), int(h)) for d, h in targets]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate targets in the batch")
    if any(not 1 <= h <= 24 for _, h in keys):
        raise ValueError("hour labels must be 1-24")
    cutoff_key = (pd.Timestamp(cutoff[0]).normalize(), int(cutoff[1]))
    lines = []
    for (date, label), value in zip(keys, values):
        if (date, label) <= cutoff_key:
            raise ValueError(f"target {date.date()} h{label} is not after the input cutoff {cutoff}")
        if value is None or not np.isfinite(value):
            raise ValueError("forecast values must be finite")
        record = {"issued_at": issued_at, "model": model, "model_version": version,
                  "input_cutoff_date": str(cutoff_key[0].date()), "input_cutoff_hour_label": cutoff_key[1],
                  "weather_vintage": weather_vintage, "target_date": str(date.date()), "target_hour_label": label,
                  "horizon": horizon, "value": float(value)}
        reason = eligible(record)
        if reason:
            raise ValueError(f"not a prospective forecast ({reason}): target {date.date()} h{label}")
        lines.append(json.dumps(record))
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
    # Defence in depth: a line written by anything other than issue() is checked again here.
    records = records[records.apply(lambda r: eligible(r) == "", axis=1)]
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
