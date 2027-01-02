"""Append-only registry of issued (prospective) forecasts, kept apart from backtests.

STATUS: prospective SCORING IS DISABLED. `evaluate()` refuses to score until a trusted, durable
store with authenticated issuance and actual-receipt provenance exists (CENTRAL decision; no
external store may be activated now). What exists is the validated write path and a verifying
reader, so a later activation starts from a sound format.

Format: one JSON line per COMPLETE batch (never per value), so a batch is stored whole or not at
all. Each line carries:
    run_id (uuid4, one per issue call), issued_at (UTC clock at the call; no back-dating),
    model, model_version, horizon, input_cutoff {date, label}, weather_vintage,
    targets [[date, label], ...], values [...], sha256 of the canonical batch content.
Writes take an exclusive file lock, append one line with a single write, flush and fsync.
A line cut short by an interrupted write fails to parse or fails its checksum and is reported,
never used. Concurrent writers are serialised by the lock.

Strict validation (CENTRAL 2026-12-12):
- hour labels are Python ints 1-24 (no coercion: "12", 12.0 and True are refused);
- dates are ISO "YYYY-MM-DD" strings or datetime.date (no time component);
- exact target grids: day_ahead = labels 1-24 of ONE target day after the cutoff day;
  rolling24 / d7 / d30 = the 24 / 168 / 720 consecutive positions right after the cutoff;
- issue is refused if the stated input cutoff has not ended, if the first target's hour had
  already ended (retroactive; rolling24's first target is the hour in progress), or, for
  Day-Ahead, after D-1 17:00:00 local (Tbilisi UTC+4), inclusive: 17:00:00 is accepted, any later
  instant refused. Owner-confirmed decision time (Source-Discovery 4b); db/008 applies it in the database.
- The 12-month (annual, monthly sums) horizon is NOT supported by this registry.
No production model is selected; nothing schedules issues; nothing is tuned on 2025.
The file is private (data/forecasts/registry.jsonl, ignored by Git).
"""
import datetime as dt
import fcntl
import hashlib
import json
import os
import uuid
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DEFAULT = ROOT / "data/forecasts/registry.jsonl"
TBILISI_UTC_OFFSET_HOURS = 4  # Georgia has no daylight saving time
BATCH_SIZE = {"rolling24": 24, "day_ahead": 24, "d7": 7 * 24, "d30": 30 * 24}
UNSUPPORTED = {"m12": "the 12-month (monthly sums) horizon is not supported by this registry"}
FORECAST_ONLY = {"day_ahead"}  # routes that may hold no target already started at issue
DECISION = {"day_ahead": (1, 17)}  # (days before the target day, local hour); issued_at <= D-1 17:00:00 Tbilisi, inclusive (owner-confirmed; db/008)
SCORING_ENABLED = False


class ProspectiveScoringDisabled(RuntimeError):
    pass


def model_version(name, params, code_sha):
    """A stable identifier: model name, code commit and a hash of the parameters."""
    blob = json.dumps(params, sort_keys=True, default=str).encode()
    return f"{name}@{code_sha[:12]}+{hashlib.sha256(blob).hexdigest()[:8]}"


# ---------- strict values ----------

def _label(value, what="hour label"):
    if type(value) is not int or not 1 <= value <= 24:  # bool and float are refused on purpose
        raise ValueError(f"{what} must be an int 1-24, got {value!r}")
    return value


def _date(value, what="date"):
    if type(value) is dt.date:
        return value
    if isinstance(value, str) and len(value) == 10:
        try:
            parsed = dt.date.fromisoformat(value)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.isoformat() == value:
            return parsed
    raise ValueError(f"{what} must be 'YYYY-MM-DD' or a date without time, got {value!r}")


def _position(date, label):
    return date.toordinal() * 24 + label - 1


