"""PostgreSQL adapter for the persistent store (Supabase Free candidate). Synthetic data only until
the owner approves a real database (no external transfer is made by this module on its own).

    python -m src.pgstore schema   --dsn $DEMANDCAST_PG_DSN
    python -m src.pgstore import   --dsn ... --archive data/processed/demand.csv --dataset historical
    python -m src.pgstore report   --dsn ...
    python -m src.pgstore backup   --dsn ... --out backup/
    python -m src.pgstore restore  --dsn ... --from backup/

The DSN comes from the environment or a secret, never from Git. Every write is one transaction.
"""
import datetime as _dt
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import uuid

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_FILES = [ROOT / "db/001_schema.sql", ROOT / "db/008_da_decision_1700.sql"]  # 008: D-1 17:00 guard
TABLES = ["datasets", "ingest_batches", "observations", "live_records", "forecast_batches", "forecast_values"]


def connect(dsn=None):
    import psycopg
    conn = psycopg.connect(dsn or os.environ["DEMANDCAST_PG_DSN"], autocommit=False)
    conn.execute("SET search_path = demandcast, public")
    conn.commit()  # Close SET transaction so subsequent transaction() blocks commit on success.
    return conn


def apply_schema(conn, files=None):
    for path in files or SCHEMA_FILES:
        conn.execute(Path(path).read_text(encoding="utf-8"))
    conn.commit()


def register_dataset(conn, name, description):
    conn.execute("INSERT INTO datasets (name, description) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING",
                 (name, description))
    conn.commit()


def import_archive(conn, text, dataset):
    """Import an archive CSV (source_date, source_hour, source_value, workbook_sha256) exactly.
    Returns {'status': 'duplicate'|'imported', 'new': n, 'revised': n, 'unchanged': n}.
    The same file twice is a no-op; a changed value becomes a new version (old ones are kept)."""
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    with conn.transaction():
        if conn.execute("SELECT 1 FROM ingest_batches WHERE dataset=%s AND source_sha256=%s", (dataset, digest)).fetchone():
            return {"status": "duplicate", "new": 0, "revised": 0, "unchanged": 0}
        rows = list(csv.reader(io.StringIO(text)))
        if rows[0] != ["source_date", "source_hour", "source_value", "workbook_sha256"]:
            raise ValueError("unexpected archive header")
        batch = uuid.uuid4()
        conn.execute("CREATE TEMP TABLE incoming (source_date date, hour_label smallint, value numeric, "
                     "workbook_sha256 text) ON COMMIT DROP")
        with conn.cursor().copy("COPY incoming FROM STDIN") as copy:
            for d, h, v, w in rows[1:]:
                copy.write_row((d, int(h), v, w))  # value passed as text: NUMERIC keeps it exactly
        if conn.execute("SELECT count(*) FROM (SELECT source_date, hour_label FROM incoming GROUP BY 1, 2 "
                        "HAVING count(*) > 1) x").fetchone()[0]:
            raise ValueError("duplicate (date, hour label) in the archive")
        conn.execute("INSERT INTO ingest_batches (batch_id, dataset, source_sha256, row_count) VALUES (%s, %s, %s, %s)",
                     (batch, dataset, digest, len(rows) - 1))
        counts = conn.execute("""
            WITH cur AS (SELECT * FROM observations_current WHERE dataset = %(ds)s),
            ins AS (
              INSERT INTO observations (dataset, source_date, hour_label, value, workbook_sha256, batch_id, version)
              SELECT %(ds)s, i.source_date, i.hour_label, i.value, i.workbook_sha256, %(b)s, coalesce(c.version, 0) + 1
              FROM incoming i LEFT JOIN cur c USING (source_date, hour_label)
              WHERE c.value IS NULL OR c.value <> i.value
              RETURNING version)
            SELECT count(*) FILTER (WHERE version = 1), count(*) FILTER (WHERE version > 1),
                   (SELECT count(*) FROM incoming) - count(*) FROM ins""", {"ds": dataset, "b": batch}).fetchone()
    return {"status": "imported", "new": counts[0], "revised": counts[1], "unchanged": counts[2]}


