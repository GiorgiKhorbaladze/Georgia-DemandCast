"""End-to-end, synthetic data only: live SQLite store -> pgstore.sync_sqlite -> PostgreSQL
public_live (gated by dataset publication) -> dashboard_feed.load_postgres -> Streamlit Actual page.
Runs when DEMANDCAST_TEST_PG_DSN points at a disposable database (CI postgres job)."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from src.live import dashboard_feed
from tests.test_app import gated_app
from tests.test_live_dashboard import MARKER, TBILISI, fill

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class IngestToDashboard(unittest.TestCase):
    def setUp(self):
        from src import pgstore
        self.pg = pgstore
        self.conn = pgstore.connect(DSN)
        self.conn.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        self.conn.commit()
        pgstore.apply_schema(self.conn, pgstore.SCHEMA_FILES + [pgstore.ROOT / "db/002_supabase.sql"])
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "live.sqlite"
        now = datetime.now(TBILISI).replace(tzinfo=None, second=0, microsecond=0)
        self.start = now.replace(minute=3) - timedelta(hours=2)
        fill(self.db, self.start, 20)
        self.env = mock.patch.dict(os.environ, {"DEMANDCAST_LIVE_DB": str(Path(temp.name) / "absent.sqlite"),
                                                "DEMANDCAST_LIVE_STATUS": str(Path(temp.name) / "none.json")})
        self.env.start()
        self.addCleanup(self.env.stop)

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def publish_live(self):
        self.conn.execute("INSERT INTO datasets VALUES ('live_gse', 'GSE actuals', true, 'test', '2026-12-12') "
                          "ON CONFLICT (name) DO UPDATE SET published = true, approved_by = 'test', approved_on = '2026-12-12'")
        self.conn.commit()

    def test_chain(self):
        self.assertEqual(self.pg.sync_sqlite(self.conn, self.db), 20)
        self.conn.commit()
        self.assertEqual(dashboard_feed.load_postgres(DSN)["state"], "empty")  # not published yet
        self.publish_live()
        feed = dashboard_feed.load_postgres(DSN)
        self.assertTrue(any(h["mean"] == MARKER for h in feed["hours"]))  # exact, unrounded
        app = gated_app()
        app.secrets["postgres"] = {"dsn_readonly": DSN}
        app = app.run().sidebar.radio(key="page").set_value("actual").run()
        self.assertFalse(app.exception)
        self.assertTrue(any(MARKER in df.value["mean"].tolist() for df in app.dataframe if "mean" in df.value))
