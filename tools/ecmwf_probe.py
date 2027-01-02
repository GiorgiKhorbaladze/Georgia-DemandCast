"""Small, rate-safe probe of ECMWF IFS coverage on Open-Meteo (Issue #55, stage 1).

At most 1 + 2*len(DATES) = 15 requests: one day, Tbilisi only, six variables each.
Reports, per endpoint and sample date, how many of the 24 hourly values are non-null per
variable. A rate-limit or HTTP error is recorded as such; it is not counted as missing data.

Rate limit: requests are spaced PAUSE seconds apart. On HTTP 429 the probe waits Retry-After
(capped at MAX_WAIT; RETRY_WAIT when absent) and retries once; after STOP_AFTER consecutive 429s
the remaining samples are not requested and are recorded as "not requested (rate limit)".
Unrequested samples are not coverage evidence either way.
Usage: python tools/ecmwf_probe.py [report.json]
"""
import json
import sys
import time
from urllib.error import HTTPError
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.weather.ecmwf import MODEL, META_URL, VARIABLES, UA  # noqa: E402
from src.weather.openmeteo import ENDPOINTS, REGIONS, TZ  # noqa: E402

PAUSE, RETRY_WAIT, MAX_WAIT, STOP_AFTER = 2.0, 10.0, 30.0, 3
DATES = ("2021-06-01", "2022-06-01", "2023-06-01", "2024-03-01", "2024-06-01", "2025-06-01", "2026-12-01")


def _once(url, opener):
    try:
        with opener(Request(url, headers=UA), timeout=30) as r:
            data = json.loads(r.read())
    except HTTPError as exc:
        if exc.code == 429:
            return {"error": "HTTP 429: rate limited", "rate_limited": True,
                    "retry_after": (exc.headers or {}).get("Retry-After")}
        return {"error": f"HTTPError: {str(exc)[:120]}"}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    if isinstance(data, dict) and data.get("error"):
        return {"error": str(data.get("reason"))[:160]}
    return data


def _wait(retry_after):
    try:
        return min(MAX_WAIT, max(0.0, float(retry_after)))
    except (TypeError, ValueError):
        return RETRY_WAIT


def request(url, opener=urlopen, sleep=time.sleep):
    """One request; on 429, wait as the server asks (capped) and retry once."""
    data = _once(url, opener)
    if data.get("rate_limited"):
        sleep(_wait(data.get("retry_after")))
        data = _once(url, opener)
        data["attempts"] = 2
    return data


def probe(opener=urlopen, sleep=time.sleep):
    _, _, lat, lon = REGIONS["tbilisi"]
    out = {"model": MODEL, "city": "tbilisi", "meta": request(META_URL, opener, sleep), "samples": [],
           "pacing_seconds": PAUSE}
    limited = 0
    out["meta"].pop("crs_wkt", None)
    for day in DATES:
        for endpoint in ("previous_runs", "historical_forecast"):
            names = [f"{v}_previous_day1" if endpoint == "previous_runs" else v for v in VARIABLES]
            url = ENDPOINTS[endpoint] + "?" + urlencode({"latitude": lat, "longitude": lon, "start_date": day,
                                                         "end_date": day, "hourly": ",".join(names),
                                                         "models": MODEL, "timezone": TZ})
            row = {"date": day, "endpoint": endpoint}
            if limited >= STOP_AFTER:
                row["error"] = "not requested (rate limit)"
                out["samples"].append(row)
                continue
            sleep(PAUSE)
            data = request(url, opener, sleep)
            limited = limited + 1 if data.get("rate_limited") else 0
            if data.get("rate_limited"):
                row["rate_limited"] = True
            if "error" in data:
                row["error"] = data["error"]
            else:
                h = data.get("hourly", {})
                row["non_null"] = {v: sum(x is not None for x in h.get(n) or []) for v, n in zip(VARIABLES, names)}
            out["samples"].append(row)
    return out


if __name__ == "__main__":
    report = probe()
    text = json.dumps(report, indent=1, ensure_ascii=False)
    print(text)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text)
