"""Read-only GSE snapshot. Cache outside this module, after the viewer gate.

The caller gets recent samples, not a continuous series or an issuance record.
Only successful files are used. Receipt is local observation time, not publication.
"""
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from functools import partial

from src.live import TBILISI, floor_slot, gse, hourly
from src.live.dashboard_feed import DA_ROW, _day_ahead_summary, summarize
from src.live.http import request

REQUEST_TIMEOUT = 6
BUDGET_SECONDS = 12


def _read(key, fetch, http, clock):
    try:
        record, meta = fetch(key, http=partial(http, timeout=REQUEST_TIMEOUT))
        if record is None:
            return None, meta["http_status"] != 404
        stamp = clock().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {"content": record, "available_utc": stamp, "channel": "gse", "revision": None,
                "source_url": meta["source_url"], "payload_sha256": meta["payload_sha256"],
                "last_modified_utc": meta["last_modified_utc"]}, False
    except Exception:  # isolate individual transport, metadata and parser failures
        return None, True


def load_direct(*, http=request, clock=lambda: datetime.now(timezone.utc)):
    """Fetch up to four 3-minute files and two daily workbooks, no retry or persistence."""
    local = clock().astimezone(TBILISI).replace(tzinfo=None)
    slot = floor_slot(local)
    today = local.date()
    targets = [(slot, gse.fetch_slot), (today, gse.fetch_forecast),
               (slot - timedelta(minutes=3), gse.fetch_slot),
               (today + timedelta(days=1), gse.fetch_forecast),
               (slot - timedelta(minutes=6), gse.fetch_slot),
               (slot - timedelta(minutes=9), gse.fetch_slot)]
    pool = ThreadPoolExecutor(max_workers=3)
    try:
        jobs = [(pool.submit(_read, key, fetch, http, clock), isinstance(key, datetime))
                for key, fetch in targets]
        done, _ = wait([job for job, _ in jobs], timeout=BUDGET_SECONDS)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    actuals, forecasts, failures = {}, {}, {True: 0, False: 0}
    for job, actual in jobs:
        item, failed = job.result() if job in done else (None, True)
        if item is None:
            failures[actual] += int(failed)
            continue
        data = item["content"]
        if actual:
            matches = [v for v in data["values"] if (v["block"], v["b3"]) == hourly.SERIES]
            if (data["period"] != "03M" or len(matches) != 1 or matches[0]["el"] != "P"
                    or matches[0]["interval"] != "MvAvr03m"):
                failures[True] += 1
                continue
            item["sample"] = matches[0]
            actuals[data["slot"]] = item
        elif DA_ROW in data["rows"]:
            forecasts[data["date"]] = item
        else:
            failures[False] += 1

    now = clock().astimezone(timezone.utc)
    live = summarize(actuals, now)
    da = _day_ahead_summary(forecasts, now)
    for feed, rows, actual in [(live, actuals, True), (da, forecasts, False)]:
        feed["direct"] = True
        feed["failed_requests"] = failures[actual]
        feed["provenance"] = {key: {field: row[field] for field in
                                    ("source_url", "payload_sha256", "available_utc", "last_modified_utc")}
                              for key, row in rows.items()}
        if not rows and failures[actual]:
            feed["state"] = "unreadable"
    if actuals:
        latest = actuals[live["latest_slot"]]["sample"]
        live.update(latest_value=latest["value"], latest_quality=latest["quality"])
        if live["state"] == "ok":  # a short snapshot never constitutes a complete hour
            live["state"] = "degraded"
    return live, da
