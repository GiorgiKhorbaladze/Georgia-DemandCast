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
        self.assertFalse(next(m for m in self.status()["migrations"] if m["id"] == "010")["applied"])   # optional
        self.apply("010")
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
        """Production state of 2027-01-02: 004/005 absent. 008 applies alone and a real Day-Ahead issue
        through the installed guard succeeds. Deterministic at any wall-clock time: the target day is
        the cutoff's Tbilisi day + 2, so issued_at (now) is always before D-1 17:00 Tbilisi; the
        server clock and the guard are not altered."""
        from unittest import mock
        import datetime as dt
        from src import pgstore
        self.apply("001", "002", "003")
        self.assertEqual(self.status()["day_ahead_missing"], ["008"])
        self.apply("008")
        r = self.status()
        self.assertTrue(r["day_ahead_ready"])
        self.assertEqual(r["missing_required"], ["004", "005"])
        self.assertIn("Day-Ahead prerequisites (001, 002, 003, 008): OK", migrate_check.render(r))
        c = pgstore.connect(DSN)
        try:
            now = c.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(dt.timezone.utc)
            cut, _ = pgstore.grid("rolling24", now)
            day = (dt.date.fromisoformat(cut.split("/")[0]) + dt.timedelta(days=2)).isoformat()
            vals = [{"target": f"{day}/{h}", "timing": "forecast", "value": 1.0} for h in range(1, 25)]
            run_id = pgstore.issue_forecast(c, "m", "1", "day_ahead", cut, vals)
            c.commit()
            self.assertTrue(run_id)
            row = c.execute("SELECT horizon, input_cutoff, (SELECT count(*) FROM demandcast.forecast_values v WHERE v.run_id = b.run_id)"
                            " FROM demandcast.forecast_batches b WHERE run_id = %s", (run_id,)).fetchone()
            self.assertEqual(row, ("day_ahead", cut, 24))
        finally:
            c.rollback()
            c.close()
        for scope, code in (("day_ahead", 0), ("all", 2)):
            with mock.patch.object(migrate_check, "check", return_value=dict(r, health_ok=True)), mock.patch("psycopg.connect"):
                self.assertEqual(migrate_check.main(["--dsn", "x", "--scope", scope]), code)

    def psql(self, script):
        import subprocess
        return subprocess.run(["psql", DSN, "-X", "-q", "-v", "ON_ERROR_STOP=1"], input=script, text=True,
                              capture_output=True)

    def guard(self):
        return next(m for m in self.status()["migrations"] if m["id"] == "008")["guard"]

    def test_emitted_apply_and_rollback_fail_closed(self):
        apply, back = migrate_check.emit("apply_008"), migrate_check.emit("rollback_008")
        self.apply("001", "002")                                        # 003 missing: precondition
        p = self.psql(apply)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("precondition: 003 not applied", p.stderr)
        self.assertEqual(self.guard(), "1200")                          # nothing committed
        self.apply("003")
        p = self.psql(apply)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.guard(), "1700")
        self.assertEqual(self.psql(apply).returncode, 0)                # idempotent
        p = self.psql(back)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.guard(), "1200")
        self.assertNotEqual(self.psql(back).returncode, 0)              # rollback needs the 008 body
        # an altered function is refused, and a script whose verification fails commits nothing
        self.assertEqual(self.psql(apply).returncode, 0)
        broken = apply.replace("interval '17 hours'", "interval '18 hours'")
        p = self.psql(back.replace("RAISE EXCEPTION 'precondition: issue_forecast(jsonb) is not the db/008 body'",
                                   "RAISE NOTICE 'skipped'").replace("'" + migrate_check._md5(migrate_check.file_body("db/001_schema.sql")) + "'", "'0'"))
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("verification failed", p.stderr)
        self.assertEqual(self.guard(), "1700")                          # rolled back whole
        p = self.psql(broken)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("verification failed", p.stderr)
        self.assertEqual(self.guard(), "1700")
        c = self.pg.connect(DSN, autocommit=True)
        c.execute("REVOKE EXECUTE ON FUNCTION demandcast.issue_forecast(jsonb) FROM demandcast_ingest")
        c.close()
        self.assertEqual(self.psql(apply).returncode, 0)                # re-asserts the grant
        c = self.pg.connect(DSN, autocommit=True)
        self.assertTrue(c.execute("SELECT has_function_privilege('demandcast_ingest', 'demandcast.issue_forecast(jsonb)', 'EXECUTE')").fetchone()[0])
        c.close()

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

    def test_committed_owner_scripts_match_the_generator(self):
        for name in ("apply_008", "rollback_008"):
            self.assertEqual((ROOT / f"db/ops/{name}.sql").read_text(), migrate_check.emit(name), name)

    def test_workflow_is_dispatch_only_and_read_only(self):
        wf = (ROOT / ".github/workflows/schema-check.yml").read_text()
        self.assertIn("workflow_dispatch", wf)
        self.assertNotIn("schedule", wf)
        self.assertNotIn("psql", wf)
        self.assertIn("src.migrate_check", wf)