def ingest_live(conn, channel, kind, key, content, source_url=None, last_modified_utc=None):
    """One live record; the same content again is a no-op. Returns True if a row was added."""
    text = json.dumps(content, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(text.encode()).hexdigest()
    with conn.transaction():
        cur = conn.execute("INSERT INTO live_records (channel, kind, key, content, content_sha256, source_url, "
                           "source_last_modified_utc) VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s) "
                           "ON CONFLICT (channel, kind, key, content_sha256) DO NOTHING",
                           (channel, kind, key, text, digest, source_url, last_modified_utc))
        return cur.rowcount == 1


def grid(horizon, now_utc, cutoff=None):
    """(input_cutoff, [(target, timing)]) for a batch issued at `now_utc` under the database
    contract: the cutoff is the last hour (month for m12) ended at issue; targets are the exact
    grid after it; timing 'nowcast' for a target already started (Tbilisi UTC+4 label bounds)."""
    import datetime as dt
    local = now_utc.astimezone(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=4)
    if horizon == "m12":
        month = dt.date(local.year, local.month, 1)
        prev = (month - dt.timedelta(days=1)).replace(day=1)
        out, m = [], month
        for _ in range(12):
            out.append((m.strftime("%Y-%m"), "nowcast" if m <= local.date() else "forecast"))
            m = (m + dt.timedelta(days=32)).replace(day=1)
        return cutoff or prev.strftime("%Y-%m"), out
    hour_start = local.replace(minute=0, second=0, microsecond=0)
    last_ended = hour_start - dt.timedelta(hours=1)
    cut = cutoff or f"{last_ended.date()}/{last_ended.hour + 1}"
    cut_date, cut_label = cut.split("/")
    base = dt.datetime.fromisoformat(cut_date) + dt.timedelta(hours=int(cut_label) - 1)
    if horizon == "day_ahead":
        # inclusive decision time: issued_at <= D-1 17:00:00 Tbilisi targets tomorrow; any later instant the day after
        day = local.date() + dt.timedelta(days=1 if local <= dt.datetime.combine(local.date(), dt.time(17)) else 2)
        starts = [dt.datetime.combine(day, dt.time()) + dt.timedelta(hours=k) for k in range(24)]
    else:
        starts = [base + dt.timedelta(hours=k) for k in range(1, horizon_sizes()[horizon] + 1)]
    return cut, [(f"{s.date()}/{s.hour + 1}", "nowcast" if s <= local else "forecast") for s in starts]


DA_OPEN, DA_DECISION = _dt.time(8), _dt.time(17)


def in_da_window(local):
    """Day-Ahead issue window, timestamp-precise: 08:00:00 <= local <= 17:00:00 Tbilisi (naive local
    or aware, converted). 17:00:00 is inside; 17:00:00.000001 and later are not (db/008 rule)."""
    import datetime as dt
    if local.tzinfo is not None:
        local = local.astimezone(dt.timezone.utc).replace(tzinfo=None) + dt.timedelta(hours=4)
    day = local.date()
    return dt.datetime.combine(day, DA_OPEN) <= local <= dt.datetime.combine(day, DA_DECISION)


def horizon_sizes():
    return {"rolling24": 24, "day_ahead": 24, "d7": 168, "d30": 720, "m12": 12}


def issue_forecast(conn, model, model_version, horizon, input_cutoff, values, weather_vintage="none"):
    """values: list of {'target', 'timing', 'value', optional 'lower_80', 'upper_80'}. The database
    sets issued_at and checks the horizon contract; the whole batch is stored or nothing."""
    payload = {"model": model, "model_version": model_version, "horizon": horizon, "input_cutoff": input_cutoff,
               "weather_vintage": weather_vintage, "values": values}
    payload["payload_sha256"] = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    with conn.transaction():
        return conn.execute("SELECT issue_forecast(%s::jsonb)", (json.dumps(payload),)).fetchone()[0]


def sync_sqlite(conn, path):
    """Copy live records from the runner's SQLite store (src/live/store.py `records`) into
    live_records; quarantined records (malformed or identity mismatch) are never copied. Idempotent: the (channel, kind, key, content_sha256) key makes repeats no-ops.
    Content and its hash are carried over unchanged. Returns the number of new rows."""
    import sqlite3
    src = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True)
    try:
        quarantine = src.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'quarantine'").fetchone()
        rows = src.execute("SELECT channel, kind, key, content, content_sha256, source_url, last_modified_utc "
                           "FROM records" + (" WHERE id NOT IN (SELECT record_id FROM quarantine)" if quarantine else "")
                           + " ORDER BY id").fetchall()
    finally:
        src.close()
    added = 0
    with conn.transaction():
        for channel, kind, key, content, sha, url, modified in rows:
            cur = conn.execute("INSERT INTO live_records (channel, kind, key, content, content_sha256, source_url, "
                               "source_last_modified_utc) VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s) "
                               "ON CONFLICT (channel, kind, key, content_sha256) DO NOTHING",
                               (channel, kind, key, content, sha, url, modified or None))
            added += cur.rowcount
    return added


