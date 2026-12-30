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
    def setUp(self):
        from src import pgstore
        self.pg = pgstore
        admin = pgstore.connect(DSN)
        admin.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        admin.commit()
        pgstore.apply_schema(admin, [pgstore.ROOT / "db" / n for n in ("001_schema.sql", "002_supabase.sql", "003_ops.sql")])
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

    def test_cycle_order_append_visible_to_dashboard_query(self):
        from src.live import fastsync
        with tempfile.TemporaryDirectory() as folder:
            conn = self.pg.connect(DSN)
            try:
                self.assertEqual(fastsync.checkpoint(conn)[0], None)
                self.assertEqual(fastsync.holes(conn, None), [])
                path = slot_db(folder, ["2026-12-30T08:03", "2026-12-30T08:06"])
                self.assertEqual(self.pg.sync_sqlite(conn, path), 2)
                conn.commit()
            finally:
                conn.close()
        self.assertEqual(self.reader_checkpoint(), "2026-12-30T08:06")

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


if __name__ == "__main__":
    unittest.main()
