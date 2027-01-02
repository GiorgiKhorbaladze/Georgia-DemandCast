"""migrate_check: read-only detection of each migration on a disposable PostgreSQL (synthetic)."""
import os
import unittest
from pathlib import Path

from src import migrate_check

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Database(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.pg = psycopg
        c = psycopg.connect(DSN, autocommit=True)
        c.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        for r in ("demandcast_app", "demandcast_writer", "demandcast_reader", "demandcast_ingest"):
            c.execute(f"DROP OWNED BY {r}") if c.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (r,)).fetchone() else None
            c.execute(f"DROP ROLE IF EXISTS {r}")
        for r in ("anon", "authenticated"):
            c.execute(f"DO $$BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{r}') THEN CREATE ROLE {r}; END IF; END$$")
        c.close()

    def apply(self, *ids):
        c = self.pg.connect(DSN, autocommit=True)
        for i in ids:
            f = next(p for p in (ROOT / "db").glob(f"{i}_*.sql"))
            c.execute(f.read_text())
        c.close()

    def status(self):
        c = self.pg.connect(DSN)
        try:
            return migrate_check.check(c)
        finally:
            c.close()

    def test_detects_missing_008_then_applied(self):
        self.apply("001", "002", "003", "004", "005")
        r = self.status()
        self.assertEqual(r["missing_required"], ["008"])
        self.assertIn("apply" and "db/008", migrate_check.render(r))
        self.apply("008")
        r = self.status()
        self.assertEqual(r["missing_required"], [])
        self.assertFalse(next(m for m in r["migrations"] if m["id"] == "007")["applied"])   # optional
        self.apply("007")
        self.assertTrue(all(m["applied"] for m in self.status()["migrations"]))

    def test_empty_database_reports_all_missing_and_health_unavailable(self):
        r = self.status()
        self.assertEqual(r["missing_required"], ["001", "002", "003", "004", "005", "008"])
        self.assertTrue(all(str(v).startswith("unavailable") for v in r["health"].values()))

    def test_008_is_verified_by_body_not_by_a_text_marker(self):
        self.apply("001", "002", "003", "004", "005")
        r = self.status()
        self.assertEqual(next(m for m in r["migrations"] if m["id"] == "008")["guard"], "1200")
        # false positive of the old substring check: the old 12:00 logic with the new message text
        c = self.pg.connect(DSN, autocommit=True)
        body = migrate_check.file_body("db/001_schema.sql").replace(
            "issued_after_decision_time (D-1 12:00 Tbilisi, EXPERIMENTAL)", "issued_after_decision_time (D-1 17:00 Tbilisi)")
        self.assertIn("D-1 17:00 Tbilisi", body)
        c.execute("CREATE OR REPLACE FUNCTION demandcast.issue_forecast(batch jsonb) RETURNS uuid LANGUAGE plpgsql "
                  "SECURITY DEFINER SET search_path = pg_catalog, demandcast, pg_temp AS $body$" + body + "$body$")
        c.close()
        r = self.status()
        m8 = next(m for m in r["migrations"] if m["id"] == "008")
        self.assertEqual((m8["guard"], m8["applied"]), ("altered", False))
        self.assertIn("ALTERED", migrate_check.render(r))
        self.apply("008")
        m8 = next(m for m in self.status()["migrations"] if m["id"] == "008")
        self.assertEqual((m8["guard"], m8["applied"]), ("1700", True))

    def test_other_overload_is_ignored(self):
        self.apply("001", "002", "003", "004", "005")
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("CREATE FUNCTION demandcast.issue_forecast(x text) RETURNS text LANGUAGE sql AS $$ SELECT 'D-1 17:00 Tbilisi' $$")
        c.close()
        self.assertEqual(next(m for m in self.status()["migrations"] if m["id"] == "008")["guard"], "1200")

    def test_health_failure_stays_read_only_and_is_not_a_pass(self):
        self.apply("001", "002", "003", "004", "005", "008")
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("DROP ROLE IF EXISTS mc_probe")
        c.execute("CREATE ROLE mc_probe")
        c.execute("GRANT USAGE ON SCHEMA demandcast TO mc_probe")    # catalog readable, tables not
        c.close()
        c = self.pg.connect(DSN)
        c.execute("SET ROLE mc_probe")
        c.commit()
        try:
            r = migrate_check.check(c)
        finally:
            c.close()
        self.assertTrue(r["schema_ok"])
        self.assertFalse(r["health_ok"])
        self.assertEqual(len(r["health_unavailable"]), 3)
        self.assertTrue(r["read_only"])                             # still read-only after the failures
        self.assertIn("UNAVAILABLE", migrate_check.render(r))
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("DROP OWNED BY mc_probe")
        c.execute("DROP ROLE mc_probe")
        c.close()

    def test_day_ahead_needs_only_001_002_003_008(self):
        """Production state of 2027-01-02: 004/005 absent. 008 applies alone, the guard is the 17:00
        one, a real Day-Ahead issue through pgstore works, and --scope day_ahead passes."""
        from unittest import mock
        self.apply("001", "002", "003")
        r = self.status()
        self.assertEqual(r["day_ahead_missing"], ["008"])
        self.apply("008")
        r = self.status()
        self.assertTrue(r["day_ahead_ready"])
        self.assertFalse(r["schema_ok"])                                   # 004, 005 still missing
        self.assertEqual(r["missing_required"], ["004", "005"])
        self.assertIn("Day-Ahead prerequisites (001, 002, 003, 008): OK", migrate_check.render(r))
        import datetime as dt
        from src import pgstore
        c = pgstore.connect(DSN)
        try:
            now = c.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(dt.timezone.utc)
            local = now + dt.timedelta(hours=4)
            day = (local.date() + dt.timedelta(days=1 if local.time() < dt.time(16, 59) else 2)).isoformat()
            cut, _ = pgstore.grid("rolling24", now)
            vals = [{"target": f"{day}/{h}", "timing": "forecast", "value": 1.0} for h in range(1, 25)]
            if local.time() < dt.time(16, 59) or local.time() > dt.time(17, 0, 1):
                try:
                    issued = pgstore.issue_forecast(c, "m", "1", "day_ahead", cut, vals)
                except Exception as exc:                                    # e.g. grid rule for D+2
                    self.assertNotIn("decision", str(exc))
                    self.assertNotIn("provisional", str(exc))
                    self.assertNotIn("collector", str(exc))
                else:
                    self.assertTrue(issued)
        finally:
            c.rollback()
            c.close()
        for scope, code in (("day_ahead", 0), ("all", 2)):
            with mock.patch.object(migrate_check, "check", return_value=r), mock.patch("psycopg.connect"):
                self.assertEqual(migrate_check.main(["--dsn", "x", "--scope", scope]), code if r["health_ok"] else 3)

    def test_exit_codes(self):
        from unittest import mock
        base = {"migrations": [], "health": {}, "health_unavailable": [], "missing_required": [],
                "schema_ok": True, "health_ok": True, "day_ahead_ready": True, "day_ahead_missing": []}
        for state, code in (({}, 0), ({"schema_ok": False}, 2), ({"health_ok": False}, 3)):
            with mock.patch.object(migrate_check, "check", return_value=dict(base, **state)), \
                    mock.patch("psycopg.connect"):
                self.assertEqual(migrate_check.main(["--dsn", "x"]), code)

    def test_check_writes_nothing(self):
        self.apply("001", "002", "003", "004", "005", "008")
        c = self.pg.connect(DSN)
        c.execute("SET TRANSACTION READ ONLY")                          # any write would raise
        migrate_check.check(c)
        c.close()


class Offline(unittest.TestCase):
    def test_every_migration_file_exists_and_dsn_never_printed(self):
        for _, path, _, _ in migrate_check.MIGRATIONS:
            self.assertTrue((ROOT / path).exists(), path)
        self.assertEqual(migrate_check.main(["--dsn", "postgresql://u:SECRETPW@127.0.0.1:1/x"]), 1)

    def test_workflow_is_dispatch_only_and_read_only(self):
        wf = (ROOT / ".github/workflows/schema-check.yml").read_text()
        self.assertIn("workflow_dispatch", wf)
        self.assertNotIn("schedule", wf)
        self.assertNotIn("psql", wf)
        self.assertIn("src.migrate_check", wf)
