"""2026 independent test by system regime and blackout-treatment comparison (research only).

    python -m src.forecast.blackout_study --archive <private demand.csv> --run <folder of the frozen
        test2026 run> --calibration <folder of the 2025 test run> --out <private folder>

Slices (by target hour) partition `full`: normal (NORMAL, not on an event day and not within 7 days
after one), event_day_normal (NORMAL hours on an event day), blackout, recovery, after7 (NORMAL hours
in the 7 days after an event day: lag contamination), suspected_anomaly (review flags). Each slice reports n pairs and origins.

Treatment D is an ORACLE SENSITIVITY only: the retrospective registry has no verifiable known_at /
receipt time, and flags and estimates are selected by hour position. D is excluded from deployable
performance and from model selection. Weather is the Open-Meteo previous_runs day-2 lead-time proxy,
without exact receipt provenance.
Regimes come from src.events (dates CONFIRMED by the owner, hour bounds are CANDIDATES from a ratio
rule). Every score is against ACTUAL values; the treatment changes only what the model learns from
(B, C) or reads as history (D). Outputs stay private; nothing here issues a forecast.
"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from src.archive import load
from src import events
from src.forecast.data import from_frame
from src.forecast.tournament import (HORIZONS, PERIODS, interval_coverage, interval_table, metrics, plan,
                                     run_model)

STUDY_MODELS = ("daily_naive", "weekly_naive", "ridge", "lightgbm")
STUDY_HORIZONS = ("rolling24", "day_ahead", "d7", "d30")
AFTER_DAYS = 7


def slices(series, table):
    """Boolean masks over flat positions."""
    regime = table.regime.to_numpy()
    if len(regime) != series.n:
        raise ValueError("regime table does not match the series")
    day = np.arange(series.n) // 24
    event_days = np.unique(day[np.isin(regime, ["BLACKOUT", "RECOVERY"])])
    after = np.zeros(series.n, bool)
    for d in event_days:
        after |= (day > d) & (day <= d + AFTER_DAYS)
    on_event_day = np.isin(day, event_days)
    normal = (regime == "NORMAL") & ~after & ~on_event_day
    masks = {"full": np.ones(series.n, bool), "normal": normal,
             "event_day_normal": (regime == "NORMAL") & on_event_day, "blackout": regime == "BLACKOUT",
             "recovery": regime == "RECOVERY", "after7": after & (regime == "NORMAL") & ~on_event_day,
             "suspected_anomaly": regime == "SUSPECTED_ANOMALY"}
    parts = sum(masks[k].astype(int) for k in masks if k != "full")
    if (parts != 1).any():
        raise ValueError("slices must partition the series")
    return masks


def sliced(actual, forecast, cutoffs, targets, masks, peak_by):
    out = {}
    for name, mask in masks.items():
        m = mask[targets]
        if not m.any():
            out[name] = {"n": 0, "origins": 0}
            continue
        point = metrics(actual[m], forecast[m])
        point["origins"] = int(len(np.unique(cutoffs[m & ~np.isnan(forecast)])))
        if name in ("full", "normal"):  # peaks need complete windows
            point.update({k: v for k, v in metrics(actual[m], forecast[m], cutoffs[m], targets[m], peak_by).items()
                          if k.startswith("peak")})
        out[name] = point
    return out


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--calibration", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--treatments", nargs="*", default=["A", "B", "C", "D"])
    args = parser.parse_args(argv)
    frame = load(args.archive)
    series = from_frame(frame)
    table = events.regimes(frame)
    masks = slices(series, table)
    research, flagged = events.research_series(frame, table)
    report = {"status": "RESEARCH - not an operational forecast; units UNCONFIRMED; blackout hour bounds are "
                        "CANDIDATES (ratio rule), dates CONFIRMED by owner",
              "treatment_D": "ORACLE SENSITIVITY: no known_at provenance for the event registry; excluded from "
                             "deployable performance and model selection",
              "slice_hours": {k: int(v[(series.dates >= PERIODS['test2026'][0]).repeat(24)].sum()) for k, v in masks.items()},
              "frozen": {}, "treatments": {}}
    first, last = PERIODS["test2026"]
    for hname in HORIZONS:
        path = args.run / f"forecasts_test2026_{hname}.csv.gz"
        if not path.exists():
            continue
        data = pd.read_csv(path)
        c, t, a = data.cutoff.to_numpy(), data.target.to_numpy(), data.actual.to_numpy()
        peak_by = "origin" if hname == "rolling24" else "day"
        cal = None
        cal_path = args.calibration / f"forecasts_test_{hname}.csv.gz" if args.calibration else None
        if cal_path and cal_path.exists():
            cal = pd.read_csv(cal_path)
        res = {}
        for model in data.columns[3:]:
            fc = data[model].to_numpy(dtype=float)
            res[model] = sliced(a, fc, c, t, masks, peak_by)
            if cal is not None and model in cal.columns:  # intervals calibrated on 2025, scored on 2026
                tab = interval_table(cal.actual.to_numpy(), cal[model].to_numpy(dtype=float), cal.target.to_numpy())
                res[model]["intervals"] = {s: interval_coverage(tab, a[masks[s][t]], fc[masks[s][t]], t[masks[s][t]])
                                           for s in ("full", "normal", "blackout", "recovery") if masks[s][t].any()}
        report["frozen"][hname] = res
    for hname in STUDY_HORIZONS:
        cutoffs, targets = plan(series, hname, first, last, 0, HORIZONS[hname].eval_stride)
        actual = series.values[targets]
        peak_by = "origin" if hname == "rolling24" else "day"
        report["treatments"][hname] = {}
        for treatment in args.treatments:
            source = series
            if treatment == "D":
                source = type(series)(series.dates, research)
            for model in STUDY_MODELS:
                if treatment in ("B", "C") and model.endswith("naive"):
                    continue  # no training step: B/C do not apply
                fc = run_model(source, hname, model, cutoffs, targets, 0, None, treatment,
                               flagged if treatment in ("B", "C") else None)
                key = f"{treatment}:{model}" + (" (oracle)" if treatment == "D" else "")
                report["treatments"][hname][key] = sliced(actual, fc, cutoffs, targets, masks, peak_by)
                print(hname, key, round(report["treatments"][hname][key]["full"]["mae"], 2), flush=True)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "blackout_study_2026.json").write_text(json.dumps(report, indent=2, default=float))
    est = events.expected_normal(frame, table)
    est[est.expected.notna()].to_csv(args.out / "expected_normal_estimates.csv", index=False)


if __name__ == "__main__":
    main()
