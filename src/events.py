"""System Events Registry and hour regimes (project analytical classification).

Categories: NORMAL, BLACKOUT, RECOVERY, SUSPECTED_ANOMALY, MISSING_DATA. They are the project's own
analytical labels, not GSE QUALITY codes and not an official incident record.

Three series are kept apart and never mixed:
1. actual    - the recorded source values (never changed or removed);
2. expected  - an ESTIMATE of normal-regime demand for flagged hours (research series, labelled);
3. curtailed - actual - expected for flagged hours: an ESTIMATE of demand not served.

Event dates come from the private registry (registry_path(); owner-confirmed dates; hour bounds UNCONFIRMED).
Because the bounds are unconfirmed, the hours inside an event day are DATA-DERIVED CANDIDATES:
    reference(label) = median of the same hour label on the previous REFERENCE_DAYS days of the same
                       day type (workday / Saturday / Sunday), skipping event days;
    ratio = actual / reference;
    BLACKOUT  where ratio < BLACKOUT_RATIO;
    RECOVERY  for the hours right after a BLACKOUT run while ratio < RECOVERY_RATIO.
The thresholds are analyst choices recorded with every result; they do not establish when an event
began, ended or recovered. Outside event days, hours with ratio < ANOMALY_LOW or > ANOMALY_HIGH are
SUSPECTED_ANOMALY (flagged for review only).

Leakage: every flag and estimate for position p uses only values at positions <= p's own day and
earlier days (the reference and level use the days and hours BEFORE the event), and a flag is
treated as known only from the end of its hour (`known_at` = p). Future events are never an input.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_REGISTRY = ROOT / "data/private/system_events.json"   # owner's registry, ignored by Git
TEMPLATE_REGISTRY = ROOT / "config/system_events.example.json"  # public template, no events
CATEGORIES = ("NORMAL", "BLACKOUT", "RECOVERY", "SUSPECTED_ANOMALY", "MISSING_DATA")
REFERENCE_DAYS = 4
BLACKOUT_RATIO = 0.6
RECOVERY_RATIO = 0.9
ANOMALY_LOW, ANOMALY_HIGH = 0.5, 1.6
LEVEL_HOURS = 24  # hours before the event used to scale the reference profile


def registry_path(env=None):
    """DEMANDCAST_EVENTS, else the private local registry, else the empty public template. The
    owner-derived registry is not published in the repository (publication needs owner approval)."""
    import os
    env = os.environ if env is None else env
    if env.get("DEMANDCAST_EVENTS"):
        return Path(env["DEMANDCAST_EVENTS"])
    return PRIVATE_REGISTRY if PRIVATE_REGISTRY.exists() else TEMPLATE_REGISTRY


def load_registry(path=None):
    registry = json.loads(Path(path or registry_path()).read_text(encoding="utf-8"))
    for event in registry["events"]:
        if event["category"] not in CATEGORIES:
            raise ValueError(f"unknown category {event['category']}")
        pd.Timestamp(event["date"])
    return registry


def day_type(dates):
    weekday = pd.DatetimeIndex(dates).day_of_week
    return np.where(weekday < 5, "workday", np.where(weekday == 5, "saturday", "sunday"))


def _wide(frame):
    wide = frame.pivot(index="source_date", columns="source_hour", values="source_value").sort_index()
    if list(wide.columns) != list(range(1, 25)):
        raise ValueError("hour labels 1-24 expected")
    return wide


def reference(wide, day, excluded):
    """Median per hour label over the previous REFERENCE_DAYS same-type days before `day`
    (event days excluded). Only earlier days are read."""
    types = pd.Series(day_type(wide.index), index=wide.index)
    earlier = wide.loc[:day - pd.Timedelta(days=1)]
    earlier = earlier[(types.loc[earlier.index] == types.loc[day]) & ~earlier.index.isin(excluded)]
    rows = earlier.tail(REFERENCE_DAYS)
    if len(rows) < REFERENCE_DAYS:
        return None
    return rows.median()


def regimes(frame, registry=None):
    """One row per hour: source_date, source_hour, regime, basis, ratio, reference."""
    registry = registry or load_registry()
    wide = _wide(frame)
    event_days = pd.DatetimeIndex([pd.Timestamp(e["date"]) for e in registry["events"] if e["category"] == "BLACKOUT"])
    out = []
    for day in wide.index:
        ref = reference(wide, day, event_days)
        values = wide.loc[day]
        ratio = values / ref if ref is not None else pd.Series(np.nan, index=values.index)
        labels = ["NORMAL"] * 24
        basis = [""] * 24
        if day in event_days:
            in_blackout = False
            for k, label in enumerate(range(1, 25)):
                r = ratio[label]
                if np.isfinite(r) and r < BLACKOUT_RATIO:
                    labels[k], basis[k], in_blackout = "BLACKOUT", "candidate: confirmed date, ratio rule", True
                elif in_blackout and np.isfinite(r) and r < RECOVERY_RATIO:
                    labels[k], basis[k] = "RECOVERY", "candidate: after blackout hours, ratio rule"
                else:
                    in_blackout = False
        else:
            for k, label in enumerate(range(1, 25)):
                r = ratio[label]
                if np.isfinite(r) and (r < ANOMALY_LOW or r > ANOMALY_HIGH):
                    labels[k], basis[k] = "SUSPECTED_ANOMALY", "ratio rule outside event days; review only"
        for k, label in enumerate(range(1, 25)):
            out.append((day, label, labels[k], basis[k], float(ratio[label]), float(ref[label]) if ref is not None else np.nan))
    return pd.DataFrame(out, columns=["source_date", "source_hour", "regime", "basis", "ratio", "reference"])


def expected_normal(frame, table):
    """ESTIMATED normal-regime demand for BLACKOUT and RECOVERY hours (research series D).
    estimate = reference(label) * level, level = actual / reference over the LEVEL_HOURS hours before
    the first flagged hour of the day (known before the event). Returns a copy of `table` with
    columns expected (NaN where not flagged) and curtailed_estimate = actual - expected."""
    wide = _wide(frame)
    flat = wide.to_numpy().ravel()
    out = table.copy()
    out["expected"] = np.nan
    flagged = out.regime.isin(["BLACKOUT", "RECOVERY"]).to_numpy()
    refs = out.reference.to_numpy()
    for day, rows in out[flagged].groupby("source_date"):
        first = int(rows.index.min())  # flat position of the first flagged hour
        before = np.arange(max(first - LEVEL_HOURS, 0), first)
        normal_before = before[out.regime.to_numpy()[before] == "NORMAL"]
        ref_before = refs[normal_before]
        ok = np.isfinite(ref_before)
        level = flat[normal_before][ok].sum() / ref_before[ok].sum() if ok.any() else 1.0
        out.loc[rows.index, "expected"] = refs[rows.index] * level
    actual = flat
    out["actual"] = actual
    out["curtailed_estimate"] = np.where(flagged, actual - out.expected.to_numpy(), np.nan)
    out["series_note"] = np.where(flagged, "expected = ESTIMATE (not actual)", "")
    return out


def research_series(frame, table):
    """Values with flagged hours replaced by their ESTIMATE (method D). Never written over actuals."""
    est = expected_normal(frame, table)
    values = est.actual.to_numpy().copy()
    flagged = est.expected.notna().to_numpy()
    values[flagged] = est.expected.to_numpy()[flagged]
    return values, flagged
