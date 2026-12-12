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
