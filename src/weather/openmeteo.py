"""Open-Meteo weather for Georgian regions (free API, no key).

Three endpoints, kept apart because they answer different questions:
- "archive": ERA5-based reanalysis (observed-like). For history and sensitivity only: it was
  NOT available at forecast time, so using it as a forecast input leaks future information.
- "historical_forecast": a continuous series stitched from the first hours of successive
  model runs. Also not a day-ahead vintage.
- "previous_runs": the value forecast `N` days before (`temperature_2m_previous_dayN`).
  This is the closest free stand-in for a weather forecast available at a D-1 cutoff; the
  exact run time behind each value is not stated per value, so it is an approximation.

Times are requested in Asia/Tbilisi (UTC+4, no DST since 2005). Responses are cached as JSON
under data/weather/ (ignored by Git). Open-Meteo's free API is for non-commercial use under
CC BY 4.0 attribution; any official or commercial use needs the owner's decision first.
"""
from datetime import date
import json
from pathlib import Path
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
CACHE = ROOT / "data/weather"
TZ = "Asia/Tbilisi"
ENDPOINTS = {
    "archive": "https://archive-api.open-meteo.com/v1/archive",
    "historical_forecast": "https://historical-forecast-api.open-meteo.com/v1/forecast",
    "previous_runs": "https://previous-runs-api.open-meteo.com/v1/forecast",
}
VARIABLES = ("temperature_2m", "relative_humidity_2m")
ATTRIBUTION = "Weather data by Open-Meteo.com (CC BY 4.0)"

# Approximate city-centre coordinates (public geography). The weather grid is ~10-25 km,
# so a few km of error does not matter. Zestaponi is listed because of its large industrial load.
REGIONS = {
    "tbilisi": ("Tbilisi", "თბილისი", 41.7151, 44.8271),
    "rustavi": ("Rustavi", "რუსთავი", 41.5495, 44.9930),
    "kutaisi": ("Kutaisi", "ქუთაისი", 42.2679, 42.6946),
    "batumi": ("Batumi", "ბათუმი", 41.6168, 41.6367),
    "zugdidi": ("Zugdidi", "ზუგდიდი", 42.5088, 41.8709),
    "poti": ("Poti", "ფოთი", 42.1462, 41.6719),
    "gori": ("Gori", "გორი", 41.9842, 44.1158),
    "telavi": ("Telavi", "თელავი", 41.9198, 45.4733),
    "akhaltsikhe": ("Akhaltsikhe", "ახალციხე", 41.6390, 42.9826),
    "zestaponi": ("Zestaponi", "ზესტაფონი", 42.1100, 43.0300),
}


def params(region, start, end, endpoint, variables=VARIABLES, lead_days=1):
    _, _, lat, lon = REGIONS[region]
    names = list(variables)
    if endpoint == "previous_runs":
        names = [f"{v}_previous_day{lead_days}" for v in variables]
    return {"latitude": lat, "longitude": lon, "start_date": str(start), "end_date": str(end),
            "hourly": ",".join(names), "timezone": TZ}


def url(region, start, end, endpoint="archive", variables=VARIABLES, lead_days=1):
    return f"{ENDPOINTS[endpoint]}?{urlencode(params(region, start, end, endpoint, variables, lead_days))}"


def _cache_path(cache, region, start, end, endpoint, variables, lead_days):
    tag = f"{endpoint}{lead_days if endpoint == 'previous_runs' else ''}"
    return Path(cache) / tag / f"{region}_{start}_{end}_{'-'.join(variables)}.json"


def fetch(region, start, end, endpoint="archive", variables=VARIABLES, lead_days=1, cache=CACHE,
          opener=urlopen, retries=3):
    """Hourly series {"time": [...], variable: [...]} with variables named without the
    previous_dayN suffix. Cached; a failed request raises RuntimeError after `retries`."""
    path = _cache_path(cache, region, start, end, endpoint, variables, lead_days)
    if path.exists():
        payload = json.loads(path.read_text())
    else:
        target = url(region, start, end, endpoint, variables, lead_days)
        last = None
        for attempt in range(retries):
            try:
                with opener(Request(target, headers={"User-Agent": "demandcast-research"}), timeout=60) as resp:
                    payload = json.loads(resp.read())
                break
            except Exception as exc:  # network or HTTP error: back off and retry
                last = exc
                time.sleep(2 ** attempt)
        else:
            raise RuntimeError(f"Open-Meteo {endpoint} {region} {start}..{end}: {type(last).__name__}")
        if payload.get("error"):
            raise RuntimeError(f"Open-Meteo {endpoint}: {payload.get('reason')}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload))
    hourly = payload["hourly"]
    out = {"time": hourly["time"]}
    for v in variables:
        key = f"{v}_previous_day{lead_days}" if endpoint == "previous_runs" else v
        out[v] = hourly[key]
    return out


def frame(regions, start, end, endpoint="archive", lead_days=1, **kw):
    """Long table: time (Tbilisi local), region, temperature_2m, relative_humidity_2m."""
    import pandas as pd
    parts = []
    for region in regions:
        series = fetch(region, start, end, endpoint, lead_days=lead_days, **kw)
        part = pd.DataFrame(series)
        part["time"] = pd.to_datetime(part["time"])
        part["region"] = region
        parts.append(part)
    return pd.concat(parts, ignore_index=True)


def coverage(table, variable="temperature_2m"):
    """Share of hours with a value, per region and year."""
    t = table.assign(year=table["time"].dt.year, present=table[variable].notna())
    return t.groupby(["region", "year"]).present.mean().unstack("year")


def years_range(first, last):
    return date(first, 1, 1), date(last, 12, 31)
