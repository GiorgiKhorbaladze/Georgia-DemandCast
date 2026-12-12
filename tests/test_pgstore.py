import json
"""PostgreSQL adapter, synthetic data only. Runs when DEMANDCAST_TEST_PG_DSN points at a disposable
database (CI: a postgres:16 service); otherwise skipped. Each test gets a fresh schema."""
import os
import tempfile
import unittest

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")


def archive(rows):
    return "source_date,source_hour,source_value,workbook_sha256\n" + "".join(
        f"{d},{h},{v},SYNTHETIC\n" for d, h, v in rows)


DAY = [("2025-01-01", h, f"{1000 + h}.125") for h in range(1, 25)]


def values(n, timing="forecast"):
    return [{"target": f"t{i}", "timing": timing, "value": 1000 + i, "lower_80": 900, "upper_80": 1100}
            for i in range(n)]


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class PgStore(unittest.TestCase):
    def setUp(self):
        from src import pgstore
        self.pg = pgstore
        self.conn = pgstore.connect(DSN)
        self.conn.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        self.conn.commit()
        pgstore.apply_schema(self.conn, pgstore.SCHEMA_FILES + [pgstore.ROOT / "db/002_supabase.sql"])
        pgstore.register_dataset(self.conn, "synthetic", "synthetic test archive")

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def scalar(self, sql, *args):
        return self.conn.execute(sql, args).fetchone()[0]

    def test_import_is_exact_and_idempotent(self):
        self.assertEqual(self.pg.import_archive(self.conn, archive(DAY), "synthetic")["new"], 24)
        self.assertEqual(self.pg.import_archive(self.conn, archive(DAY), "synthetic")["status"], "duplicate")
        self.assertEqual(str(self.scalar("SELECT value FROM observations_current WHERE hour_label = 3")), "1003.125")
        self.assertEqual(self.scalar("SELECT count(*) FROM ingest_batches"), 1)

    def test_revision_adds_version_and_keeps_old(self):
        self.pg.import_archive(self.conn, archive(DAY), "synthetic")
        changed = DAY[:5] + [("2025-01-01", 6, "999.5")] + DAY[6:]
        result = self.pg.import_archive(self.conn, archive(changed), "synthetic")
        self.assertEqual((result["new"], result["revised"], result["unchanged"]), (0, 1, 23))
        self.assertEqual(self.scalar("SELECT count(*) FROM observations WHERE hour_label = 6"), 2)
        self.assertEqual(str(self.scalar("SELECT value FROM observations_current WHERE hour_label = 6")), "999.5")

    def test_duplicate_hour_rejects_whole_file(self):
        with self.assertRaises(ValueError):
            self.pg.import_archive(self.conn, archive(DAY + [DAY[0]]), "synthetic")
        self.assertEqual(self.scalar("SELECT count(*) FROM observations"), 0)

    def test_append_only(self):
        import psycopg
        self.pg.import_archive(self.conn, archive(DAY), "synthetic")
        for sql in ("UPDATE observations SET value = 1", "DELETE FROM observations", "TRUNCATE observations CASCADE",
                    "DELETE FROM ingest_batches"):
            with self.assertRaises(psycopg.Error, msg=sql):
                self.conn.execute(sql)
            self.conn.rollback()

    def test_live_dedupe_and_gse_preferred(self):
        self.assertTrue(self.pg.ingest_live(self.conn, "pipeworx", "actual", "2025-01-01T10:00", {"mw": 1}))
        self.assertFalse(self.pg.ingest_live(self.conn, "pipeworx", "actual", "2025-01-01T10:00", {"mw": 1}))
        self.pg.ingest_live(self.conn, "gse", "actual", "2025-01-01T10:00", {"mw": 2})
        self.assertEqual(self.scalar("SELECT channel FROM live_current"), "gse")
        self.assertIsNotNone(self.scalar("SELECT received_utc FROM live_records LIMIT 1"))

    def batch(self, horizon, cutoff=None, now=None):
        from datetime import datetime, timezone
        cut, grid = self.pg.grid(horizon, now or datetime.now(timezone.utc), cutoff)
        return cut, [{"target": t, "timing": k, "value": 1000 + i, "lower_80": 900, "upper_80": 1100}
                     for i, (t, k) in enumerate(grid)]

    def issue(self, horizon, cut, vals):
        return self.pg.issue_forecast(self.conn, "naive", "1", horizon, cut, vals)

    def rejected(self, horizon, cut, vals, reason):
        import psycopg
        with self.assertRaises(psycopg.Error) as ctx:
            self.issue(horizon, cut, vals)
        self.assertIn(reason, str(ctx.exception))
        self.conn.rollback()

    def test_five_horizon_contracts(self):
        for horizon in ("rolling24", "day_ahead", "d7", "d30", "m12"):
            cut, vals = self.batch(horizon)
            self.issue(horizon, cut, vals)
            self.rejected(horizon, cut, vals[:-1], "needs")
        self.assertEqual(self.scalar("SELECT count(*) FROM forecast_batches"), 5)
        self.assertTrue(self.scalar("SELECT bool_and(research_only) FROM forecast_batches"))
        self.assertTrue(self.scalar("SELECT bool_and(issued_at <= now()) FROM forecast_batches"))

    def test_grid_must_follow_the_cutoff(self):
        cut, vals = self.batch("rolling24")
        shifted = [dict(v, target=w["target"]) for v, w in zip(vals, vals[1:] + vals[:1])]
        self.rejected("rolling24", cut, shifted, "exact grid")
        swapped = [dict(v) for v in vals]
        swapped[3]["target"], swapped[4]["target"] = vals[4]["target"], vals[3]["target"]
        self.rejected("rolling24", cut, swapped, "exact grid")
        cut2, vals2 = self.batch("d7")
        self.rejected("d7", "2000-01-01/24", vals2, "exact grid")       # targets far from the cutoff

    def test_cutoff_and_retroactive_checks(self):
        from datetime import datetime, timedelta, timezone
        cut, vals = self.batch("rolling24", now=datetime.now(timezone.utc) + timedelta(hours=3))
        self.rejected("rolling24", cut, vals, "cutoff_after_issue")     # cutoff not yet ended
        cut, vals = self.batch("d7", now=datetime.now(timezone.utc) - timedelta(hours=5))
        fixed = [dict(v, timing="nowcast" if i < 6 else v["timing"]) for i, v in enumerate(vals)]
        self.rejected("d7", cut, fixed, "issued_after_target_ended")     # first target already over

    def raw_rejected(self, payload, reason):
        import psycopg
        with self.assertRaises(psycopg.Error) as ctx:
            self.conn.execute("SELECT issue_forecast(%s::jsonb)", (json.dumps(payload),))
        self.assertIn(reason, str(ctx.exception))
        self.conn.rollback()

    def test_absent_null_or_non_array_values_are_rejected(self):
        cut, _ = self.batch("rolling24")
        base = {"model": "naive", "model_version": "1", "horizon": "rolling24", "input_cutoff": cut,
                "weather_vintage": "none", "payload_sha256": "x"}
        self.raw_rejected(base, "values must be a JSON array")                      # absent
        self.raw_rejected(dict(base, values=None), "values must be a JSON array")   # JSON null
        self.raw_rejected(dict(base, values={"a": 1}), "values must be a JSON array")
        self.raw_rejected(dict(base, values=[]), "needs")
        self.raw_rejected([base], "batch must be a JSON object")
        with self.assertRaises(Exception):
            self.conn.execute("SELECT issue_forecast(NULL)")
        self.conn.rollback()
        self.assertEqual(self.scalar("SELECT count(*) FROM forecast_batches"), 0)

    def test_issue_time_is_call_time_inside_an_open_transaction(self):
        start = self.scalar("SELECT now()")                  # transaction start of this open transaction
        self.conn.execute("SELECT pg_sleep(1.2)")
        cut, vals = self.batch("rolling24")
        payload = {"model": "naive", "model_version": "1", "horizon": "rolling24", "input_cutoff": cut,
                   "weather_vintage": "none", "values": vals, "payload_sha256": "0" * 64}
        rid = self.conn.execute("SELECT issue_forecast(%s::jsonb)", (json.dumps(payload),)).fetchone()[0]
        issued = self.scalar("SELECT issued_at FROM forecast_batches WHERE run_id = %s", rid)
        self.assertGreaterEqual((issued - start).total_seconds(), 1.0)   # not the stale transaction start
        self.assertEqual(self.scalar("SELECT count(*) FROM forecast_values WHERE run_id = %s", rid), 24)
        self.conn.rollback()

    def test_timing_is_checked_against_the_server_clock(self):
        cut, vals = self.batch("rolling24")
        self.assertEqual(vals[0]["timing"], "nowcast")                  # the hour in progress
        relabelled = [dict(v, timing="forecast") for v in vals]
        self.rejected("rolling24", cut, relabelled, "timing_mismatch")

    def test_day_ahead_forecast_only_one_day_and_atomic(self):
        cut, vals = self.batch("day_ahead")
        self.assertTrue(all(v["timing"] == "forecast" for v in vals))
        nowcast = [dict(v, timing="nowcast") for v in vals]
        self.rejected("day_ahead", cut, nowcast, "timing_mismatch")
        two_days = [dict(v) for v in vals]
        two_days[23]["target"] = "2099-01-01/24"
        self.rejected("day_ahead", cut, two_days, "one day after the cutoff day")
        self.rejected("day_ahead", vals[0]["target"].split("/")[0] + "/1", vals, "cutoff_after_issue")
        nan = [dict(v) for v in vals]
        nan[0]["value"] = "1000"
        self.rejected("day_ahead", cut, nan, "finite number")
        self.assertEqual(self.scalar("SELECT count(*) FROM forecast_batches"), 0)
        self.assertEqual(self.scalar("SELECT count(*) FROM forecast_values"), 0)

    def test_reader_sees_only_published_and_cannot_write(self):
        import psycopg
        self.pg.import_archive(self.conn, archive(DAY), "synthetic")
        self.conn.commit()
        self.conn.execute("SET ROLE demandcast_reader")
        self.assertEqual(self.scalar("SELECT count(*) FROM public_observations"), 0)
        for sql in ("SELECT * FROM observations", "INSERT INTO live_records (channel, kind, key, content, content_sha256) "
                    "VALUES ('gse','actual','k','{}','" + "0" * 64 + "')"):
            with self.assertRaises(psycopg.Error, msg=sql):
                self.conn.execute(sql)
            self.conn.rollback()
            self.conn.execute("SET ROLE demandcast_reader")
        self.conn.execute("RESET ROLE")
        with self.assertRaises(psycopg.Error):  # publishing needs a recorded approval
            self.conn.execute("UPDATE datasets SET published = true WHERE name = 'synthetic'")
        self.conn.rollback()
        self.conn.execute("UPDATE datasets SET published = true, approved_by = 'test', approved_on = '2025-01-02'")
        self.conn.execute("SET ROLE demandcast_reader")
        self.assertEqual(self.scalar("SELECT count(*) FROM public_observations"), 24)

    def test_backup_restore_roundtrip(self):
        self.pg.import_archive(self.conn, archive(DAY), "synthetic")
        self.pg.ingest_live(self.conn, "gse", "actual", "k", {"mw": 1})
        cut, vals = self.batch("m12")
        self.issue("m12", cut, vals)
        with tempfile.TemporaryDirectory() as folder:
            before = self.pg.backup(self.conn, folder)
            self.conn.execute("DROP SCHEMA demandcast CASCADE")
            self.conn.commit()
            self.pg.apply_schema(self.conn)
            self.pg.restore(self.conn, folder)
            again = os.path.join(folder, "again")
            after = self.pg.backup(self.conn, again)
        self.assertEqual({t: m["sha256"] for t, m in before.items()}, {t: m["sha256"] for t, m in after.items()})
        self.assertEqual(after["observations"]["rows"], 24)

    def test_restore_rejects_tampered_file(self):
        with tempfile.TemporaryDirectory() as folder:
            self.pg.backup(self.conn, folder)
            with open(os.path.join(folder, "observations.csv"), "a") as f:
                f.write("x\n")
            with self.assertRaises(ValueError):
                self.pg.restore(self.conn, folder)

    def test_sync_sqlite_idempotent_and_unchanged(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "live.sqlite")
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, channel TEXT, kind TEXT, key TEXT, content TEXT, "
                       "content_sha256 TEXT, source_url TEXT, last_modified_utc TEXT)")
            db.execute("INSERT INTO records VALUES (1, 'gse', 'actual', '2025-01-01T10:00', '{\"mw\": 1234.5}', ?, NULL, NULL)",
                       ("a" * 64,))
            db.execute("INSERT INTO records VALUES (2, 'gse', 'forecast', '2025-01-02', '{\"h\": [1]}', ?, NULL, "
                       "'2025-01-01T12:00:00Z')", ("b" * 64,))
            db.execute("INSERT INTO records VALUES (3, 'gse', 'actual', '2025-01-01T10:03', '{\"mw\": 9}', ?, NULL, NULL)",
                       ("c" * 64,))
            db.execute("CREATE TABLE quarantine (record_id INTEGER PRIMARY KEY, reason TEXT)")
            db.execute("INSERT INTO quarantine VALUES (3, 'malformed')")
            db.commit()
            db.close()
            writer = self.pg.connect(DSN)
            try:
                self.assertEqual(self.pg.sync_sqlite(writer, path), 2)
            finally:
                writer.close()  # same lifecycle as the sync-live CLI
            self.assertEqual(self.scalar("SELECT count(*) FROM live_records"), 2)
            self.assertEqual(self.pg.sync_sqlite(self.conn, path), 0)
        self.assertEqual(self.scalar("SELECT content_sha256 FROM live_records WHERE kind = 'actual'"), "a" * 64)
        self.assertEqual(str(self.scalar("SELECT content->>'mw' FROM live_records WHERE kind = 'actual'")), "1234.5")

    def test_public_archive_text_exact_and_published_only(self):
        text = archive(DAY)
        self.pg.import_archive(self.conn, text, "synthetic")
        self.conn.commit()
        self.assertIsNone(self.pg.public_archive_text(self.conn, "synthetic"))
        self.conn.execute("UPDATE datasets SET published = true, approved_by = 'test', approved_on = '2025-01-02'")
        self.conn.commit()
        self.conn.execute("SET ROLE demandcast_app")
        self.assertEqual(self.pg.public_archive_text(self.conn, "synthetic"), text)

    def test_public_live_needs_publication(self):
        self.pg.ingest_live(self.conn, "gse", "actual", "k", {"mw": 1})
        self.conn.commit()
        self.assertIsNone(self.pg.last_received(self.conn))
        self.conn.execute("INSERT INTO datasets VALUES ('live_gse', 'GSE actuals', true, 'test', '2025-01-02')")
        self.conn.commit()
        self.assertIsNotNone(self.pg.last_received(self.conn))

    def test_writer_must_use_issuance_function_after_upgrade(self):
        import psycopg
        self.conn.execute("GRANT INSERT ON forecast_batches, forecast_values TO demandcast_ingest")
        self.pg.apply_schema(self.conn)
        self.conn.execute("SET ROLE demandcast_writer")
        self.conn.commit()
        for sql in ("INSERT INTO forecast_batches DEFAULT VALUES",
                    "INSERT INTO forecast_values DEFAULT VALUES",
                    "INSERT INTO datasets (name, description, published) VALUES ('x', 'y', false)",
                    "UPDATE datasets SET published = false"):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=sql):
                self.conn.execute(sql)
            self.conn.rollback()
        self.pg.register_dataset(self.conn, "new", "synthetic")
        self.pg.import_archive(self.conn, archive(DAY), "new")
        cut, vals = self.batch("rolling24")
        self.issue("rolling24", cut, vals)
        self.assertTrue(self.scalar("SELECT research_only FROM forecast_batches"))
        self.assertEqual(self.scalar("SELECT count(*) FROM forecast_values"), 24)
        self.assertFalse(self.scalar("SELECT published FROM datasets WHERE name = 'new'"))

    def test_app_role_is_read_only(self):
        import psycopg
        self.conn.execute("SET ROLE demandcast_app")
        for sql in ("SELECT * FROM live_records", "INSERT INTO datasets VALUES ('x', 'y')", "SELECT issue_forecast('{}')"):
            with self.assertRaises(psycopg.Error, msg=sql):
                self.conn.execute(sql)
            self.conn.rollback()
            self.conn.execute("SET ROLE demandcast_app")

    def test_dashboard_reads_published_archive(self):
        from src import datasource
        self.pg.import_archive(self.conn, archive(DAY), "synthetic")
        self.conn.execute("UPDATE datasets SET published = true, approved_by = 'test', approved_on = '2025-01-02'")
        self.conn.commit()
        archive_, problems = datasource.resolve(secrets={"postgres": {"dsn_readonly": DSN, "dataset": "synthetic"}},
                                                env={"DEMANDCAST_ARCHIVE": "/nonexistent"})
        self.assertEqual(archive_.origin, "postgres")
        self.assertEqual(archive_.text, archive(DAY))

    def test_dashboard_unreachable_postgres_does_not_leak_dsn(self):
        from src import datasource
        secret = "postgresql://u:topsecret@127.0.0.1:1/db?connect_timeout=2"
        archive_, problems = datasource.resolve(secrets={"postgres": {"dsn_readonly": secret}},
                                                env={"DEMANDCAST_ARCHIVE": "/nonexistent"})
        self.assertIsNone(archive_)
        self.assertNotIn("topsecret", repr(problems))

    def test_storage_report(self):
        rows = self.pg.storage_report(self.conn, 500)
        self.assertEqual(rows[0][0], "database")
        self.assertTrue(0 < rows[0][2] < 100)


if __name__ == "__main__":
    unittest.main()
