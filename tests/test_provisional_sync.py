"""Issue #35 sync/monitor on synthetic records: overlap re-derivation, revisions, idempotency,
concurrency (advisory lock) and missing/freshness reporting."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from src import pgstore, provisional_sync as ps
from tests.test_reconcile import recs

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
NOW = datetime(2026, 12, 21, 1, 30, tzinfo=timezone.utc)        # 05:30 Tbilisi on 12-21


class Monitor(unittest.TestCase):
    def test_missing_hours_and_freshness(self):
        r = [x for x in recs() if x[1] not in ("2026-12-20T10:00", "2026-12-20T10:03")]
        m = ps.monitor(r, ["2026-12-20", "2026-12-21"], NOW)["start"]
        self.assertIn(("2026-12-20", 11, 2), m["missing"])
        self.assertEqual(m["complete"], 23)
        self.assertTrue(m["stale"])                                  # nothing after 12-21 00:00 local
        self.assertIn("2026-12-20 h11: 2 of 20 slots missing", ps.text({"start": m}))
        fresh = ps.monitor(recs(), ["2026-12-20"], datetime(2026, 12, 20, 21, tzinfo=timezone.utc))["start"]
        self.assertFalse(fresh["stale"])

    def test_window_includes_lookback(self):
        self.assertEqual(ps.window(NOW, 2), ["2026-12-19", "2026-12-20", "2026-12-21"])


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Sync(unittest.TestCase):
    def setUp(self):
        self.admin = pgstore.connect(DSN)
        self.addCleanup(self.admin.close)
        self.admin.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        self.admin.commit()
        pgstore.apply_schema(self.admin, [pgstore.ROOT / "db" / n for n in
                                          ("001_schema.sql", "002_supabase.sql", "003_ops.sql", "004_provisional.sql")])

    def writer(self):
        conn = pgstore.connect(DSN)
        self.addCleanup(conn.close)
        conn.execute("SET ROLE demandcast_writer")
        conn.commit()
        return conn

    def count(self):
        return self.admin.execute("SELECT count(*) FROM demandcast.provisional_hourly").fetchone()[0]

    def test_rerun_is_noop_and_revision_adds_a_row(self):
        w = self.writer()
        with patch.object(ps, "fetch", return_value=recs()):
            new, _ = ps.sync(w, NOW, 1)
            self.assertEqual(new, {"end": 24, "start": 24})
            again, _ = ps.sync(w, NOW, 1)
        self.assertEqual(again, {"end": 0, "start": 0})
        revised = recs() + [("actual", "2026-12-20T03:00", datetime(2026, 12, 21, tzinfo=timezone.utc), [1003.0], ["SUB"])]
        with patch.object(ps, "fetch", return_value=revised):
            new, _ = ps.sync(w, NOW, 1)
        self.assertEqual(new, {"end": 1, "start": 1})               # code-only revision of one slot
        self.assertEqual(self.count(), 50)
        cur = self.admin.execute("SELECT qualified FROM demandcast.provisional_current "
                                 "WHERE convention='start' AND hour_label=4").fetchone()[0]
        self.assertFalse(cur)

    def test_concurrent_runs_serialise_on_the_lock(self):
        holder, w = self.writer(), self.writer()
        holder.execute("BEGIN")
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (ps.LOCK,))
        w.execute("SET lock_timeout = '300ms'")
        w.commit()
        with patch.object(ps, "fetch", return_value=recs()), self.assertRaises(Exception):
            ps.sync(w, NOW, 1)                                        # blocked while another run holds it
        holder.rollback()
        w.rollback()
        with patch.object(ps, "fetch", return_value=recs()):
            new, _ = ps.sync(w, NOW, 1)
        self.assertEqual(new["start"], 24)

    def test_final_values_are_never_read(self):
        w = self.writer()
        with patch.object(ps, "fetch", return_value=recs()):
            ps.sync(w, NOW, 1)
        with self.assertRaises(Exception):
            w.execute("SELECT 1 FROM demandcast.canonical_hourly")


if __name__ == "__main__":
    unittest.main()
