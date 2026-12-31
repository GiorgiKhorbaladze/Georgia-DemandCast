"""Display-only fill of today's recent complete hours straight from GSE (read-only, no storage).

When the store lags (late GitHub runs), the overview chart's Actual line would stop at the last
stored hour. This fetches the 3-minute files of at most MAX_HOURS complete hours that are missing
from the store, and returns an hourly mean only for an hour with all 20 slots present and valid
(same 'end' grouping and series as src/compare_live.py). Nothing is written to the database or
archived; the chart labels these hours as direct and unarchived. An incomplete hour is never
returned.
"""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from math import fsum, isfinite

from src.live import gse, hourly
from src.live.http import request

MAX_HOURS = 3
BUDGET_SECONDS = 15
WORKERS = 6


def missing_hours(day, stored_hours, now_local, max_hours=MAX_HOURS):
    """Hour labels of `day` that are complete by `now_local` (naive Tbilisi) and not stored;
    newest `max_hours` only."""
    base = datetime.fromisoformat(day)
    done = [h for h in range(1, 25) if base + timedelta(hours=h) <= now_local and h not in stored_hours]
    return done[-max_hours:]


def _value(record):
    match = [v for v in record["values"] if (v["block"], v["b3"]) == hourly.SERIES]
    if len(match) != 1 or match[0].get("el") != "P" or match[0].get("interval") != "MvAvr03m":
        return None
    v = match[0]["value"]
    return v if type(v) in (int, float) and isfinite(v) else None


def fill(day, hours, http=request, budget=BUDGET_SECONDS):
    """{hour label: mean} for hours with all 20 slots fetched and valid."""
    keys = {h: hourly.expected_slots(day, h, "end") for h in hours}
    todo = [k for ks in keys.values() for k in ks]
    if not todo:
        return {}
    pool = ThreadPoolExecutor(max_workers=WORKERS)
    try:
        jobs = {k: pool.submit(gse.fetch_slot, datetime.fromisoformat(k), http) for k in todo}
        done, _ = wait(list(jobs.values()), timeout=budget)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    values = {}
    for k, job in jobs.items():
        if job in done and job.exception() is None:
            record, _ = job.result()
            if record is not None and record.get("period") == "03M" and record.get("slot") == k:
                values[k] = _value(record)
    out = {}
    for h, ks in keys.items():
        vs = [values.get(k) for k in ks]
        if all(v is not None for v in vs):
            out[h] = fsum(vs) / len(vs)
    return out
