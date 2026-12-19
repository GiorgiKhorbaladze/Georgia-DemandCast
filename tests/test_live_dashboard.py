"""#8 QA: gated, read-only delivery of live store records to the dashboard (synthetic data only)."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from src.live import dashboard_feed
from src.live.store import Store
from tests.test_app import data_visible, gated_app

TBILISI = timezone(timedelta(hours=4))
MARKER = 4321.25  # a value no other fixture uses


def slot_key(moment):
    return moment.strftime("%Y-%m-%dT%H:%M")


def fill(path, start, n, channel="gse", skip=(), value=MARKER):
    store = Store(path)
    for i in range(n):
        if i in skip:
            continue
        slot = slot_key(start + timedelta(minutes=3 * i))
        content = {"slot": slot, "values": [{"block": "TOTAL CONSUMPTION", "b3": "", "value": value, "quality": "ACT"}]}
        store.put(channel, "actual", slot, content, {})
    store.close()


class Feed(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.db = Path(self.temp.name) / "live.sqlite"
        self.start = datetime(2026, 12, 5, 10, 3)  # hour label 11 (convention 'end')
        self.now = (self.start + timedelta(minutes=57 + 5)).replace(tzinfo=TBILISI).astimezone(timezone.utc)

    def tearDown(self):
        self.temp.cleanup()

    def test_missing_store_is_reported_and_never_created(self):
        self.assertEqual(dashboard_feed.load(self.db)["state"], "missing")
        self.assertFalse(self.db.exists())

    def test_empty_store(self):
        Store(self.db).close()
        self.assertEqual(dashboard_feed.load(self.db, self.now)["state"], "empty")

    def test_complete_fresh_gse_hour_is_ok_with_source_times(self):
        fill(self.db, self.start, 20)
        feed = dashboard_feed.load(self.db, self.now)
        self.assertEqual(feed["state"], "ok")
        self.assertEqual(feed["latest_slot"], "2026-12-05T11:00")
        self.assertTrue(feed["latest_received_utc"].endswith("Z"))
        self.assertAlmostEqual(feed["lag_minutes"], 5)
        hour = feed["hours"][-1]
        self.assertEqual((hour["date"], hour["hour_label"], hour["slots"], hour["complete"]), ("2026-12-05", 11, 20, True))
        self.assertEqual(hour["mean"], MARKER)  # unrounded

    def test_stale(self):
        fill(self.db, self.start, 20)
        later = self.now + timedelta(hours=2)
        self.assertEqual(dashboard_feed.load(self.db, later)["state"], "stale")

    def test_missing_slot_in_a_closed_hour_is_degraded_never_filled(self):
        fill(self.db, self.start, 20, skip={7})
        feed = dashboard_feed.load(self.db, self.now)
        self.assertEqual(feed["state"], "degraded")
        self.assertEqual((feed["hours"][-1]["slots"], feed["hours"][-1]["complete"]), (19, False))

    def test_failover_channel_is_degraded(self):
        fill(self.db, self.start, 20, channel="pipeworx")
        feed = dashboard_feed.load(self.db, self.now)
        self.assertEqual((feed["state"], feed["latest_channel"]), ("degraded", "pipeworx"))

    def test_public_channel_filter_drops_the_relay(self):
        fill(self.db, self.start, 20, channel="pipeworx")
        feed = dashboard_feed.load(self.db, self.now, channels=dashboard_feed.PUBLIC_CHANNELS)
        self.assertEqual((feed["state"], feed["hours"]), ("empty", []))
        self.assertEqual(dashboard_feed.load(self.db, self.now)["latest_channel"], "pipeworx")  # owner view keeps it

    def test_reading_never_writes_the_store(self):
        fill(self.db, self.start, 20)
        before = {p.name: p.read_bytes() for p in self.db.parent.iterdir()}
        dashboard_feed.load(self.db, self.now)
        after = {p.name: p.read_bytes() for p in self.db.parent.iterdir()}
        self.assertEqual(before, after)

    def test_corrupt_store_is_unreadable(self):
        self.db.write_bytes(b"not a database")
        self.assertEqual(dashboard_feed.load(self.db, self.now)["state"], "unreadable")


class DashboardEndToEnd(unittest.TestCase):
    """Store written by the ingestion code -> read-only bridge -> Actual Demand page, behind the gate."""

    def setUp(self):
        self.temp = TemporaryDirectory()
        db = Path(self.temp.name) / "live.sqlite"
        now = datetime.now(TBILISI).replace(second=0, microsecond=0)
        start = now - timedelta(minutes=now.minute % 3) - timedelta(hours=3)
        fill(db, start, 60)
        self.env = mock.patch.dict(os.environ, {"DEMANDCAST_LIVE_DB": str(db),
                                                "DEMANDCAST_LIVE_STATUS": str(Path(self.temp.name) / "none.json")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def shown(self, app):
        return any(MARKER in df.value["mean"].tolist() for df in app.dataframe if "mean" in df.value)

    def test_live_hours_render_after_the_gate(self):
        app = gated_app()
        app = app.sidebar.radio(key="page").set_value("actual").run()
        self.assertFalse(app.exception)
        self.assertTrue(self.shown(app))

    def test_nothing_live_is_shown_without_access(self):
        for viewer in (None, "wrong"):
            app = gated_app(viewer=viewer)
            app.query_params["page"] = "actual"  # a direct link: the gate must still hold
            app = app.run()
            self.assertFalse(self.shown(app), viewer)
            self.assertFalse(data_visible(app), viewer)


if __name__ == "__main__":
    unittest.main()


class PostgresReadPath(unittest.TestCase):
    """The hosted app's path: public_live through the read-only login (stubbed connection here;
    the real-database round trip runs in the PostgreSQL CI job of the release branch)."""

    class Conn:
        def __init__(self, rows=None, fail=False):
            self.rows, self.fail, self.sql = rows or [], fail, None

        def execute(self, sql):
            if self.fail:
                raise RuntimeError("connection refused")
            self.sql = sql
            return self

        def fetchall(self):
            return self.rows

        def close(self):
            pass

    def test_reads_public_live_only_and_summarizes(self):
        from datetime import datetime, timezone
        rows = [(f"2026-12-12T10:{m:02d}", "gse", json.dumps({"slot": f"2026-12-12T10:{m:02d}", "values": [
                    {"block": "TOTAL CONSUMPTION", "b3": "", "value": MARKER, "quality": "ACT"}]}),
                 datetime(2026, 12, 12, 7, m, 30, tzinfo=timezone.utc)) for m in range(0, 60, 3)]
        conn = self.Conn(rows)
        out = dashboard_feed.load_postgres("postgresql://demandcast_app@x/db", connect=lambda dsn: conn)
        self.assertIn("demandcast.public_live", conn.sql)
        self.assertIn("kind = 'actual'", conn.sql)
        self.assertEqual(out["slots"], 20)
        self.assertEqual(out["latest_channel"], "gse")

    def test_unreachable_never_echoes_dsn(self):
        out = dashboard_feed.load_postgres("postgresql://u:topsecret@x/db", connect=lambda dsn: self.Conn(fail=True))
        self.assertEqual(out["state"], "unreadable")
        self.assertNotIn("topsecret", repr(out))

    def test_no_dsn_is_missing(self):
        self.assertEqual(dashboard_feed.load_postgres("")["state"], "missing")
