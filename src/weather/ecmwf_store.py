"""Dedicated append-only store for ECMWF IFS vintages (db/007_ecmwf_vintages.sql; Issue #55).

Research / shadow only. Writes and reads `demandcast.ecmwf_vintages` and nothing else; the
older `demandcast.weather_snapshots` table and its readers are untouched.

- store(conn, snap): one snapshot dict as produced by src.weather.ecmwf.snapshot(). The payload
  must match its sha256 and pass ecmwf.validate; issued/received must be timezone-aware with
  issued <= received. The receipt time is the collector's, never the insert time. Returns True
  if a new row was added, False if that forecast was already stored (first receipt kept). The
  key ignores per-response fields (generationtime_ms), so a repeated fetch is not a revision.
- vintages(conn, cutoff): snapshots received at or before an explicit, timezone-aware cutoff,
  oldest receipt first, in the snapshot() dict shape (payload included) so a consumer can
  re-verify them. issued_uncertain rows are left out unless include_uncertain=True.
No cutoff is chosen here. Commits its own write (see the open-read savepoint pitfall, #63).
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone

from src.weather import ecmwf

INSERT = """
INSERT INTO demandcast.ecmwf_vintages (digest, model, issued_utc, issued_uncertain, received_utc, valid_tz,
  valid_first_utc, valid_last_utc, cities, variables, units, null_values, source_url, attribution, payload_sha256, payload)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s::jsonb)
ON CONFLICT (digest) DO NOTHING"""

SELECT = """
SELECT digest, model, issued_utc, issued_uncertain, received_utc, valid_tz, cities, variables, null_values,
       source_url, attribution, payload_sha256, payload
FROM demandcast.ecmwf_vintages
WHERE model = %s AND received_utc <= %s AND (%s OR NOT issued_uncertain)
ORDER BY received_utc, digest"""

OFFSET = timedelta(hours=4)          # Asia/Tbilisi, no DST; ecmwf.validate requires utc_offset 14400


def _aware(text, name):
    try:
        t = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise ValueError(f"{name} is missing or not ISO 8601")
    if t.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware")
    return t.astimezone(timezone.utc)


VOLATILE = ("generationtime_ms",)   # per-response server timing, not part of the forecast


def _canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)


def vintage_digest(data):
    """Stable key: the payload without per-response fields, so a repeated fetch of the same
    forecast is recognised; any change to values, grid, units or locations gives a new key."""
    stable = [{k: v for k, v in loc.items() if k not in VOLATILE} if isinstance(loc, dict) else loc for loc in data]
    return hashlib.sha256(_canonical(stable).encode()).hexdigest()


def row(snap):
    """Validated insert parameters for one snapshot; raises ValueError on anything unverifiable."""
    for key in ("model", "issued_utc", "issued_uncertain", "received_utc", "payload_sha256", "data",
                "cities", "variables", "source", "attribution"):
        if key not in snap:
            raise ValueError(f"snapshot lacks {key}")
    if snap["model"] != ecmwf.MODEL or list(snap["cities"]) != list(ecmwf.CITIES) \
            or list(snap["variables"]) != list(ecmwf.VARIABLES):
        raise ValueError("not an ECMWF IFS five-city, six-variable snapshot")
    if type(snap["issued_uncertain"]) is not bool:
        raise ValueError("issued_uncertain must be a boolean")
    issued, received = _aware(snap["issued_utc"], "issued_utc"), _aware(snap["received_utc"], "received_utc")
    if issued > received:
        raise ValueError("issued after received")
    raw = _canonical(snap["data"])
    if hashlib.sha256(raw.encode()).hexdigest() != snap["payload_sha256"]:
        raise ValueError("payload does not match its sha256")
    digest = vintage_digest(snap["data"])
    grid = snap["data"][0]["hourly"]["time"] if snap["data"] and "hourly" in snap["data"][0] else None
    if not isinstance(grid, list) or not grid:
        raise ValueError("payload has no time grid")
    nulls = ecmwf.validate(snap["data"], len(grid))
    first = datetime.fromisoformat(grid[0]).replace(tzinfo=timezone.utc) - OFFSET
    last = datetime.fromisoformat(grid[-1]).replace(tzinfo=timezone.utc) - OFFSET
    units = {k: v[0] for k, v in ecmwf.UNITS.items()}
    return (digest, snap["model"], issued, snap["issued_uncertain"], received, ecmwf.TZ, first, last,
            list(ecmwf.CITIES), list(ecmwf.VARIABLES), json.dumps(units), nulls, snap["source"],
            snap["attribution"], snap["payload_sha256"], raw)


def store(conn, snap):
    params = row(snap)                       # validate before touching the database
    try:
        added = conn.execute(INSERT, params).rowcount == 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return added


def vintages(conn, cutoff, include_uncertain=False, model=ecmwf.MODEL):
    if not isinstance(cutoff, datetime) or cutoff.tzinfo is None:
        raise ValueError("cutoff must be a timezone-aware datetime supplied by the caller")
    try:
        rows = conn.execute(SELECT, (model, cutoff, include_uncertain)).fetchall()
    finally:
        conn.rollback()                      # end the read transaction
    out = []
    for digest, mdl, issued, uncertain, received, tz, cities, variables, nulls, source, attribution, sha, payload in rows:
        grid = payload[0]["hourly"]["time"]
        out.append({"model": mdl, "cities": list(cities), "variables": list(variables),
                    "issued_utc": issued.isoformat(), "issued_uncertain": uncertain,
                    "received_utc": received.isoformat(), "valid_tz": tz,
                    "valid_first": grid[0], "valid_last": grid[-1], "null_values": nulls,
                    "source": source, "attribution": attribution, "payload_sha256": sha,
                    "vintage_digest": digest, "data": payload})
    return out
