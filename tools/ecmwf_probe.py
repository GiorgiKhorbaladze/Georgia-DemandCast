"""Small, rate-safe probe of ECMWF IFS coverage on Open-Meteo (Issue #55, stage 1).

At most 1 + 2*len(DATES) = 15 requests: one day, Tbilisi only, six variables each.
Reports, per endpoint and sample date, how many of the 24 hourly values are non-null per
variable. A rate-limit or HTTP error is recorded as such; it is not counted as missing data.
Usage: python tools/ecmwf_probe.py [report.json]
"""
import json
import sys
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.weather.ecmwf import MODEL, META_URL, VARIABLES, UA  # noqa: E402
from src.weather.openmeteo import ENDPOINTS, REGIONS, TZ  # noqa: E402

DATES = ("2021-06-01", "2022-06-01", "2023-06-01", "2024-03-01", "2024-06-01", "2025-06-01", "2026-12-01")


def request(url, opener=urlopen):
    try:
        with opener(Request(url, headers=UA), timeout=30) as r:
            data = json.loads(r.read())
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    if isinstance(data, dict) and data.get("error"):
        return {"error": str(data.get("reason"))[:160]}
    return data


def probe(opener=urlopen):
    _, _, lat, lon = REGIONS["tbilisi"]
    out = {"model": MODEL, "city": "tbilisi", "meta": request(META_URL, opener), "samples": []}
    out["meta"].pop("crs_wkt", None)
    for day in DATES:
        for endpoint in ("previous_runs", "historical_forecast"):
            names = [f"{v}_previous_day1" if endpoint == "previous_runs" else v for v in VARIABLES]
            url = ENDPOINTS[endpoint] + "?" + urlencode({"latitude": lat, "longitude": lon, "start_date": day,
                                                         "end_date": day, "hourly": ",".join(names),
                                                         "models": MODEL, "timezone": TZ})
            data = request(url, opener)
            row = {"date": day, "endpoint": endpoint}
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
