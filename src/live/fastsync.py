"""Lightweight GSE-only actual-slot collector (Issue #54).

Split from the hourly pg-sync path: no forecast files, no Pipeworx, no weather, no model
training or issuance. Each run:
1. reads the checkpoint, i.e. the newest GSE actual slot already stored in PostgreSQL
   (`demandcast.scoring_live`, readable by the ingest role);
2. finds GSE's newest slot (`gse.latest_slot`: one existence probe per step back);
3. fetches the slots from `checkpoint - OVERLAP_SLOTS` to the newest, capped at `MAX_SLOTS`
   (oldest first, so the checkpoint advances contiguously). A gap larger than the cap is reported as `recovery_needed`; the full
   pg-sync path (workflow_dispatch `days`) remains the recovery tool;
4. writes them to a temporary SQLite store with the existing `Store.put/log` lineage
   (source URL, payload hash, Last-Modified). The workflow then appends them to PostgreSQL with
   `src.pgstore sync-live`, idempotent on (channel, kind, key, content_sha256).

GitHub cron is best-effort: scheduled starts can be delayed or dropped, so zero delay cannot be
guaranteed without a separate scheduler. `freshness()` makes any such delay visible.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone

from src.live import TBILISI, floor_slot, gse, slot_key
from src.live.collect import fetch_gse_slots, slots_between
from src.live.http import request
from src.live.store import Store

SCHEDULE_MINUTES = 15
OVERLAP_SLOTS = 4             # 12 min re-checked behind the checkpoint (late or revised files)
MAX_SLOTS = 40                # 2 h per short run; more is left to the recovery path
FIRST_RUN_SLOTS = 20          # no checkpoint: the last hour only
LOOKBACK_STEPS = 10           # existence probes when locating GSE's newest slot (30 min)
SOURCE_LIMIT_MINUTES = 15     # acceptance: newest stored slot at most 15 min behind the clock
OVERDUE_MINUTES = 2 * SCHEDULE_MINUTES + 5

# The receipt time belongs to the newest slot key (its latest received version), not the newest
# receipt of any key: a late-arriving older slot must not make the newest slot look fresh (#64 QA).
CHECKPOINT_Q = """
SELECT key, received_utc FROM demandcast.scoring_live
WHERE kind='actual' AND received_utc <= CURRENT_TIMESTAMP
ORDER BY key DESC, received_utc DESC LIMIT 1
"""

# Collector heartbeat (db/005_collector_status.sql, an owner-applied step). Separate from slot
# receipt: a cycle that succeeds but finds nothing new still records a success.
HEARTBEAT_INSERT = """
INSERT INTO demandcast.collector_runs (collector, finished_utc, ok, latest_slot, checkpoint_after, appended, error)
VALUES (%s, %s, %s, %s, %s, %s, %s)
"""
HEARTBEAT_Q = """
SELECT max(finished_utc) FILTER (WHERE ok), max(finished_utc) FROM demandcast.collector_runs WHERE collector = %s
"""
COLLECTOR = "gse-loop"


GAP_HOURS = 24               # look-back for missing slots behind the checkpoint
MAX_HOLE_SLOTS = 40          # holes re-fetched per cycle (oldest first)

KEYS_Q = """
SELECT DISTINCT key FROM demandcast.scoring_live
WHERE kind='actual' AND key >= %s AND key <= %s
"""


def checkpoint(conn):
    """(newest stored GSE actual slot key, newest receipt UTC) or (None, None).
    Ends its read transaction: with autocommit off, a SELECT left open would turn the caller's
    next `with conn.transaction()` into a savepoint that is rolled back on close (Issue #63)."""
    try:
        row = conn.execute(CHECKPOINT_Q).fetchone()
    finally:
        conn.rollback()
    return (row[0], row[1]) if row else (None, None)


def holes(conn, checkpoint_key, hours=GAP_HOURS):
    """Grid slot keys missing from the stored series in the `hours` before the checkpoint,
    oldest first. Ends its read transaction (see checkpoint)."""
    if checkpoint_key is None:
        return []
    last = datetime.fromisoformat(checkpoint_key)
    first = last - timedelta(hours=hours) + timedelta(minutes=3)
    try:
        have = {r[0] for r in conn.execute(KEYS_Q, (slot_key(first), checkpoint_key)).fetchall()}
    finally:
        conn.rollback()
    return [slot_key(m) for m in slots_between(first, last) if slot_key(m) not in have]


def hole_batch(missing, n, size=MAX_HOLE_SLOTS):
    """Up to `size` holes for cycle `n`, rotating through the list (oldest first within a batch).
    Oldest-first alone would re-request the same `size` holes forever when that many slots are
    never published (a GSE outage), starving newer recoverable holes; rotation reaches every
    hole within ceil(len/size) cycles."""
    if len(missing) <= size:
        return list(missing)
    start = (n * size) % len(missing)
    picked = (list(missing) + list(missing))[start:start + size]
    return sorted(picked)


def window(checkpoint_key, latest):
    """Slot moments to fetch, and whether the gap exceeds the short-run cap."""
    if checkpoint_key is None:
        first = latest - timedelta(minutes=3 * (FIRST_RUN_SLOTS - 1))
    else:
        first = datetime.fromisoformat(checkpoint_key) - timedelta(minutes=3 * OVERLAP_SLOTS)
    first = min(first, latest)
    moments = slots_between(first, latest)
    capped = len(moments) > MAX_SLOTS
    # Oldest first: the checkpoint then advances contiguously and a capped run leaves no hole
    # behind it; the next cycle continues from there (Issue #63).
    return moments[:MAX_SLOTS], capped


class Counter:
    """Wraps the HTTP function to count requests (for the run report)."""
    def __init__(self, http):
        self.http, self.calls = http, 0

    def __call__(self, *a, **kw):
        self.calls += 1
        return self.http(*a, **kw)


def run(checkpoint_key, db, http=request, now=None, missing=()):
    started = time.monotonic()
    now = now or datetime.now(TBILISI).replace(tzinfo=None)
    http = Counter(http)
    report = {"checkpoint": checkpoint_key, "now_tbilisi": slot_key(now), "latest_slot": None,
              "window": None, "recovery_needed": False}
    latest = gse.latest_slot(now, max_lookback=LOOKBACK_STEPS, http=http)
    if latest is None:
        report.update(error="no GSE slot found in the look-back", requests=http.calls,
                      seconds=round(time.monotonic() - started, 2))
        return report
    moments, capped = window(checkpoint_key, latest)
    refill = [datetime.fromisoformat(k) for k in list(missing)[:MAX_HOLE_SLOTS]]
    moments = sorted(set(refill) | set(moments))
    store = Store(db)
    try:
        stats = {}
        # Re-fetch the short overlap so later GSE revisions are retained as new versions.
        # Store.put is content-addressed, so unchanged files remain idempotent.
        failed, deferred = fetch_gse_slots(store, moments, True, stats, http)
    finally:
        store.close()
    report.update(latest_slot=slot_key(latest), lag_minutes=(now - latest).total_seconds() / 60,
                  window={"first": slot_key(moments[0]), "last": slot_key(moments[-1]), "slots": len(moments)},
                  stored=stats, failed=[k for k, _ in failed], deferred=deferred, recovery_needed=capped,
                  holes_known=len(missing), holes_refetched=len(refill),
                  requests=http.calls, seconds=round(time.monotonic() - started, 2))
    return report


def freshness(stored_slot, stored_received_utc, now_utc=None):
    """State of the stored actual series for display and alerting.
    'stale': newest stored slot more than SOURCE_LIMIT_MINUTES behind the clock;
    'overdue': additionally no receipt for OVERDUE_MINUTES (scheduled starts missed)."""
    now_utc = now_utc or datetime.now(timezone.utc)
    if stored_slot is None:
        return {"state": "empty", "source_lag_minutes": None, "receipt_age_minutes": None}
    slot = datetime.fromisoformat(stored_slot).replace(tzinfo=TBILISI)
    lag = (now_utc - slot).total_seconds() / 60
    age = (now_utc - stored_received_utc).total_seconds() / 60 if stored_received_utc else None
    state = "ok" if lag <= SOURCE_LIMIT_MINUTES else ("overdue" if age is None or age > OVERDUE_MINUTES else "stale")
    return {"state": state, "source_lag_minutes": round(lag, 1),
            "receipt_age_minutes": None if age is None else round(age, 1),
            "limit_minutes": SOURCE_LIMIT_MINUTES, "overdue_minutes": OVERDUE_MINUTES}


def cycle_ok(report):
    """A cycle succeeds only if the archive, read back after commit, covers GSE's newest slot:
    no error, a latest slot found, and checkpoint_after >= latest_slot (keys are fixed-width ISO
    strings), AND this cycle's own fetch of that slot succeeded: latest_slot not in `failed`
    and nothing deferred (the fetch goes oldest first, so a deferral skips the newest slot).
    Without the second part, a failed refresh of a key an earlier cycle stored would pass and
    mask a stale receipt or a missed revision. An idempotent fetch with no new content passes.
    Failures of older holes do not decide success; they stay visible in `failed`."""
    latest, after = report.get("latest_slot"), report.get("checkpoint_after")
    return (bool(latest) and not report.get("error") and after is not None and after >= latest
            and latest not in (report.get("failed") or ()) and not report.get("deferred"))


def record_heartbeat(conn, report, collector=COLLECTOR, now=None):
    """Durably record one cycle's outcome. Returns True if stored, False if db/005 is not applied
    (or the role cannot write it); never raises, so collection is unaffected."""
    try:
        with conn.transaction():
            conn.execute(HEARTBEAT_INSERT, (collector, now or datetime.now(timezone.utc),
                                            cycle_ok(report),
                                            report.get("latest_slot"), report.get("checkpoint_after"),
                                            report.get("appended"), report.get("error")))
        conn.commit()
        return True
    except Exception:
        conn.rollback()
        return False


def heartbeat(conn, collector=COLLECTOR):
    """(last successful recorded cycle UTC, last recorded cycle UTC); None if db/005 is not
    applied (undefined table); ("error", <exception type>) for any other failure, e.g. a missing
    SELECT grant, so a permission problem is not reported as a missing migration."""
    try:
        row = conn.execute(HEARTBEAT_Q, (collector,)).fetchone()
        return (row[0], row[1])
    except Exception as exc:
        if getattr(exc, "sqlstate", None) == "42P01":          # undefined_table
            return None
        return ("error", type(exc).__name__)
    finally:
        conn.rollback()


def cycle(n, workdir, connect, fetch=None, sync=None):
    """One production cycle: checkpoint -> fetch (window + known holes) -> append -> commit ->
    read back checkpoint_after -> heartbeat. `fetch(key, db, missing)` and `sync(conn, db)` are
    injectable for tests; defaults are run() and pgstore.sync_sqlite."""
    import os
    from pathlib import Path
    if sync is None:
        from src.pgstore import sync_sqlite as sync
    fetch = fetch or (lambda key, db, missing: run(key, db, missing=missing))
    db = str(Path(workdir) / f"cycle{n}.sqlite")
    try:
        conn = connect()
    except Exception:
        if os.path.exists(db):
            os.remove(db)
        raise                       # database unreachable: nothing can be recorded
    recorded = False
    try:
        key, _ = checkpoint(conn)
        report = fetch(key, db, hole_batch(holes(conn, key), n))
        report["checkpoint"] = key                         # pre-cycle key (None: empty store), whatever fetch returns
        report["appended"] = sync(conn, db) if report.get("latest_slot") else 0
        conn.commit()
        report["checkpoint_after"] = checkpoint(conn)[0]   # proves the append is visible
        report["ok"] = cycle_ok(report)
        report["heartbeat_stored"] = recorded = record_heartbeat(conn, report)
        return report
    except Exception as exc:
        # A cycle that fails after connecting is still recorded as failed (fresh transaction).
        try:
            conn.rollback()
            record_heartbeat(conn, {"error": type(exc).__name__})
        except Exception:
            pass
        raise
    finally:
        conn.close()
        if os.path.exists(db):
            os.remove(db)


def loop(minutes, interval, workdir, once=None, connect=None, sleep=time.sleep, clock=time.monotonic):
    """Repeat cycle() for `minutes`, one every `interval` seconds. Each cycle uses a fresh
    temporary SQLite store and its own PostgreSQL connection, so a failed cycle (GSE or database
    unreachable) is reported and the next cycle starts clean. `once` replaces a cycle (tests)."""
    if connect is None:
        from src.pgstore import connect
    once = once or (lambda n: cycle(n, workdir, connect))
    end, reports, n = clock() + minutes * 60, [], 0
    while True:
        started = clock()
        try:
            report = once(n)
        except Exception as exc:      # isolate one bad cycle; never log connection details
            report = {"error": type(exc).__name__}
        report["cycle"] = n
        reports.append(report)
        print(json.dumps({k: report.get(k) for k in ("cycle", "checkpoint", "latest_slot", "appended", "checkpoint_after", "holes_known", "heartbeat_stored", "requests", "error")}), flush=True)
        n += 1
        if clock() + interval > end:
            return reports
        sleep(max(0, interval - (clock() - started)))


def main(argv=None):
    p = argparse.ArgumentParser(description="Lightweight GSE actual-slot collector (Issue #54)")
    p.add_argument("--sqlite")
    p.add_argument("--loop-minutes", type=float, help="repeat for this long, appending each cycle")
    p.add_argument("--interval", type=int, default=300, help="seconds between loop cycles")
    p.add_argument("--workdir", default=".")
    p.add_argument("--report")
    p.add_argument("--checkpoint", help="override (tests/manual); default: read from PostgreSQL")
    a = p.parse_args(argv)
    if a.loop_minutes:
        reports = loop(a.loop_minutes, a.interval, a.workdir)
        ok = sum(1 for r in reports if r.get("ok"))
        print(f"::notice title=GSE loop::{ok}/{len(reports)} cycles archived GSE's latest slot")
        return 0 if ok else 1
    if not a.sqlite:
        p.error("--sqlite is required without --loop-minutes")
    key = a.checkpoint
    if key is None:
        from src.pgstore import connect
        conn = connect()
        try:
            key, _ = checkpoint(conn)
        finally:
            conn.close()
    report = run(key, a.sqlite)
    text = json.dumps(report, default=str)
    print(text)
    if a.report:
        open(a.report, "w").write(text)
    if report.get("recovery_needed"):
        print("::warning title=Gap larger than the short window::run pg-sync manually with days>=1 to recover")
    return 0 if report.get("latest_slot") and not report.get("failed") else 1


if __name__ == "__main__":
    sys.exit(main())
