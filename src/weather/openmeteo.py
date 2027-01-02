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


PAUSE = 2.0          # seconds between uncached requests (free API; stay well under its limits)


def _covering(cache, region, start, end, endpoint, variables, lead_days):
    """An already cached file (any span) that covers start..end, or None."""
    folder = Path(cache) / f"{endpoint}{lead_days if endpoint == 'previous_runs' else ''}"
    suffix = f"_{'-'.join(variables)}.json"
    for f in sorted(folder.glob(f"{region}_*{suffix}")) if folder.exists() else []:
        parts = f.name[len(region) + 1:-len(suffix)].split("_")
        if len(parts) == 2 and parts[0] <= str(start) and parts[1] >= str(end):
            return parts
    return None


def fetch_chunked(region, start, end, endpoint="archive", variables=VARIABLES, lead_days=1, cache=CACHE,
                  opener=urlopen, retries=3, sleep=time.sleep, fetcher=None):
    """fetch() in calendar-year chunks: each chunk is cached on its own (or served from a cached file
    that already covers it), uncached requests are spaced by PAUSE seconds, and a chunk that still
    fails is left MISSING (NaN), never filled. Returns (series, failed [(start, end, reason)])."""
    import datetime as dt
    fetcher = fetcher or fetch
    start, end = dt.date.fromisoformat(str(start)), dt.date.fromisoformat(str(end))
    out, failed, first = {"time": []}, [], True
    for v in variables:
        out[v] = []
    y = start.year
    while y <= end.year:
        a, b = max(start, dt.date(y, 1, 1)), min(end, dt.date(y, 12, 31))
        cover = _covering(cache, region, a, b, endpoint, variables, lead_days)
        try:
            if cover:
                whole = fetcher(region, cover[0], cover[1], endpoint, variables, lead_days, cache=cache, opener=opener)
                keep = [i for i, t in enumerate(whole["time"]) if str(a) <= t[:10] <= str(b)]
                part = {k: [whole[k][i] for i in keep] for k in whole}
            else:
                if not first:
                    sleep(PAUSE)
                first = False
                part = fetcher(region, a, b, endpoint, variables, lead_days, cache=cache, opener=opener, retries=retries)
        except Exception as exc:
            failed.append((str(a), str(b), str(exc)))
            hours = [(dt.datetime.combine(a, dt.time()) + dt.timedelta(hours=k)).strftime("%Y-%m-%dT%H:%M")
                     for k in range(((b - a).days + 1) * 24)]
            part = {"time": hours, **{v: [None] * len(hours) for v in variables}}
        for k in out:
            out[k].extend(part[k])
        y += 1
    return out, failed


def frame(regions, start, end, endpoint="archive", lead_days=1, **kw):
    """Long table: time (Tbilisi local), region, temperature_2m, relative_humidity_2m."""
    import pandas as pd
    parts = []
    failed_all = []
    for region in regions:
        series, failed = fetch_chunked(region, start, end, endpoint, lead_days=lead_days, **kw)
        failed_all += [(region,) + f for f in failed]
        part = pd.DataFrame(series)
        part["time"] = pd.to_datetime(part["time"])
        part["region"] = region
        parts.append(part)
    out = pd.concat(parts, ignore_index=True)
    out.attrs["failed_chunks"] = failed_all          # missing spans stay NaN; callers report coverage
    return out


def coverage(table, variable="temperature_2m"):
    """Share of hours with a value, per region and year."""
    t = table.assign(year=table["time"].dt.year, present=table[variable].notna())
    return t.groupby(["region", "year"]).present.mean().unstack("year")


def years_range(first, last):
    return date(first, 1, 1), date(last, 12, 31)
