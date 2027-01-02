"""Read-only migration and operations check (owner runbook: docs/Migrations.md).

    python -m src.migrate_check --dsn $DEMANDCAST_PG_DSN          # text report, exit 0 = all required present
    python -m src.migrate_check --json

Reads only the system catalog and a few max()/count() aggregates; it never writes, never applies a
migration and never prints the DSN. Exit codes: 0 all REQUIRED migrations present, 2 some missing,
1 connection or query error.
"""
import argparse
import datetime as dt
import json
import os
import sys

# (id, file, required for current main, catalog test returning true when applied)
MIGRATIONS = [
    ("001", "db/001_schema.sql", True, "SELECT to_regclass('demandcast.forecast_batches') IS NOT NULL"),
    ("002", "db/002_supabase.sql", True, "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'demandcast_writer')"),
    ("003", "db/003_ops.sql", True, "SELECT to_regclass('demandcast.scoring_live') IS NOT NULL"),
    ("004", "db/004_provisional.sql", True, "SELECT to_regclass('demandcast.provisional_hourly') IS NOT NULL"),
    ("005", "db/005_collector_status.sql", True, "SELECT to_regclass('demandcast.collector_runs') IS NOT NULL"),
    ("007", "db/007_ecmwf_vintages.sql", False, "SELECT to_regclass('demandcast.ecmwf_vintages') IS NOT NULL"),
    ("008", "db/008_da_decision_1700.sql", True,
     "SELECT coalesce((SELECT pg_get_functiondef(p.oid) LIKE '%D-1 17:00 Tbilisi%' FROM pg_proc p "
     "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'demandcast' AND p.proname = 'issue_forecast' "
     "LIMIT 1), false)"),
]

HEALTH = {
    "latest_live_received_utc": "SELECT max(received_utc) FROM demandcast.live_records",
    "latest_day_ahead_issued_utc": "SELECT max(issued_at) FROM demandcast.forecast_batches WHERE horizon = 'day_ahead'",
    "latest_rolling_issued_utc": "SELECT max(issued_at) FROM demandcast.forecast_batches WHERE horizon <> 'day_ahead'",
}


def check(conn):
    out = {"migrations": [], "health": {}}
    try:
        for mid, path, required, q in MIGRATIONS:
            out["migrations"].append({"id": mid, "file": path, "required": required,
                                      "applied": bool(conn.execute(q).fetchone()[0])})
        for k, q in HEALTH.items():
            try:
                v = conn.execute(q).fetchone()[0]
                out["health"][k] = v.isoformat() if isinstance(v, dt.datetime) else v
            except Exception as exc:                                     # table absent: report, do not fail
                conn.rollback()
                out["health"][k] = f"unavailable ({type(exc).__name__})"
    finally:
        conn.rollback()                                                   # read-only: never commit
    out["missing_required"] = [m["id"] for m in out["migrations"] if m["required"] and not m["applied"]]
    return out


def render(r):
    lines = ["Migration status (read-only check)"]
    for m in r["migrations"]:
        flag = "applied" if m["applied"] else ("MISSING (required)" if m["required"] else "not applied (optional)")
        lines.append(f"  {m['id']}  {m['file']:<30} {flag}")
    lines.append("Operations")
    for k, v in r["health"].items():
        lines.append(f"  {k}: {v}")
    if "008" in r["missing_required"]:
        lines.append("Day-Ahead batches are refused by the old D-1 12:00 guard until db/008 is applied.")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dsn", default=None)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        import psycopg
        conn = psycopg.connect(a.dsn or os.environ["DEMANDCAST_PG_DSN"], autocommit=False)
        conn.execute("SET TRANSACTION READ ONLY")
        r = check(conn)
        conn.close()
    except Exception as exc:
        print(f"check failed: {type(exc).__name__}", file=sys.stderr)          # no DSN or message echo
        return 1
    print(json.dumps(r, indent=1, default=str) if a.json else render(r))
    return 2 if r["missing_required"] else 0


if __name__ == "__main__":
    sys.exit(main())