def public_archive_text(conn, dataset="historical"):
    """The published archive as the dashboard's CSV text (header of src/datasource.py). Values are
    NUMERIC rendered as text, so the source digits come back exactly. Read-only role suffices."""
    rows = conn.execute("SELECT source_date::text, hour_label::text, value::text, workbook_sha256 "
                        "FROM demandcast.public_observations p WHERE dataset = %s ORDER BY p.source_date, p.hour_label",
                        (dataset,)).fetchall()
    conn.rollback()
    if not rows:
        return None
    return "source_date,source_hour,source_value,workbook_sha256\n" + "".join(",".join(r) + "\n" for r in rows)


def last_received(conn):
    """Newest receipt time of published live data (UTC), for the freshness display."""
    value = conn.execute("SELECT max(received_utc) FROM demandcast.public_live").fetchone()[0]
    conn.rollback()
    return value


def storage_report(conn, limit_mb=500):
    return conn.execute("SELECT object, bytes, share_of_limit FROM storage_report(%s) ORDER BY bytes DESC",
                        (limit_mb,)).fetchall()


def backup(conn, folder):
    """Each table to CSV (COPY, exact text) plus a manifest with row counts and SHA-256."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for table in TABLES:
        buffer = io.BytesIO()
        with conn.cursor().copy(f"COPY (SELECT * FROM {table} ORDER BY 1) TO STDOUT WITH (FORMAT csv, HEADER)") as copy:
            for chunk in copy:
                buffer.write(chunk)
        data = buffer.getvalue()
        (folder / f"{table}.csv").write_bytes(data)
        manifest[table] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                           "rows": max(data.count(b"\n") - 1, 0)}
    conn.rollback()
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return manifest


def restore(conn, folder):
    """Into an empty schema (after apply_schema). Checks every file against the manifest first."""
    folder = Path(folder)
    manifest = json.loads((folder / "manifest.json").read_text())
    for table in TABLES:
        if hashlib.sha256((folder / f"{table}.csv").read_bytes()).hexdigest() != manifest[table]["sha256"]:
            raise ValueError(f"{table}.csv does not match the backup manifest")
    with conn.transaction():
        for table in TABLES:
            if conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
                raise ValueError(f"{table} is not empty: restore needs an empty schema")
            with conn.cursor().copy(f"COPY {table} FROM STDIN WITH (FORMAT csv, HEADER)") as copy:
                copy.write((folder / f"{table}.csv").read_bytes())
        conn.execute("SELECT setval('live_records_id_seq', greatest((SELECT max(id) FROM live_records), 1))")
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["schema", "import", "sync-live", "report", "backup", "restore"])
    parser.add_argument("--dsn")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--dataset", default="historical")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--sqlite", type=Path)
    parser.add_argument("--from", dest="source", type=Path)
    args = parser.parse_args(argv)
    conn = connect(args.dsn)
    if args.command == "schema":
        apply_schema(conn)
    elif args.command == "import":
        register_dataset(conn, args.dataset, "hourly archive")
        print(import_archive(conn, args.archive.read_text(encoding="utf-8"), args.dataset))
    elif args.command == "sync-live":
        print({"new_live_records": sync_sqlite(conn, args.sqlite)})
    elif args.command == "report":
        for row in storage_report(conn):
            print(*row)
    elif args.command == "backup":
        print(json.dumps(backup(conn, args.out), indent=2))
    elif args.command == "restore":
        restore(conn, args.source)
    conn.close()


if __name__ == "__main__":
    main()
