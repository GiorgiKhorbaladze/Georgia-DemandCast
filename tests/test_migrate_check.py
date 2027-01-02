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
