"""Scheduled ECMWF IFS vintage collection into demandcast.ecmwf_vintages (Issue #55, PR B).

Research / shadow only; no model reads the table yet. Free Open-Meteo API, used for this
independent, non-commercial public research project (owner decision 2026-12-31). Any change in
use (e.g. commercial deployment) or in Open-Meteo's terms needs owner review first.
Weather data by Open-Meteo.com (ECMWF IFS), licensed CC BY 4.0:
https://open-meteo.com/en/license  https://creativecommons.org/licenses/by/4.0/

python -m src.weather.ecmwf_collect collect    one snapshot (3 requests), stored once per payload
python -m src.weather.ecmwf_collect coverage   report only, writes nothing

Rate limit: requests are spaced PAUSE seconds apart; on HTTP 429 the collector waits Retry-After
(capped at MAX_WAIT) and retries that request once; a second 429 stops the run (exit 4). A failed
or rate-limited run stores nothing and is never recorded as coverage.
Exit codes: 0 stored or already stored; 4 rate limited; 1 any other error.
"""
import argparse
import os
import sys
import time
from urllib.error import HTTPError
from urllib.request import urlopen

from src.weather import ecmwf, ecmwf_store

PAUSE, RETRY_WAIT, MAX_WAIT = 2.0, 10.0, 60.0
RATE_LIMITED_EXIT = 4
LICENCE = "Weather data by Open-Meteo.com (ECMWF IFS), CC BY 4.0: https://open-meteo.com/en/license"


class RateLimited(RuntimeError):
    pass


def paced(opener=urlopen, sleep=time.sleep):
    """Opener for ecmwf.snapshot(): spaced requests, one Retry-After retry, then RateLimited."""
    state = {"n": 0}

    def call(req, timeout=None):
        if state["n"]:
            sleep(PAUSE)
        state["n"] += 1
        for attempt in (1, 2):
            try:
                return opener(req, timeout=timeout)
            except HTTPError as exc:
                if exc.code != 429:
                    raise
                if attempt == 2:
                    raise RateLimited("HTTP 429 twice; stopping")
                retry = (exc.headers or {}).get("Retry-After")
                try:
                    wait = min(MAX_WAIT, max(0.0, float(retry)))
                except (TypeError, ValueError):
                    wait = RETRY_WAIT
                sleep(wait)
    return call


PREFLIGHT_Q = ("SELECT to_regclass('demandcast.ecmwf_vintages') IS NOT NULL, "
               "coalesce(has_any_column_privilege(to_regclass('demandcast.ecmwf_vintages'), 'INSERT'), false)")


def preflight(conn):
    """None if the table exists and this role may insert; else an error status. Runs BEFORE any
    network request, so a missing migration or role costs no API call."""
    try:
        exists, can_insert = conn.execute(PREFLIGHT_Q).fetchone()
    except Exception as exc:
        return {"status": "error", "detail": f"preflight failed: {type(exc).__name__}"}
    finally:
        conn.rollback()
    if not exists:
        return {"status": "error", "detail": "demandcast.ecmwf_vintages missing: the owner must apply db/007"}
    if not can_insert:
        return {"status": "error", "detail": "this role cannot insert into demandcast.ecmwf_vintages"}
    return None


def received_counts(snap):
    """What actually arrived (never the nominal request): cities, hours, values present / total."""
    total = present = 0
    for city in snap["data"]:
        for var in snap["variables"]:
            vals = city["hourly"].get(var) or []
            total += len(vals)
            present += sum(v is not None for v in vals)
    return {"cities_received": len(snap["data"]), "cities_expected": len(snap["cities"]),
            "hours_received": len(snap["data"][0]["hourly"]["time"]) if snap["data"] else 0,
            "values_present": present, "values_total": total}


