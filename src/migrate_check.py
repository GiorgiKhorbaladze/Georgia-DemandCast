"""Read-only migration and operations check (owner runbook: docs/Migrations.md).

Schema detection is a catalog check. 001-007 are detected by the presence of an object each file
creates (indicative: it does not prove every statement of the file ran). 008 is verified
functionally: the body (prosrc) of demandcast.issue_forecast(jsonb), the exact signature, must equal
byte for byte the body in db/008 of this checkout; the db/001 body is reported as the old guard, and
any other body as 'altered' (not applied). Run it from the commit whose db/008 you applied.

    python -m src.migrate_check --dsn $DEMANDCAST_PG_DSN          # text report, exit 0 = all required present
    python -m src.migrate_check --json

Reads only the system catalog and a few max()/count() aggregates; it never writes, never applies a
migration and never prints the DSN. Exit codes: 0 schema complete AND operations data readable;
2 a required migration missing (or 008 altered); 3 schema complete but an operations query was
unavailable (not a pass for operational validation); 1 connection error.
"""
import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

# (id, file, required for current main, catalog test returning true when applied)
# db/008 replaces issue_forecast(jsonb) and storage_report, both created by db/001, and grants
# EXECUTE to demandcast_ingest (db/001); the live path also needs 002 (roles) and 003 (scoring).
# It references nothing from 004 (provisional_hourly) or 005 (collector_runs): verified by applying
# 001, 002, 003, 008 alone in tests/test_migrate_check.py. 004/005 serve other features.
DAY_AHEAD_PREREQS = ("001", "002", "003", "008")
MIGRATIONS = [
    ("001", "db/001_schema.sql", True, "SELECT to_regclass('demandcast.forecast_batches') IS NOT NULL"),
    ("002", "db/002_supabase.sql", True, "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'demandcast_writer')"),
    ("003", "db/003_ops.sql", True, "SELECT to_regclass('demandcast.scoring_live') IS NOT NULL"),
    ("004", "db/004_provisional.sql", True, "SELECT to_regclass('demandcast.provisional_hourly') IS NOT NULL"),
    ("005", "db/005_collector_status.sql", True, "SELECT to_regclass('demandcast.collector_runs') IS NOT NULL"),
    ("007", "db/007_ecmwf_vintages.sql", False, "SELECT to_regclass('demandcast.ecmwf_vintages') IS NOT NULL"),
    ("008", "db/008_da_decision_1700.sql", True, None),        # functional check: see guard_state()
]
ISSUE_FN_BODY = "SELECT prosrc FROM pg_proc WHERE oid = to_regprocedure('demandcast.issue_forecast(jsonb)')"


def file_body(path, function="issue_forecast"):
    """The $$...$$ body of `function` as written in a migration file (what PostgreSQL stores as prosrc)."""
    import re
    text = (Path(__file__).resolve().parents[1] / path).read_text()
    m = re.search(r"CREATE OR REPLACE FUNCTION " + function + r"\(batch jsonb\).*?AS \$\$(.*?)\$\$;", text, re.S)
    if not m:
        raise ValueError(f"{function} body not found in {path}")
    return m.group(1)


def guard_state(body):
    """'1700' (db/008 body), '1200' (db/001 body), 'absent' or 'altered'."""
    if body is None:
        return "absent"
    if body == file_body("db/008_da_decision_1700.sql"):
        return "1700"
    if body == file_body("db/001_schema.sql"):
        return "1200"
    return "altered"

HEALTH = {
    "latest_live_received_utc": "SELECT max(received_utc) FROM demandcast.live_records",
    "latest_day_ahead_issued_utc": "SELECT max(issued_at) FROM demandcast.forecast_batches WHERE horizon = 'day_ahead'",
    "latest_rolling_issued_utc": "SELECT max(issued_at) FROM demandcast.forecast_batches WHERE horizon <> 'day_ahead'",
}


