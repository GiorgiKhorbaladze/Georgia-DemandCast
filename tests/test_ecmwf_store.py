"""db/007 + src/weather/ecmwf_store.py. Synthetic payloads only; PostgreSQL tests need
DEMANDCAST_TEST_PG_DSN (CI postgres job)."""
import hashlib
import json
import os
import unittest
from datetime import datetime, timezone
from pathlib import Path

from src.weather import ecmwf, ecmwf_store
from src.weather.openmeteo import REGIONS

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
ROOT = Path(__file__).resolve().parents[1]


def snapshot(issued="2026-12-31T06:00:00+00:00", received="2026-12-31T13:40:00+00:00", temp=5.0,
             start="2026-12-31T00:00", hours=6, **over):
    from datetime import timedelta
    t0 = datetime.fromisoformat(start)
    grid = [(t0 + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(hours)]
    data = []
    for c in ecmwf.CITIES:
        _, _, lat, lon = REGIONS[c]
        data.append({"latitude": lat, "longitude": lon, "utc_offset_seconds": 14400,
                     "hourly_units": {v: ecmwf.UNITS[v][0] for v in ecmwf.VARIABLES},
                     "hourly": {"time": grid, **{v: [temp if v == "temperature_2m" else 50.0] * hours
                                                 for v in ecmwf.VARIABLES}}})
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    snap = {"model": ecmwf.MODEL, "cities": list(ecmwf.CITIES), "variables": list(ecmwf.VARIABLES),
            "issued_utc": issued, "issued_uncertain": False, "received_utc": received, "valid_tz": ecmwf.TZ,
            "valid_first": grid[0], "valid_last": grid[-1], "null_values": 0, "source": "https://example.invalid/forecast",
            "attribution": ecmwf.ATTRIBUTION, "payload_sha256": hashlib.sha256(raw.encode()).hexdigest(), "data": data}
    snap.update(over)
    return snap


class Validation(unittest.TestCase):
    def test_lineage_and_timezone(self):
        p = ecmwf_store.row(snapshot())
        self.assertEqual(p[2].isoformat(), "2026-12-31T06:00:00+00:00")          # issued
        self.assertEqual(p[4].isoformat(), "2026-12-31T13:40:00+00:00")          # received (collector's)
        self.assertEqual(p[6].isoformat(), "2026-12-30T20:00:00+00:00")          # valid 00:00 Tbilisi
        self.assertEqual(p[7].isoformat(), "2026-12-31T01:00:00+00:00")          # valid 05:00 Tbilisi
        self.assertEqual(p[5], "Asia/Tbilisi")

    def test_unverifiable_snapshots_refused(self):
        good = snapshot()
        bad = [dict(good, issued_utc="2026-12-31T06:00:00"),                       # naive
               dict(good, received_utc="later"),
               dict(good, issued_utc="2026-12-31T14:00:00+00:00"),                 # issued after received
               dict(good, issued_uncertain="false"),
               dict(good, payload_sha256="0" * 64),                                 # altered payload
               dict(good, model="other"),
               {k: v for k, v in good.items() if k != "issued_utc"},
               dict(good, data=[]),                                                 # incomplete payload
               snapshot(**{"data": snapshot()["data"][:4]})]                        # one city missing
        for snap in bad:
            with self.assertRaises((ValueError, KeyError, IndexError)):
                ecmwf_store.row(snap)
        err = snapshot()
        err["data"][0]["hourly"]["temperature_2m"][0] = 99.0                         # out of range
        err["payload_sha256"] = hashlib.sha256(json.dumps(err["data"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self.assertRaises(ValueError):
            ecmwf_store.row(err)

    def test_vintage_digest_ignores_only_volatile_fields(self):
        s = snapshot()
        base = ecmwf_store.vintage_digest(s["data"])
        timed = json.loads(json.dumps(s["data"]))
        for loc in timed:
            loc["generationtime_ms"] = 1.23
        self.assertEqual(ecmwf_store.vintage_digest(timed), base)
        changed = json.loads(json.dumps(s["data"]))
        changed[2]["hourly"]["temperature_2m"][3] = 5.1
        self.assertNotEqual(ecmwf_store.vintage_digest(changed), base)

    def test_cutoff_must_be_aware(self):
        with self.assertRaises(ValueError):
            ecmwf_store.vintages(None, datetime(2026, 12, 31, 13))

    def test_migration_leaves_weather_snapshots_alone(self):
        sql = (ROOT / "db/007_ecmwf_vintages.sql").read_text()
        body = "\n".join(l for l in sql.splitlines() if not l.lstrip().startswith("--"))
        self.assertNotIn("weather_snapshots", body)
        self.assertNotIn("weather_snapshots", (ROOT / "src/weather/ecmwf_store.py").read_text().split('"""', 2)[2])


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Store(unittest.TestCase):
    def setUp(self):
        from src import pgstore
        self.pg = pgstore
        conn = pgstore.connect(DSN)
        conn.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        for role in ("anon",):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(f"CREATE ROLE {role} NOLOGIN")
        conn.commit()
        pgstore.apply_schema(conn, [ROOT / "db" / n for n in ("001_schema.sql", "002_supabase.sql", "003_ops.sql",
                                                                "007_ecmwf_vintages.sql")])
        conn.close()

    def conn(self, role=None):
        c = self.pg.connect(DSN)
        if role:
            c.execute(f"SET ROLE {role}")
            c.commit()
        return c

    def count(self):
        c = self.conn()
        try:
            return c.execute("SELECT count(*) FROM demandcast.ecmwf_vintages").fetchone()[0]
        finally:
            c.close()

    def test_idempotent_and_first_receipt_kept(self):
        c = self.conn("demandcast_ingest")
        try:
            self.assertTrue(ecmwf_store.store(c, snapshot()))
            self.assertFalse(ecmwf_store.store(c, snapshot(received="2026-12-31T19:40:00+00:00")))   # same payload
        finally:
            c.close()
        self.assertEqual(self.count(), 1)
        c = self.conn("demandcast_app")
        try:
            got = ecmwf_store.vintages(c, datetime(2027, 1, 1, tzinfo=timezone.utc))
        finally:
            c.close()
        self.assertEqual(got[0]["received_utc"], "2026-12-31T13:40:00+00:00")

    def test_repeated_fetch_with_new_generation_time_is_not_a_revision(self):
        def timed(ms, temp=5.0, **kw):
            s = snapshot(temp=temp, **kw)
            for loc in s["data"]:
                loc["generationtime_ms"] = ms
            s["payload_sha256"] = hashlib.sha256(json.dumps(s["data"], sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            return s
        a, b = timed(0.41), timed(0.57, received="2026-12-31T19:40:00+00:00")
        self.assertNotEqual(a["payload_sha256"], b["payload_sha256"])
        c = self.conn("demandcast_ingest")
        try:
            self.assertTrue(ecmwf_store.store(c, a))
            self.assertFalse(ecmwf_store.store(c, b))                                  # same forecast
            self.assertTrue(ecmwf_store.store(c, timed(0.57, temp=6.0)))               # real revision
        finally:
            c.close()
        self.assertEqual(self.count(), 2)

    def test_revision_is_a_new_row_and_cutoff_filters_by_receipt(self):
        c = self.conn("demandcast_ingest")
        try:
            ecmwf_store.store(c, snapshot(temp=5.0))
            ecmwf_store.store(c, snapshot(temp=6.0, received="2026-12-31T14:10:00+00:00"))        # same run, revised
            ecmwf_store.store(c, snapshot(temp=7.0, issued="2026-12-31T12:00:00+00:00", received="2026-12-31T19:30:00+00:00"))
            ecmwf_store.store(c, snapshot(temp=8.0, received="2026-12-31T13:50:00+00:00", issued_uncertain=True))
        finally:
            c.close()
        self.assertEqual(self.count(), 4)
        c = self.conn("demandcast_app")
        try:
            at = ecmwf_store.vintages(c, datetime(2026, 12, 31, 14, 10, tzinfo=timezone.utc))      # boundary inclusive
            later = ecmwf_store.vintages(c, datetime(2027, 1, 1, tzinfo=timezone.utc), include_uncertain=True)
        finally:
            c.close()
        self.assertEqual([s["data"][0]["hourly"]["temperature_2m"][0] for s in at], [5.0, 6.0])
        self.assertEqual(len(later), 4)
        for s in later:                                       # payload read back still matches its digest
            self.assertEqual(hashlib.sha256(json.dumps(s["data"], sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                             s["payload_sha256"])
            ecmwf_store.row(s)                                # and re-validates end to end

    def test_append_only_and_roles(self):
        import psycopg
        c = self.conn("demandcast_ingest")
        ecmwf_store.store(c, snapshot())
        c.close()
        for sql in ("UPDATE demandcast.ecmwf_vintages SET null_values = 1",
                    "DELETE FROM demandcast.ecmwf_vintages", "TRUNCATE demandcast.ecmwf_vintages"):
            c = self.conn()                                   # even the owner (superuser) is refused
            with self.assertRaises(psycopg.Error):
                c.execute(sql)
            c.close()
        for role in ("anon", "demandcast_reader"):
            c = self.conn(role)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                c.execute("SELECT 1 FROM demandcast.ecmwf_vintages").fetchall()
            c.close()
        c = self.conn("demandcast_app")
        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
            ecmwf_store.store(c, snapshot(temp=9.0))
        c.close()
        with self.assertRaises(psycopg.errors.CheckViolation):    # database also refuses issued > received
            c = self.conn("demandcast_ingest")
            try:
                p = list(ecmwf_store.row(snapshot()))
                p[0], p[2] = "f" * 64, datetime(2027, 1, 1, tzinfo=timezone.utc)
                c.execute(ecmwf_store.INSERT, p)
            finally:
                c.close()
        self.assertEqual(self.count(), 1)

    def test_migration_idempotent(self):
        c = self.conn()
        self.pg.apply_schema(c, [ROOT / "db/007_ecmwf_vintages.sql"])
        c.close()


if __name__ == "__main__":
    unittest.main()
