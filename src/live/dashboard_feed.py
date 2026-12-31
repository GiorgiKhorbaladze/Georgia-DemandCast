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
from datetime import timezone as _timezone
import sqlite3
from types import SimpleNamespace

from src.live import hourly
from src.live.status_view import STALE_LAG_MINUTES, lag_minutes
from src.live.store import Store

RECENT_HOURS = 48


# Fixed relation names (never user input). "owner" = db/006 owner_live, app login only.
VIEWS = {"public": "demandcast.public_live", "owner": "demandcast.owner_live"}


def _rows(conn, view, sql):
    """Run `sql` (with {rel}) on the chosen view. If owner_live is not applied yet (undefined
    table), fall back to public_live, which before db/006 still holds the same projection."""
    try:
        return conn.execute(sql.format(rel=VIEWS[view])).fetchall()
    except Exception as exc:
        # only the missing owner_live relation itself; any other undefined relation re-raises
        primary = getattr(getattr(exc, "diag", None), "message_primary", "") or ""
        if view != "owner" or getattr(exc, "sqlstate", None) != "42P01" or '"demandcast.owner_live"' not in primary:
            raise
        conn.rollback()
        return conn.execute(sql.format(rel=VIEWS["public"])).fetchall()


PUBLIC_CHANNELS = ("gse",)  # anonymous visitors: GSE's own public server only, never the Pipeworx relay


def only(selected, channels=None):
    """Keep records from the given channels (None = all). A slot served only by another channel
    becomes a gap; nothing is substituted."""
    if channels is None:
        return selected
    return {k: v for k, v in selected.items() if v.get("channel") in channels}


def load(path, now_utc=None, convention="end", channels=None):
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
    return summarize(only(selected, channels), now_utc, convention)


def load_postgres(dsn, now_utc=None, convention="end", connect=None, channels=None, view="public"):
    """Live actuals from PostgreSQL (public_live, kind 'actual'). `connect` is for tests."""
    if not dsn:
        return {"state": "missing", "hours": []}
    try:
        if connect is None:
            import psycopg
            connect = psycopg.connect
        conn = connect(dsn)
        try:
            rows = _rows(conn, view, "SELECT key, channel, content, received_utc FROM {rel} "
                                     "WHERE kind = 'actual' ORDER BY key")
        finally:
            conn.close()
    except Exception as exc:  # never echo the DSN: it carries the password
        return {"state": "unreadable", "hours": [], "detail": type(exc).__name__}
    selected = {}
    for key, channel, content, received in rows:
        if isinstance(content, str):
            import json
            content = json.loads(content)
        stamp = received.astimezone(_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(received, "strftime") else str(received)
        selected[key] = {"channel": channel, "content": content, "available_utc": stamp}
    return summarize(only(selected, channels), now_utc, convention)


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


DA_ROW = "Total Consumption"


def load_day_ahead(path, now_utc=None, channels=None):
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
    return _day_ahead_summary(only(selected, channels), now_utc)


def load_day_ahead_postgres(dsn, now_utc=None, connect=None, channels=None, view="public"):
    """GSE day-ahead from PostgreSQL public_live (kind 'forecast'), read-only login; the view already
    holds the GSE-first, latest-received version per target day. Revision numbers are not kept there."""
    if not dsn:
        return {"state": "missing", "days": []}
    try:
        if connect is None:
            import psycopg
            connect = psycopg.connect
        conn = connect(dsn)
        try:
            rows = _rows(conn, view, "SELECT key, channel, content, received_utc, source_last_modified_utc "
                                     "FROM {rel} WHERE kind = 'forecast' ORDER BY key")
        finally:
            conn.close()
    except Exception as exc:  # never echo the DSN
        return {"state": "unreadable", "days": [], "detail": type(exc).__name__}
    stamp = lambda t: t.astimezone(_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if hasattr(t, "strftime") else (t or "")
    selected = {}
    for key, channel, content, received, modified in rows:
        if isinstance(content, str):
            import json
            content = json.loads(content)
        selected[key] = {"channel": channel, "content": content, "available_utc": stamp(received),
                         "last_modified_utc": stamp(modified), "revision": None}
    return _day_ahead_summary(only(selected, channels), now_utc)


def _day_ahead_summary(selected, now_utc=None):
    from datetime import datetime, timedelta, timezone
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
