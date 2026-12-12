"""Derived, aggregate results the dashboard can show next to the archive (never raw workbooks).

A results folder holds files written by `python -m src.results_bundle`:
    tournament_validation.json, tournament_test.json   forecast tournament metrics
    forecasts_<period>_<horizon>.csv                   backtest forecasts per (cutoff, target)
    weather_sensitivity.json, daily_temperature.csv    Open-Meteo temperature sensitivity
    bundle.json                                        what was built, when, from which archive hash

Where it is read from, in this order:
1. the private store, if `[private_store]` sets `results_prefix` (same credentials, read-only);
2. a local folder: DEMANDCAST_RESULTS, else data/results (ignored by Git).
Nothing is fetched from public hosts. Missing files simply mean "not available".
"""
import hashlib
import io
import json
from os import environ
from pathlib import Path

import pandas as pd

from src import datasource

ROOT = Path(__file__).resolve().parents[1]
LOCAL_DEFAULT = ROOT / "data/results"
PERIODS = ("validation", "test", "test2026")
HORIZONS = ("rolling24", "day_ahead", "d7", "d30")
JSON_FILES = ["bundle.json", "weather_sensitivity.json", "test2026_split.json"] + [f"tournament_{p}.json" for p in PERIODS]
CSV_FILES = ["daily_temperature.csv"] + [f"forecasts_{p}_{h}.csv" for p in PERIODS for h in HORIZONS]


def local_dir(env=None):
    env = environ if env is None else env
    return Path(env.get("DEMANDCAST_RESULTS", LOCAL_DEFAULT))


def _store_reader(config, opener):
    prefix = str(config.get("results_prefix", ""))
    if not prefix:
        return None

    def read(name):
        sub = {k: v for k, v in config.items() if k != "sha256"}  # the pin is for the archive only
        if config.get("kind") == "s3":
            sub["key"] = prefix + name
        else:
            sub["url"] = prefix + name
        try:
            text, _ = datasource.fetch_store(sub, opener)
            return text
        except datasource.SourceError as exc:
            if exc.detail == "HTTP 404":
                return None
            raise
    return read


def _local_reader(folder):
    def read(name):
        path = folder / name
        if path.exists():
            return path.read_text(encoding="utf-8")
        gz = folder / (name + ".gz")
        if gz.exists():
            import gzip
            return gzip.decompress(gz.read_bytes()).decode("utf-8")
        return None
    return read


def load(secrets=None, env=None, opener=datasource.urlopen):
    """Return (results dict, problems). Keys: file names without extension -> parsed object."""
    config = datasource.store_config(secrets)
    reader = _store_reader(config, opener) if config else None
    origin = "private_store" if reader else "local"
    reader = reader or _local_reader(local_dir(env))
    results, problems = {"_origin": origin}, []
    digest = hashlib.sha256()  # whole-bundle identity: file names and exact texts, in a fixed order
    for name in JSON_FILES + CSV_FILES:
        try:
            text = reader(name)
        except datasource.SourceError as exc:
            problems.append((name, exc.reason, exc.detail))
            continue
        if text is None:
            continue
        digest.update(name.encode() + b"\0" + text.encode("utf-8") + b"\0")
        key = name.rsplit(".", 1)[0]
        try:
            results[key] = json.loads(text) if name.endswith(".json") else pd.read_csv(io.StringIO(text))
        except (ValueError, pd.errors.ParserError):
            problems.append((name, "schema", ""))
    if len(results) > 1:  # something was read
        results["_sha256"] = digest.hexdigest()
    return results, problems


def has(results, key):
    return key in results and results[key] is not None
