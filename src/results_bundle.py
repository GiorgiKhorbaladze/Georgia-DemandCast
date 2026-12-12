"""Build the dashboard's results folder from private research outputs (offline, research venv).

    python -m src.results_bundle --archive data/processed/demand.csv \
        --tournament data/forecasts/tournament --out data/results [--weather]

Writes only aggregates and backtest forecasts (no workbooks). The `actual` column keeps the
archive values exactly; model forecasts are rounded to 3 decimals for size. The folder is
private: keep it under data/ (ignored by Git) or upload it to the approved private store.
"""
import argparse
import gzip
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from src.archive import load

ROOT = Path(__file__).resolve().parents[1]


def build(archive, tournament=None, out=ROOT / "data/results", weather=False):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    data = Path(archive).read_bytes()
    frame = load(archive)
    bundle = {"built_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "archive_sha256": hashlib.sha256(data).hexdigest(),
              "series_start": str(frame.source_date.min().date()), "files": []}
    if tournament:
        tournament = Path(tournament)
        from src.results import HORIZONS, PERIODS
        for period in PERIODS:
            source = tournament / f"tournament_{period}.json"
            if source.exists():
                shutil.copyfile(source, out / source.name)
                bundle["files"].append(source.name)
            for horizon in HORIZONS:
                forecasts = tournament / f"forecasts_{period}_{horizon}.csv.gz"
                if forecasts.exists():
                    table = pd.read_csv(gzip.open(forecasts))
                    models = [c for c in table.columns if c not in ("cutoff", "target", "actual")]
                    table[models] = table[models].round(3)
                    name = f"forecasts_{period}_{horizon}.csv.gz"  # gzip: the loader reads name or name.gz
                    table.to_csv(out / name, index=False, compression="gzip")
                    bundle["files"].append(name)
        split = tournament / "test2026_split.json"
        if split.exists():
            shutil.copyfile(split, out / split.name)
            bundle["files"].append(split.name)
    if weather:
        from src.weather import analysis
        report, slopes = analysis.run(archive, out / "_weather")
        best = report["best_by_holdout_mae"]
        from src.weather import openmeteo
        start, end = openmeteo.years_range(2021, 2025)
        table = openmeteo.frame(list(openmeteo.REGIONS), start, end, "archive")
        temp = analysis.daily_temperature(table, report["weightings"][best]["weights"])
        temp.rename("temperature").rename_axis("date").reset_index().assign(
            date=lambda d: d.date.dt.date).to_csv(out / "daily_temperature.csv", index=False)
        report["yearly_slopes"] = {str(k): v for k, v in slopes.to_dict(orient="index").items()}
        (out / "weather_sensitivity.json").write_text(json.dumps(report, indent=2, default=float))
        shutil.rmtree(out / "_weather")
        bundle["files"] += ["weather_sensitivity.json", "daily_temperature.csv"]
    (out / "bundle.json").write_text(json.dumps(bundle, indent=2))
    return bundle


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build the dashboard results folder (private)")
    parser.add_argument("--archive", type=Path, default=ROOT / "data/processed/demand.csv")
    parser.add_argument("--tournament", type=Path)
    parser.add_argument("--weather", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / "data/results")
    args = parser.parse_args(argv)
    print(json.dumps(build(args.archive, args.tournament, args.out, args.weather), indent=2))


if __name__ == "__main__":
    main()
