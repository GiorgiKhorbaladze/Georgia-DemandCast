"""ECMWF IFS forecast vintages for five cities via Open-Meteo (research / shadow only).

Issue #55, stage 1. Nothing here feeds a model or the champion; no DB table is touched.

Three times are kept apart for every snapshot:
- issued_utc:   ECMWF IFS run initialisation time, from Open-Meteo's model metadata
                (``last_run_initialisation_time``), read right before the forecast request;
- received_utc: when this collector received the forecast;
- valid times:  the hourly ``time`` grid (Asia/Tbilisi local, UTC+4) each value is valid for.
Open-Meteo does not attach the run time to each value. A run that updates between the
metadata read and the forecast request is detected by reading the metadata again afterwards;
such a snapshot is flagged ``issued_uncertain`` rather than guessed.

Storage: append-only JSON lines under data/weather/ecmwf/ (ignored by Git), one line per
snapshot, deduplicated by the sha256 of the forecast payload. No DB migration.

Use: free Open-Meteo API for non-commercial research, authorized by the owner (decision
2026-12-31, attestation 2027-01-01; docs/Source-Discovery.md sections 4c and 7). Data CC BY 4.0,
attribution required. Commercial or official use needs a new owner review.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from src.weather.openmeteo import REGIONS, TZ

ROOT = Path(__file__).resolve().parents[2]
STORE = ROOT / "data/weather/ecmwf"
MODEL = "ecmwf_ifs025"
CITIES = ("tbilisi", "rustavi", "kutaisi", "batumi", "zugdidi")
VARIABLES = ("temperature_2m", "relative_humidity_2m", "apparent_temperature",
             "shortwave_radiation", "wind_speed_10m", "cloud_cover")
UNITS = {"temperature_2m": ("°C", -60, 60), "relative_humidity_2m": ("%", 0, 100),
         "apparent_temperature": ("°C", -80, 70), "shortwave_radiation": ("W/m²", 0, 1500),
         "wind_speed_10m": ("km/h", 0, 400), "cloud_cover": ("%", 0, 100)}
META_URL = f"https://api.open-meteo.com/data/{MODEL}/static/meta.json"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
ATTRIBUTION = "Weather data: ECMWF IFS via Open-Meteo.com"  # CC BY 4.0, https://open-meteo.com/en/license
UA = {"User-Agent": "demandcast-research"}


def forecast_url(days=7):
    return FORECAST_URL + "?" + urlencode({
        "latitude": ",".join(str(REGIONS[c][2]) for c in CITIES),
        "longitude": ",".join(str(REGIONS[c][3]) for c in CITIES),
        "hourly": ",".join(VARIABLES), "models": MODEL, "timezone": TZ, "forecast_days": days,
    }, safe=",")


def _get(url, opener):
    with opener(Request(url, headers=UA), timeout=30) as resp:
        data = json.loads(resp.read())
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"Open-Meteo: {data.get('reason')}")
    return data


def run_time(meta):
    t = meta.get("last_run_initialisation_time")
    if type(t) is not int or t <= 0:
        raise ValueError("model metadata lacks last_run_initialisation_time")
    return datetime.fromtimestamp(t, timezone.utc)


def validate(data, hours=168):
    """Five locations in CITIES order; each with exactly `hours` hourly steps, consecutive one
    hour apart, and the same time grid for every city; Tbilisi local; every variable present.
    Values may be null (end of the IFS horizon); non-null values must be finite and in range.
    Returns the number of null values."""
    if not isinstance(data, list) or len(data) != len(CITIES):
        raise ValueError("expected one response per city")
    nulls = 0
    grid = data[0]["hourly"]["time"] if isinstance(data[0], dict) and "hourly" in data[0] else None
    if not isinstance(grid, list) or len(grid) != hours:
        raise ValueError(f"expected exactly {hours} hourly steps")
    steps = [datetime.fromisoformat(t) for t in grid]
    if any(b - a != timedelta(hours=1) for a, b in zip(steps, steps[1:])):
        raise ValueError("time grid is not consecutive hourly")
    for city, row in zip(CITIES, data):
        _, _, lat, lon = REGIONS[city]
        if abs(row["latitude"] - lat) > .25 or abs(row["longitude"] - lon) > .25:
            raise ValueError(f"wrong location for {city}")
        if row.get("utc_offset_seconds") != 14400:
            raise ValueError("unexpected time zone")
        hourly, units = row["hourly"], row["hourly_units"]
        if hourly.get("time") != grid:
            raise ValueError(f"{city}: time grid differs from the other cities")
        n = hours
        for key in VARIABLES:
            unit, low, high = UNITS[key]
            values = hourly.get(key)
            if units.get(key) != unit or not isinstance(values, list) or len(values) != n:
                raise ValueError(f"{city} {key}: missing, wrong unit or wrong length")
            for v in values:
                if v is None:
                    nulls += 1
                elif type(v) not in (int, float) or not isfinite(v) or not low <= v <= high:
                    raise ValueError(f"{city} {key}: value out of range")
    return nulls


def snapshot(opener=urlopen, now=None, days=7):
    """One validated snapshot dict. Raises on any failure (caller decides; nothing is stored)."""
    before = run_time(_get(META_URL, opener))
    data = _get(forecast_url(days), opener)
    received = now or datetime.now(timezone.utc)
    after = run_time(_get(META_URL, opener))
    nulls = validate(data, days * 24)
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return {"model": MODEL, "cities": list(CITIES), "variables": list(VARIABLES),
            "issued_utc": before.isoformat(), "issued_uncertain": before != after,
            "received_utc": received.isoformat(), "valid_tz": TZ,
            "valid_first": data[0]["hourly"]["time"][0], "valid_last": data[0]["hourly"]["time"][-1],
            "null_values": nulls, "source": forecast_url(days), "attribution": ATTRIBUTION,
            "payload_sha256": sha256(raw.encode()).hexdigest(), "data": data}


def store(snap, root=STORE):
    """Append once per payload hash; returns True if written. Never rewrites earlier lines."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{snap['received_utc'][:7]}.jsonl"
    seen = root / "seen.txt"
    hashes = set(seen.read_text().split()) if seen.exists() else set()
    if snap["payload_sha256"] in hashes:
        return False
    with path.open("a") as f:
        f.write(json.dumps(snap, sort_keys=True, separators=(",", ":")) + "\n")
    with seen.open("a") as f:
        f.write(snap["payload_sha256"] + "\n")
    return True


def collect(root=STORE, opener=urlopen):
    """Shadow collection step: a failure is reported and leaves earlier snapshots untouched."""
    try:
        snap = snapshot(opener)
    except Exception as exc:
        print("ECMWF IFS unavailable:", type(exc).__name__, str(exc)[:120])
        return None
    written = store(snap, root)
    print(json.dumps({k: snap[k] for k in ("issued_utc", "issued_uncertain", "received_utc",
                                           "valid_first", "valid_last", "null_values")} | {"written": written}))
    return snap


if __name__ == "__main__":
    collect()
