"""Issue #35: incremental provisional-hour sync and missing/freshness monitoring.

python -m src.provisional_sync sync    [--lookback-days 3]   derive + store (writer role)
python -m src.provisional_sync monitor [--lookback-days 3]   report only, writes nothing

- Incremental with overlap: every run re-derives the last LOOKBACK days for both groupings.
  An unchanged hour is a no-op (same slot digest); a GSE revision (value or QUALITY code) of any
  slot adds a new row, and provisional_current then shows it. Nothing is updated or deleted.
- Concurrency: the whole sync runs in one transaction holding a transaction-level advisory lock,
  so two overlapping runs serialise; the primary key plus ON CONFLICT DO NOTHING keeps a race
  idempotent even without the lock.
- Monitoring: per grouping, hours in the window that are not complete (with missing-slot counts),
  unqualified hours, and the age of the newest complete hour (stale above STALE_HOURS).
- Not scheduled: the workflow step runs only when the owner sets the repository variable
  PROVISIONAL_SYNC_APPROVED to 'true' AND has applied db/004. Final (owner) values are never
  read or printed here.
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone

from src.live import TBILISI
from src.live.hourly import expected_slots
from src import reconcile as rc

LOCK = 4_035_001          # advisory lock key for this job
STALE_HOURS = 3
STALE_EXIT = 3            # data state (stale/incomplete), distinct from 1 = uncaught error


def window(now, lookback_days):
    today = now.astimezone(TBILISI).date()
    return [str(today - timedelta(days=i)) for i in range(lookback_days, -1, -1)]


def fetch(conn, days):
    end = (datetime.fromisoformat(days[-1]) + timedelta(days=1)).strftime("%Y-%m-%dT00:30")
    return conn.execute(rc.LIVE_Q, (days[0], end)).fetchall()


def monitor(records, days, now):
    """{convention: {"complete", "qualified", "missing": [(day, hour, missing_slots)], "newest", "age_h", "stale"}}."""
    present = {key for kind, key, stamp, _, _ in records if kind == "actual" and stamp.astimezone(timezone.utc) <= now}
    out = {}
    for c in rc.CONVENTIONS:
        prov = rc.provisional(records, days, now, c)
        missing = []
        for day in days:
            for hour in range(1, 25):
                slots = expected_slots(day, hour, c)
                if datetime.fromisoformat(slots[-1]).replace(tzinfo=TBILISI) > now or (day, hour) in prov:
                    continue
                missing.append((day, hour, sum(1 for s in slots if s not in present)))
        newest = max(prov, default=None, key=lambda k: (k[0], k[1]))
        age = None
        if newest:
            end = datetime.fromisoformat(newest[0]).replace(tzinfo=TBILISI) + timedelta(hours=newest[1])
            age = (now - end) / timedelta(hours=1)
        out[c] = {"complete": len(prov), "qualified": sum(v["qualified"] for v in prov.values()),
                  "missing": missing, "newest": newest, "age_h": age,
                  "stale": age is None or age > STALE_HOURS}
    return out


def text(mon):
    lines = ["Provisional hours: completeness and freshness (no values printed)."]
    for c, m in mon.items():
        age = "none" if m["age_h"] is None else f"{m['age_h']:.1f} h"
        lines.append(f"- {c}: complete {m['complete']} (qualified {m['qualified']}), incomplete {len(m['missing'])}, "
                     f"newest {m['newest']}, age {age}{' STALE' if m['stale'] else ''}")
        for day, hour, n in m["missing"][:10]:
            lines.append(f"  - {day} h{hour}: {n} of 20 slots missing" if n else f"  - {day} h{hour}: slots present but invalid")
    return "\n".join(lines)


def sync(conn, now, lookback_days):
    """Derive and store both groupings for the window, under the advisory lock. Returns new rows."""
    days = window(now, lookback_days)
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        records = fetch(conn, days)
        new = {c: rc.store(conn, rc.provisional(records, days, now, c), c) for c in rc.CONVENTIONS}
    return new, monitor(records, days, now)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["sync", "monitor"])
    parser.add_argument("--lookback-days", type=int, default=3)
    args = parser.parse_args(argv)
    if not 0 <= args.lookback_days <= 31:
        raise SystemExit("--lookback-days must be 0..31")
    from src import pgstore
    with pgstore.connect() as conn:
        now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
        if args.mode == "sync":
            new, mon = sync(conn, now, args.lookback_days)
            print(f"New provisional rows: {new}")
        else:
            days = window(now, args.lookback_days)
            mon = monitor(fetch(conn, days), days, now)
    print(text(mon))
    return STALE_EXIT if any(m["stale"] for m in mon.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
