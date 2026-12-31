"""Issue #63: a loop cycle's append must be visible to the dashboard's freshness query.
Synthetic data only; runs when DEMANDCAST_TEST_PG_DSN points at a disposable database (CI)."""
import os
import sqlite3
import tempfile
import unittest

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")


def slot_db(folder, keys):
    path = os.path.join(folder, "cycle.sqlite")
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, channel TEXT, kind TEXT, key TEXT, content TEXT, "
               "content_sha256 TEXT, source_url TEXT, last_modified_utc TEXT)")
    for i, k in enumerate(keys):
        db.execute("INSERT INTO records VALUES (?, 'gse', 'actual', ?, '{\"synthetic\": 1}', ?, NULL, NULL)",
                   (i + 1, k, f"{i:064d}"))
    db.commit()
    db.close()
    return path


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class LoopVisibility(unittest.TestCase):
    with_status = False

    def setUp(self):
        from src import pgstore
        self.pg = pgstore
        admin = pgstore.connect(DSN)
        admin.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        admin.commit()
        pgstore.apply_schema(admin, [pgstore.ROOT / "db" / n for n in ("001_schema.sql", "002_supabase.sql", "003_ops.sql")]
                             + ([pgstore.ROOT / "db/005_collector_status.sql"] if self.with_status else []))
        admin.close()

    def reader_checkpoint(self):
        """The dashboard path: a new connection, src.dashboard.simple.cached_checkpoint's query."""
        from src.live.fastsync import checkpoint
        conn = self.pg.connect(DSN)
        try:
            return checkpoint(conn)[0]
        finally:
            conn.close()

    def test_open_read_turns_append_into_rolled_back_savepoint(self):
        """The observed failure mechanism (pre-fix cycle order): SELECT, then append, then close."""
        with tempfile.TemporaryDirectory() as folder:
            path = slot_db(folder, ["2026-12-30T08:06"])
            conn = self.pg.connect(DSN)
            conn.execute("SELECT max(key) FROM demandcast.scoring_live").fetchone()   # left open
            self.assertEqual(self.pg.sync_sqlite(conn, path), 1)                       # reports appended
            conn.close()
        self.assertIsNone(self.reader_checkpoint())                                    # but nothing persisted

    def production_cycle(self, folder, now, n=0):
        """fastsync.cycle with the real run(), Store and pgstore.sync_sqlite; only GSE is faked."""
        from datetime import datetime
        from src.live import fastsync
        from tests.test_live import FakeHTTP
        http = FakeHTTP(now)
        return fastsync.cycle(n, folder, lambda: self.pg.connect(DSN),
                              fetch=lambda key, db, missing: fastsync.run(key, db, http=http, now=now, missing=missing))

    def test_production_cycle_persists_and_checkpoint_after_matches(self):
        from datetime import datetime
        with tempfile.TemporaryDirectory() as folder:
            report = self.production_cycle(folder, datetime(2026, 12, 30, 8, 7))
            self.assertGreater(report["appended"], 0)
            self.assertEqual(report["latest_slot"], "2026-12-30T08:06")
            self.assertEqual(report["checkpoint_after"], "2026-12-30T08:06")
            self.assertEqual(self.reader_checkpoint(), report["checkpoint_after"])      # fresh connection
            again = self.production_cycle(folder, datetime(2026, 12, 30, 8, 13), n=1)  # advances from there
            self.assertEqual(again["checkpoint"], "2026-12-30T08:06")
            self.assertEqual(self.reader_checkpoint(), "2026-12-30T08:12")
            self.assertFalse(report["heartbeat_stored"])                               # db/005 not applied

    def test_checkpoint_receipt_belongs_to_newest_key(self):
        from src.live import fastsync
        conn = self.pg.connect(DSN)
        try:
            for key, received in (("2026-12-30T08:06", "2026-12-30 04:07+00"), ("2026-12-30T07:00", "2026-12-30 04:20+00")):
                conn.execute("INSERT INTO demandcast.live_records (channel, kind, key, content, content_sha256, received_utc) "
                             "VALUES ('gse', 'actual', %s, '{}'::jsonb, md5(%s) || md5(%s), %s)", (key, key, key, received))
            conn.commit()
            key, received = fastsync.checkpoint(conn)
        finally:
            conn.close()
        self.assertEqual(key, "2026-12-30T08:06")
        self.assertEqual(received.isoformat(), "2026-12-30T04:07:00+00:00")   # not the late 07:00 arrival

    def test_holes_listed_oldest_first_and_cleared_by_refill(self):
        from src.live import fastsync
        with tempfile.TemporaryDirectory() as folder:
            conn = self.pg.connect(DSN)
            try:
                self.pg.sync_sqlite(conn, slot_db(folder, ["2026-12-30T07:45", "2026-12-30T07:57"]))
                key, _ = fastsync.checkpoint(conn)
                gaps = fastsync.holes(conn, key, hours=1)
                self.assertEqual(gaps[-2:], ["2026-12-30T07:51", "2026-12-30T07:54"])
                self.assertEqual(gaps, sorted(gaps))
                os.remove(os.path.join(folder, "cycle.sqlite"))
                self.pg.sync_sqlite(conn, slot_db(folder, ["2026-12-30T07:48", "2026-12-30T07:51", "2026-12-30T07:54"]))
                conn.commit()
                self.assertNotIn("2026-12-30T07:51", fastsync.holes(conn, key, hours=1))
            finally:
                conn.close()


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class CollectorHeartbeat(LoopVisibility):
    with_status = True

    def test_production_cycle_persists_and_checkpoint_after_matches(self):
        from datetime import datetime
        from src.live import fastsync
        with tempfile.TemporaryDirectory() as folder:
            self.assertTrue(self.production_cycle(folder, datetime(2026, 12, 30, 8, 7))["heartbeat_stored"])
        conn = self.pg.connect(DSN)
        try:
            conn.execute("SET ROLE demandcast_app")            # the dashboard role can read it
            ok, last = fastsync.heartbeat(conn)
        finally:
            conn.close()
        self.assertIsNotNone(ok)
        self.assertEqual(ok, last)

    def test_cycle_failing_after_connect_is_recorded(self):
        from src.live import fastsync
        def boom(key, db, missing):
            raise TimeoutError("gse")
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(TimeoutError):
                fastsync.cycle(0, folder, lambda: self.pg.connect(DSN), fetch=boom)
        conn = self.pg.connect(DSN)
        try:
            ok, last = fastsync.heartbeat(conn)
            err = conn.execute("SELECT error FROM demandcast.collector_runs").fetchone()[0]
        finally:
            conn.close()
        self.assertIsNone(ok)
        self.assertIsNotNone(last)
        self.assertEqual(err, "TimeoutError")

    def test_permission_error_not_reported_as_missing_table(self):
        from src.live import fastsync
        conn = self.pg.connect(DSN)
        try:
            conn.execute("CREATE ROLE no_status NOLOGIN") if not conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname='no_status'").fetchone() else None
            conn.execute("GRANT USAGE ON SCHEMA demandcast TO no_status")
            conn.commit()
            conn.execute("SET ROLE no_status")
            self.assertEqual(fastsync.heartbeat(conn), ("error", "InsufficientPrivilege"))
        finally:
            conn.close()

    def test_failed_cycle_recorded_not_as_success(self):
        from src.live import fastsync
        conn = self.pg.connect(DSN)
        try:
            self.assertTrue(fastsync.record_heartbeat(conn, {"error": "ConnectionError"}))
            ok, last = fastsync.heartbeat(conn)
        finally:
            conn.close()
        self.assertIsNone(ok)
        self.assertIsNotNone(last)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class CycleSuccessFromArchive(CollectorHeartbeat):
    """ok is decided by the archive read back after commit, not by the fetch report."""
    def last_ok(self):
        conn = self.pg.connect(DSN)
        try:
            return conn.execute("SELECT ok FROM demandcast.collector_runs ORDER BY finished_utc DESC LIMIT 1").fetchone()[0]
        finally:
            conn.close()

    def test_latest_slot_download_failure_is_not_success(self):
        from src.live import fastsync
        with tempfile.TemporaryDirectory() as folder:
            # GSE shows 08:06 but its download failed; only 08:00 and 08:03 were stored. No error set.
            fetch = lambda key, db, missing: {"latest_slot": "2026-12-30T08:06", "failed": ["2026-12-30T08:06"]}
            sync = lambda conn, db: self.pg.sync_sqlite(conn, slot_db(folder, ["2026-12-30T08:00", "2026-12-30T08:03"]))
            report = fastsync.cycle(0, folder, lambda: self.pg.connect(DSN), fetch=fetch, sync=sync)
        self.assertEqual(report["checkpoint_after"], "2026-12-30T08:03")
        self.assertFalse(report["ok"])
        self.assertIs(self.last_ok(), False)
        ok, last = self.heartbeat_pair()
        self.assertIsNone(ok)
        self.assertIsNotNone(last)

    def test_caught_up_idempotent_cycle_is_success(self):
        from datetime import datetime
        with tempfile.TemporaryDirectory() as folder:
            first = self.production_cycle(folder, datetime(2026, 12, 30, 8, 7))
            again = self.production_cycle(folder, datetime(2026, 12, 30, 8, 7), n=1)   # nothing new
        self.assertTrue(first["ok"])
        # no new latest slot (older holes may still be refilled, so appended need not be 0)
        self.assertEqual(again["latest_slot"], first["latest_slot"])
        self.assertEqual(again["checkpoint"], first["checkpoint_after"])
        self.assertEqual(again["checkpoint_after"], again["latest_slot"])
        self.assertTrue(again["ok"])
        self.assertIs(self.last_ok(), True)

    def test_old_hole_failure_does_not_decide_success(self):
        from src.live import fastsync
        with tempfile.TemporaryDirectory() as folder:
            fetch = lambda key, db, missing: {"latest_slot": "2026-12-30T08:03", "failed": ["2026-12-30T07:00"]}
            sync = lambda conn, db: self.pg.sync_sqlite(conn, slot_db(folder, ["2026-12-30T08:00", "2026-12-30T08:03"]))
            report = fastsync.cycle(0, folder, lambda: self.pg.connect(DSN), fetch=fetch, sync=sync)
        self.assertTrue(report["ok"])
        self.assertEqual(report["failed"], ["2026-12-30T07:00"])                     # still visible

    def test_failed_refresh_of_already_stored_latest_is_not_success(self):
        from datetime import datetime
        from src.live import fastsync
        with tempfile.TemporaryDirectory() as folder:
            first = self.production_cycle(folder, datetime(2026, 12, 30, 8, 7))     # stores 08:06
            fetch = lambda key, db, missing: {"latest_slot": "2026-12-30T08:06", "failed": ["2026-12-30T08:06"]}
            again = fastsync.cycle(1, folder, lambda: self.pg.connect(DSN), fetch=fetch, sync=lambda c, d: 0)
        self.assertTrue(first["ok"])
        self.assertEqual(again["checkpoint_after"], "2026-12-30T08:06")             # archive covers it
        self.assertFalse(again["ok"])
        self.assertIs(self.last_ok(), False)

    def test_report_checkpoint_is_pre_cycle_key(self):
        import io, itertools, json
        from contextlib import redirect_stdout
        from src.live import fastsync
        fetch = lambda key, db, missing: {"latest_slot": "2026-12-30T08:03"}      # no checkpoint field
        keys = iter([["2026-12-30T08:00", "2026-12-30T08:03"], ["2026-12-30T08:06"]])
        with tempfile.TemporaryDirectory() as folder:
            sync = lambda conn, db: self.pg.sync_sqlite(conn, slot_db(folder, next(keys)))
            first = fastsync.cycle(0, folder, lambda: self.pg.connect(DSN), fetch=fetch, sync=sync)
            os.remove(os.path.join(folder, "cycle.sqlite"))
            fetch2 = lambda key, db, missing: {"latest_slot": "2026-12-30T08:06"}
            out = io.StringIO()
            with redirect_stdout(out):
                ticks = itertools.chain([0, 0], itertools.repeat(10_000))            # exactly one cycle
                reports = fastsync.loop(1, 300, folder, once=lambda n: fastsync.cycle(n, folder, lambda: self.pg.connect(DSN),
                                                                                       fetch=fetch2, sync=sync),
                                        sleep=lambda s: None, clock=lambda: next(ticks))
        self.assertIsNone(first["checkpoint"])                                    # empty store
        self.assertEqual(first["checkpoint_after"], "2026-12-30T08:03")
        self.assertEqual(reports[0]["checkpoint"], "2026-12-30T08:03")             # advancing cycle
        logged = json.loads(out.getvalue().splitlines()[0])
        self.assertEqual(logged["checkpoint"], "2026-12-30T08:03")
        self.assertEqual(reports[0]["checkpoint_after"], "2026-12-30T08:06")

    def heartbeat_pair(self):
        from src.live import fastsync
        conn = self.pg.connect(DSN)
        try:
            return fastsync.heartbeat(conn)
        finally:
            conn.close()