def _query(conn, q):
    """One query in its own savepoint inside the single READ ONLY transaction: a failure (missing
    table, no privilege) rolls back only the savepoint, so later queries stay read-only."""
    with conn.transaction():
        return conn.execute(q).fetchone()[0]


def check(conn):
    out = {"migrations": [], "health": {}, "health_unavailable": []}
    try:
        conn.execute("SET TRANSACTION READ ONLY")
        for mid, path, required, q in MIGRATIONS:
            row = {"id": mid, "file": path, "required": required}
            try:
                if q is None:
                    row["guard"] = guard_state(_query(conn, ISSUE_FN_BODY))
                    row["applied"] = row["guard"] == "1700"
                else:
                    row["applied"] = bool(_query(conn, q))
            except Exception as exc:
                row.update(applied=False, error=type(exc).__name__)
            out["migrations"].append(row)
        for k, q in HEALTH.items():
            try:
                v = _query(conn, q)
                out["health"][k] = v.isoformat() if isinstance(v, dt.datetime) else v
            except Exception as exc:                                     # reported, never silently passing
                out["health"][k] = f"unavailable ({type(exc).__name__})"
                out["health_unavailable"].append(k)
        out["read_only"] = _query(conn, "SELECT current_setting('transaction_read_only')") == "on"
    finally:
        conn.rollback()                                                   # read-only: never commit
    out["missing_required"] = [m["id"] for m in out["migrations"] if m["required"] and not m["applied"]]
    out["schema_ok"] = not out["missing_required"]
    got = {m["id"]: m["applied"] for m in out["migrations"]}
    out["day_ahead_missing"] = [i for i in DAY_AHEAD_PREREQS if not got.get(i)]
    out["day_ahead_ready"] = not out["day_ahead_missing"]
    out["health_ok"] = not out["health_unavailable"]
    return out


def render(r):
    lines = ["Migration status (read-only check)"]
    for m in r["migrations"]:
        flag = "applied" if m["applied"] else ("MISSING (required)" if m["required"] else "not applied (optional)")
        if "guard" in m:
            flag += {"1700": " (issue_forecast body = db/008)", "1200": " (old D-1 12:00 guard of db/001)",
                     "altered": " (issue_forecast body matches neither db/001 nor db/008: ALTERED)",
                     "absent": " (issue_forecast(jsonb) not found)"}[m["guard"]]
        if "error" in m:
            flag += f" (check failed: {m['error']})"
        lines.append(f"  {m['id']}  {m['file']:<30} {flag}")
    lines.append("Operations")
    for k, v in r["health"].items():
        lines.append(f"  {k}: {v}")
    if "008" in r["missing_required"]:
        lines.append("Until db/008 is applied, Day-Ahead batches issued after D-1 12:00 Tbilisi are refused by the old guard.")
    lines.append("Day-Ahead prerequisites (001, 002, 003, 008): " + ("OK" if r["day_ahead_ready"] else
                 "MISSING " + ", ".join(r["day_ahead_missing"])))
    lines.append(f"Schema: {'OK' if r['schema_ok'] else 'NOT OK'}; operations data: "
                 f"{'available' if r['health_ok'] else 'UNAVAILABLE (' + ', '.join(r['health_unavailable']) + ')'}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dsn", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--scope", choices=("all", "day_ahead"), default="all",
                    help="day_ahead: exit 0 when 001, 002, 003 and 008 (the functional 17:00 guard) are in place, "
                         "whatever 004/005/007")
    a = ap.parse_args(argv)
    try:
        import psycopg
        conn = psycopg.connect(a.dsn or os.environ["DEMANDCAST_PG_DSN"], autocommit=False)
        r = check(conn)
        conn.close()
    except Exception as exc:
        print(f"check failed: {type(exc).__name__}", file=sys.stderr)          # no DSN or message echo
        return 1
    print(json.dumps(r, indent=1, default=str) if a.json else render(r))
    ok = r["day_ahead_ready"] if a.scope == "day_ahead" else r["schema_ok"]
    return 2 if not ok else 3 if not r["health_ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
