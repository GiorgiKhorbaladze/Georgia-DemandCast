"""Read-only bridge from the live SQLite store (#8) to the dashboard.

The database is opened with SQLite's read-only URI mode: the dashboard never creates, migrates or
writes a store, so nothing here activates storage. Records are the per-slot versions chosen by
Store.selected (GSE first, Pipeworx as failover; quarantined records excluded) and are aggregated
to hourly means by src.live.hourly (hour convention "end", UNCONFIRMED). Each hour carries its
source slots, channels and our receipt time; nothing is filled or rounded.

States: missing (no store file), unreadable, empty (no actual records), stale (latest slot older
than STALE_LAG_MINUTES), degraded (latest hour incomplete, or served by the failover channel), ok.
Callers must render this only after the viewer gate.

Two read paths with one summary: `load` (a local SQLite store, e.g. on the runner or a trusted
machine) and `load_postgres` (the hosted app: the read-only demandcast_app login reads the view
demandcast.public_live, which shows only datasets the owner published with a recorded approval and
already holds the GSE-first selection per slot). A DSN is never echoed in a state.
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
    return summarize(selected, now_utc, convention)


def load_postgres(dsn, now_utc=None, convention="end", connect=None):
    """Live actuals from PostgreSQL (public_live, kind 'actual'). `connect` is for tests."""
    if not dsn:
        return {"state": "missing", "hours": []}
    try:
        if connect is None:
            import psycopg
            connect = psycopg.connect
        conn = connect(dsn)
        try:
            rows = conn.execute("SELECT key, channel, content, received_utc FROM demandcast.public_live "
                                "WHERE kind = 'actual' ORDER BY key").fetchall()
        finally:
            conn.close()
    except Exception as exc:  # never echo the DSN: it carries the password
        return {"state": "unreadable", "hours": [], "detail": type(exc).__name__}
    selected = {}
    for key, channel, content, received in rows:
        if isinstance(content, str):
            import json
            content = json.loads(content)
        stamp = received.strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(received, "strftime") else str(received)
        selected[key] = {"channel": channel, "content": content, "available_utc": stamp}
    return summarize(selected, now_utc, convention)


def summarize(selected, now_utc=None, convention="end"):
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