def _from_position(pos):
    return dt.date.fromordinal(pos // 24), pos % 24 + 1


def _utc(moment):
    if moment.tzinfo is None:
        raise ValueError("the clock must be timezone-aware")
    return moment.astimezone(dt.timezone.utc)


def label_start_utc(date, label):
    """Conservative start of an hour label: local midnight + (label - 1) h, Tbilisi UTC+4."""
    local = dt.datetime.combine(date, dt.time()) + dt.timedelta(hours=label - 1)
    return (local - dt.timedelta(hours=TBILISI_UTC_OFFSET_HOURS)).replace(tzinfo=dt.timezone.utc)


def label_end_utc(date, label):
    return label_start_utc(date, label) + dt.timedelta(hours=1)


def decision_utc(horizon, target_day):
    if horizon not in DECISION:
        return None
    days, hour = DECISION[horizon]
    local = dt.datetime.combine(target_day - dt.timedelta(days=days), dt.time(hour))
    return (local - dt.timedelta(hours=TBILISI_UTC_OFFSET_HOURS)).replace(tzinfo=dt.timezone.utc)


def expected_grid(horizon, cutoff, targets):
    """The exact target grid for the horizon; raises if `targets` is not it."""
    if horizon in UNSUPPORTED:
        raise ValueError(UNSUPPORTED[horizon])
    if horizon not in BATCH_SIZE:
        raise ValueError(f"unknown horizon {horizon!r}")
    n = BATCH_SIZE[horizon]
    if len(targets) != n:
        raise ValueError(f"{horizon} needs a complete batch of {n} targets, got {len(targets)}")
    if horizon == "day_ahead":
        day = targets[0][0]
        grid = [(day, label) for label in range(1, 25)]
        if day <= cutoff[0]:
            raise ValueError("day_ahead targets one whole day after the cutoff day")
    else:
        start = _position(*cutoff) + 1
        grid = [_from_position(p) for p in range(start, start + n)]
    if targets != grid:
        raise ValueError(f"{horizon} targets are not the exact grid (first expected {grid[0]}, got {targets[0]})")
    return grid


def timing(issued, targets):
    """Per target: 'nowcast' if the target hour had already started when the batch was issued (the
    hour in progress), else 'forecast'. Forecast-only performance excludes nowcast targets."""
    return ["nowcast" if issued >= label_start_utc(*t) else "forecast" for t in targets]


def forecast_positions(batch):
    """Indexes of the batch's forecast (not nowcast) targets: the only ones forecast metrics may use."""
    return [i for i, kind in enumerate(batch["timing"]) if kind == "forecast"]


def _canonical(batch):
    keys = ("run_id", "issued_at", "model", "model_version", "horizon", "input_cutoff", "weather_vintage",
            "targets", "timing", "values")
    return json.dumps({k: batch[k] for k in keys}, sort_keys=True, separators=(",", ":")).encode()


def check_batch(batch, at=None):
    """'' if a stored batch is complete, consistent and prospective; else the reason it is not."""
    try:
        if hashlib.sha256(_canonical(batch)).hexdigest() != batch.get("sha256"):
            return "checksum"
        uuid.UUID(batch["run_id"])
        issued = dt.datetime.strptime(batch["issued_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        cutoff = (_date(batch["input_cutoff"]["date"]), _label(batch["input_cutoff"]["label"]))
        targets = [(_date(d), _label(h)) for d, h in batch["targets"]]
        values = batch["values"]
        if len(values) != len(targets) or not all(type(v) in (int, float) and np.isfinite(v) for v in values):
            return "values"
        expected_grid(batch["horizon"], cutoff, targets)
    except (KeyError, TypeError, ValueError) as exc:
        return f"invalid: {exc}"
    if label_end_utc(*cutoff) > issued:
        return "cutoff_after_issue"
    if issued >= label_end_utc(*targets[0]):
        # the first target's actual was already complete: retroactive. (rolling24's first target is
        # the hour in progress at issue, as in the backtest; the cutoff's end is that hour's start)
        return "issued_after_target_ended"
    if batch.get("timing") != timing(issued, targets):
        return "timing_mismatch"
    if batch["horizon"] in FORECAST_ONLY and "nowcast" in batch["timing"]:
        return "target_already_started"
    decision = decision_utc(batch["horizon"], targets[0][0])
    if decision is not None and issued > decision:
        return "issued_after_decision_time"
    if at is not None and issued > _utc(at):
        return "issued_in_the_future"
    return ""


# ---------- write ----------

def issue(path, model, version, cutoff, targets, values, horizon, weather_vintage="none", clock=None):
    """Validate and append ONE complete batch as one line. Returns the stored batch.
    `clock` (tests only) returns a timezone-aware now; issued_at is never taken from the caller."""
    now = _utc(clock() if clock else dt.datetime.now(dt.timezone.utc))
    if not isinstance(targets, (list, tuple)) or not isinstance(values, (list, tuple)):
        raise ValueError("targets and values must be lists")
    if len(targets) != len(values):
        raise ValueError(f"{len(targets)} targets but {len(values)} values")
    cutoff = (_date(cutoff[0], "cutoff date"), _label(cutoff[1], "cutoff label"))
    parsed = [(_date(d), _label(h)) for d, h in targets]
    if len(set(parsed)) != len(parsed):
        raise ValueError("duplicate targets in the batch")
    if not all(type(v) in (int, float) and np.isfinite(v) for v in values):
        raise ValueError("forecast values must be finite numbers")
    expected_grid(horizon, cutoff, parsed)
    batch = {"run_id": str(uuid.uuid4()), "issued_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "model": str(model),
             "model_version": str(version), "horizon": horizon,
             "input_cutoff": {"date": cutoff[0].isoformat(), "label": cutoff[1]},
             "weather_vintage": str(weather_vintage),
             "targets": [[d.isoformat(), h] for d, h in parsed],
             "timing": timing(now.replace(microsecond=0), parsed), "values": [float(v) for v in values]}
    batch["sha256"] = hashlib.sha256(_canonical(batch)).hexdigest()
    reason = check_batch(batch)
    decision = decision_utc(horizon, parsed[0][0]) if horizon in DECISION else None
    if not reason and decision is not None and now > decision:
        reason = "issued_after_decision_time"  # full-precision clock: issued_at is stored to the second
    if reason:
        raise ValueError(f"not a prospective forecast: {reason}")
    line = (json.dumps(batch, sort_keys=True) + "\n").encode()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if os.fstat(fd).st_size and _last_byte(path) != b"\n":
            os.write(fd, b"\n")  # seal a line cut short by an interrupted write; it stays invalid
        written = os.write(fd, line)
        if written != len(line):
            raise OSError("short write")
        os.fsync(fd)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    return batch


def _last_byte(path):
    with open(path, "rb") as handle:
        handle.seek(-1, os.SEEK_END)
        return handle.read(1)


# ---------- read ----------

def read(path, at=None):
    """(valid batches, rejected [(line number, reason)]). Every line is re-checked."""
    path = Path(path)
    valid, rejected = [], []
    if not path.exists():
        return valid, rejected
    for number, raw in enumerate(path.read_bytes().split(b"\n"), 1):
        if not raw.strip():
            continue
        try:
            batch = json.loads(raw)
        except ValueError:
            rejected.append((number, "unparsable (interrupted write?)"))
            continue
        reason = check_batch(batch, at) if isinstance(batch, dict) else "not an object"
        (rejected.append((number, reason)) if reason else valid.append(batch))
    return valid, rejected


def evaluate(path, frame):
    """Prospective scoring is disabled until a trusted durable store with authenticated issuance and
    actual-receipt provenance exists (CENTRAL 2026-12-12). Use read() to verify stored batches."""
    if not SCORING_ENABLED:
        raise ProspectiveScoringDisabled(
            "prospective scoring is disabled: no trusted durable store with authenticated issuance "
            "and actual-receipt provenance exists yet")
    raise NotImplementedError