def collect(conn, opener=urlopen, sleep=time.sleep):
    """Status dict; never raises for network or rate-limit failures."""
    failed = preflight(conn)
    if failed:
        return failed
    try:
        snap = ecmwf.snapshot(paced(opener, sleep))
    except RateLimited as exc:
        return {"status": "rate_limited", "detail": str(exc)}
    except Exception as exc:
        return {"status": "error", "detail": f"{type(exc).__name__}: {str(exc)[:120]}"}
    try:
        added = ecmwf_store.store(conn, snap)
    except Exception as exc:
        if getattr(exc, "sqlstate", None) == "42P01":          # undefined_table: db/007 not applied
            return {"status": "error", "detail": "demandcast.ecmwf_vintages missing: the owner must apply db/007"}
        return {"status": "error", "detail": f"store failed: {type(exc).__name__}"}
    return {"status": "stored" if added else "already_stored", **received_counts(snap),
            **{k: snap[k] for k in ("issued_utc", "issued_uncertain", "received_utc", "valid_first", "valid_last",
                                     "null_values", "payload_sha256")}}


COVERAGE_Q = """
SELECT (received_utc AT TIME ZONE 'Asia/Tbilisi')::date AS day, count(*) AS rows,
       count(DISTINCT issued_utc) AS runs, count(*) FILTER (WHERE issued_uncertain) AS uncertain,
       min(issued_utc), max(issued_utc), min(received_utc), max(received_utc), min(valid_first_utc), max(valid_last_utc)
FROM demandcast.ecmwf_vintages WHERE model = %s AND received_utc >= now() - make_interval(days => %s)
GROUP BY 1 ORDER BY 1"""


def coverage(conn, days=14):
    try:
        return conn.execute(COVERAGE_Q, (ecmwf.MODEL, days)).fetchall()
    except Exception as exc:
        if getattr(exc, "sqlstate", None) == "42P01":
            return []                                          # reported by collect(); nothing to cover
        raise
    finally:
        conn.rollback()


def text(status, rows):
    lines = [f"ECMWF IFS ({ecmwf.MODEL}) collection: {status.get('status')}"]
    if status.get("issued_utc"):
        lines.append(f"- this run: issued {status['issued_utc']} (uncertain: {status['issued_uncertain']}), "
                     f"received {status['received_utc']}, valid {status['valid_first']} .. {status['valid_last']} "
                     f"Asia/Tbilisi, nulls {status['null_values']}")
        lines.append(f"- received: {status['cities_received']}/{status['cities_expected']} cities, "
                     f"{status['hours_received']} hours, {status['values_present']}/{status['values_total']} values present")
    if status.get("detail"):
        lines.append(f"- detail: {status['detail']}")
    lines.append("Stored vintages by receipt day (Asia/Tbilisi): day | rows | runs | uncertain | issued range | "
                 "received range | valid range (UTC)")
    for day, n, runs, unc, i0, i1, r0, r1, v0, v1 in rows:
        lines.append(f"- {day} | {n} | {runs} | {unc} | {i0:%m-%d %H:%M}..{i1:%m-%d %H:%M} | "
                     f"{r0:%m-%d %H:%M}..{r1:%m-%d %H:%M} | {v0:%m-%d %H:%M}..{v1:%m-%d %H:%M}")
    if not rows:
        lines.append("- none stored in the window (coverage is only what was actually received)")
    lines.append(LICENCE)
    return "\n".join(lines)


def main(argv=None, connect=None, opener=urlopen):
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["collect", "coverage"])
    p.add_argument("--days", type=int, default=14)
    a = p.parse_args(argv)
    if connect is None:
        from src.pgstore import connect
    os.environ.setdefault("PGCONNECT_TIMEOUT", "15")          # bounded; libpq reads it
    try:
        conn = connect()
    except Exception as exc:                                  # never print the DSN or the driver message
        print(f"ECMWF IFS ({ecmwf.MODEL}) collection: error\n- detail: database connection failed: {type(exc).__name__}")
        return 1
    try:
        status = collect(conn, opener) if a.mode == "collect" else {"status": "report only"}
        print(text(status, coverage(conn, a.days)))
    finally:
        conn.close()
    if status["status"] == "rate_limited":
        return RATE_LIMITED_EXIT
    return 1 if status["status"] == "error" else 0


if __name__ == "__main__":
    sys.exit(main())
