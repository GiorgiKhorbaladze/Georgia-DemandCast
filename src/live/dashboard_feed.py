"""Read-only bridge from the live SQLite store (#8) to the dashboard.

The database is opened with SQLite's read-only URI mode: the dashboard never creates, migrates or
writes a store, so nothing here activates storage. Records are the per-slot versions chosen by
Store.selected (GSE first, Pipeworx as failover; quarantined records excluded) and are aggregated
to hourly means by src.live.hourly (hour convention "end", UNCONFIRMED). Each hour carries its
source slots, channels and our receipt time; nothing is filled or rounded.

States: missing (no store file), unreadable, empty (no actual records), stale (latest slot older
than STALE_LAG_MINUTES), degraded (latest hour incomplete, or served by the failover channel), ok.
Callers must render this only after the viewer gate.
"""
from pathlib import Path
import sqlite3
from types import SimpleNamespace

from src.live import hourly
from src.live.status_view import STALE_LAG_MINUTES, lag_minutes
from src.live.store import Store

RECENT_HOURS = 48


def load(path, now_utc=None, convention="end"):
    path = Path(path)
    if not path.is_file():
        return {"state": "missing", "hours": []}
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            selected = Store.selected(SimpleNamespace(db=db), "actual")
        finally:
            db.close()
    except sqlite3.Error as exc:
        return {"state": "unreadable", "hours": [], "detail": type(exc).__name__}
    if not selected:
        return {"state": "empty", "hours": []}
    hours = hourly.aggregate(selected, convention)
    latest_slot = max(selected)
    latest = selected[latest_slot]
    lag = lag_minutes(latest_slot, now_utc)
    last_hour = hours[-1] if hours else None
    if lag is None or lag > STALE_LAG_MINUTES:
        state = "stale"
    elif latest["channel"] != "gse" or (last_hour and not last_hour["complete"] and _hour_closed(last_hour, latest_slot)):
        state = "degraded"
    else:
        state = "ok"
    return {"state": state, "latest_slot": latest_slot, "latest_channel": latest["channel"],
            "latest_received_utc": latest["available_utc"], "lag_minutes": lag, "slots": len(selected),
            "convention": convention, "hours": hours[-RECENT_HOURS:]}


def _hour_closed(hour, latest_slot):
    """The latest hour is still filling while its last expected slot is after the latest slot."""
    return hourly.expected_slots(hour["date"], hour["hour_label"], hour["convention"])[-1] <= latest_slot


DA_ROW = "Total Consumption"


def load_day_ahead(path, now_utc=None):
    """GSE's own published day-ahead consumption forecast (kind 'forecast'), read-only: per target
    day the version current now, with its channel, receipt time (UTC) and source Last-Modified.
    States as for load(); 'stale' when no forecast exists for today or later (Tbilisi)."""
    from datetime import datetime, timedelta, timezone
    path = Path(path)
    if not path.is_file():
        return {"state": "missing", "days": []}
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            selected = Store.selected(SimpleNamespace(db=db), "forecast")
        finally:
            db.close()
    except sqlite3.Error as exc:
        return {"state": "unreadable", "days": [], "detail": type(exc).__name__}
    days = []
    for day, item in sorted(selected.items()):
        rows = item["content"].get("rows", {})
        if DA_ROW not in rows:
            continue
        days.append({"date": day, "values": rows[DA_ROW], "daily": item["content"].get("daily", {}).get(DA_ROW),
                     "channel": item["channel"], "received_utc": item["available_utc"],
                     "source_last_modified_utc": item["last_modified_utc"], "revision": item["revision"]})
    if not days:
        return {"state": "empty", "days": []}
    now = now_utc or datetime.now(timezone.utc)
    today = (now + timedelta(hours=4)).date().isoformat()  # Tbilisi, UTC+4
    state = "ok" if days[-1]["date"] >= today else "stale"
    if state == "ok" and days[-1]["channel"] != "gse":
        state = "degraded"
    return {"state": state, "days": days[-3:], "today": today}
