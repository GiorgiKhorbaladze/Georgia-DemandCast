"""Disposable PostgreSQL only. Tests run through the writer and app roles."""
import datetime as dt
import os
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from src import pgstore
from src.live import TBILISI

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Operations(unittest.TestCase):
    def setUp(self):
        self.admin = self.connect()
        self.admin.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        self.admin.commit()
        pgstore.apply_schema(self.admin, [pgstore.ROOT / "db" / name for name in
                                         ("001_schema.sql", "002_supabase.sql", "003_ops.sql",
                                          "008_da_decision_1700.sql")])
        self.writer = self.connect("demandcast_writer")
        self.app = self.connect("demandcast_app")

    def connect(self, role=None):
        conn = pgstore.connect(DSN)
        self.addCleanup(conn.close)
        if role:
            conn.execute("SET ROLE " + role)
            conn.commit()
        return conn

    def test_issuance(self):
        from src import issue
        today = self.admin.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(TBILISI).date()
        days = pd.date_range(end=today.replace(day=1) - dt.timedelta(days=1), periods=730)
        with patch.object(issue, "archive", return_value=(days, np.full((730, 24), 1200.), "a" * 64)):
            first = issue.run(self.writer)
            again = issue.run(self.writer)
        self.assertEqual(again["issued"], 0)
        batches = self.app.execute(
            "SELECT horizon, model, count(*), min(value), bool_and(weather_vintage='none') "
            "FROM demandcast.issued GROUP BY horizon, model").fetchall()
        self.assertEqual(len(batches), first["issued"])
        self.assertGreaterEqual({row[0] for row in batches}, {"rolling24", "d7", "d30", "m12"})
        for horizon, model, size, minimum, no_weather in batches:
            self.assertEqual(size, pgstore.horizon_sizes()[horizon], model)
            self.assertGreater(minimum, 0)
            self.assertTrue(no_weather)

    def test_weather_and_permissions(self):
        from src import weather_live
        import psycopg
        with patch.object(weather_live, "fetch", return_value={"data": "synthetic"}):
            key = weather_live.collect(self.writer)
            self.assertTrue(key)
            weather_live.collect(self.writer)
        self.assertEqual(self.app.execute("SELECT digest FROM demandcast.weather_snapshots").fetchall(), [(key,)])
        for conn, sql in (
            (self.writer, "INSERT INTO demandcast.forecast_batches DEFAULT VALUES"),
            (self.writer, "UPDATE demandcast.weather_snapshots SET received_utc=now()"),
            (self.app, "INSERT INTO demandcast.weather_snapshots DEFAULT VALUES"),
            (self.app, "SELECT * FROM demandcast.live_records"),
            (self.app, "SELECT demandcast.issue_forecast('{}'::jsonb)"),
        ):
            with self.assertRaises(psycopg.errors.InsufficientPrivilege, msg=sql):
                conn.execute(sql)
            conn.rollback()

    def test_matched_hour(self):
        """Owner seeds a simulated old batch in this disposable DB only."""
        from psycopg.types.json import Jsonb
        from src.live.hourly import expected_slots
        from src.score_live import score
        day = "2025-07-05"
        run_id = self.admin.execute("""
            INSERT INTO demandcast.forecast_batches
            (run_id, issued_at, model, model_version, horizon, input_cutoff, weather_vintage, payload_sha256)
            VALUES (gen_random_uuid(),'2025-07-04 06:00+00','demo','v1','day_ahead','2025-07-04/9','none', repeat('a',64))
            RETURNING run_id""").fetchone()[0]
        self.admin.execute("""
            INSERT INTO demandcast.forecast_values (run_id,position,target,timing,value)
            SELECT %s, h-1, '2025-07-05/'||h, 'forecast', 1005 FROM generate_series(1,24) h""", (run_id,))
        for stamp, value in (("05:59", 1010), ("06:01", 1020)):
            self.admin.execute("""
                INSERT INTO demandcast.live_records
                (channel,kind,key,content,content_sha256,received_utc)
                VALUES ('gse','forecast',%s,%s, %s, %s)""",
                (day, Jsonb({"date": day, "rows": {"Total Consumption": [value]*24}}),
                 str(value)*16, f"2025-07-04 {stamp}+00"))
        self.admin.commit()
        for slot in expected_slots(day, 1, "end"):
            pgstore.ingest_live(self.writer, "gse", "actual", slot, {
                "slot": slot, "period": "03M", "values": [{"block": "TOTAL CONSUMPTION",
                "b3": "", "el": "P", "interval": "MvAvr03m", "value": 1000}]})
        frame = score(self.app)
        self.assertEqual(len(frame), 1)
        self.assertEqual(frame.iloc[0].hour, 1)
        self.assertEqual(frame.iloc[0].demandcast_ae, 5)
        self.assertEqual(frame.iloc[0].gse_ae, 20)        # GSE's 06:01 UTC revision is before D-1 17:00: it counts
        self.assertEqual(score(self.app, gse_at="issue").iloc[0].gse_ae, 10)   # version known at our issue

    def test_plan_and_forecast_vs_actual_through_the_app_role(self):
        """src.compare_live against the read-only views (demandcast_app), synthetic data only."""
        from psycopg.types.json import Jsonb
        from src import compare_live
        day = "2025-07-05"
        for horizon, issued, value in (("rolling24", "2025-07-05 04:30+00", 1003), ("rolling24", "2025-07-05 05:30+00", 1004)):
            run_id = self.admin.execute("""
                INSERT INTO demandcast.forecast_batches
                (run_id, issued_at, model, model_version, horizon, input_cutoff, weather_vintage, payload_sha256)
                VALUES (gen_random_uuid(), %s, 'demo', 'archive-v1/2025-06-30/x', %s, '2025-07-04/24', 'none', repeat('b',64))
                RETURNING run_id""", (issued, horizon)).fetchone()[0]
            self.admin.execute("""
                INSERT INTO demandcast.forecast_values (run_id,position,target,timing,value)
                SELECT %s, h-1, '2025-07-05/'||h, 'forecast', %s FROM generate_series(1,24) h""", (run_id, value))
        for key, received, plan in ((day, "2025-07-04 15:00+00", 1010), (day, "2025-07-05 05:00+00", 9999)):
            self.admin.execute("""
                INSERT INTO demandcast.live_records (channel,kind,key,content,content_sha256,received_utc)
                VALUES ('gse','forecast',%s,%s,%s,%s)""",
                (key, Jsonb({"date": key, "rows": {"Total Consumption": [plan] * 24}}), str(plan) * 16, received))
        self.admin.commit()
        from src.live.hourly import expected_slots
        for slot in expected_slots(day, 12, "end"):
            pgstore.ingest_live(self.writer, "gse", "actual", slot, {
                "slot": slot, "period": "03M", "values": [{"block": "TOTAL CONSUMPTION",
                "b3": "", "el": "P", "interval": "MvAvr03m", "value": 1000.25}]})
        plan = compare_live.plan_vs_actual(self.app, day, day)
        row = plan[plan.hour == 12].iloc[0]
        self.assertEqual((row.actual, row.plan), (1000.25, 1010.0))   # exact; the in-day revision is not the plan
        self.assertTrue(plan[plan.hour == 11].actual.isna().all())     # no records: gap, never filled
        # Hour 12 starts 07:00 UTC: both issues are >= 1 h before it (latest wins), neither >= 6 h.
        # Hour 10 starts 05:00 UTC: only the 04:30 issue precedes it, by 30 min - not 1 h ahead.
        h1 = compare_live.forecast_vs_actual(self.app, "h1", day, day)
        self.assertEqual(h1[h1.hour == 12].forecast.tolist(), [1004.0])
        self.assertEqual(h1[h1.hour == 12].actual.tolist(), [1000.25])
        self.assertFalse((h1.hour == 10).any())
        h6 = compare_live.forecast_vs_actual(self.app, "h6", day, day)
        self.assertFalse((h6.hour == 12).any())
        self.assertEqual(h6[h6.hour == 24].forecast.tolist(), [1004.0])

    def test_live_model_issues_through_the_writer_role(self):
        """src.live_model on nine days of synthetic GSE slots; a repeat run issues nothing."""
        from psycopg.types.json import Jsonb
        from src import live_model
        now = self.admin.execute("SELECT clock_timestamp()").fetchone()[0]
        local = now.astimezone(TBILISI).replace(tzinfo=None, second=0, microsecond=0)
        slot = local.replace(minute=local.minute - local.minute % 3) - dt.timedelta(days=9)
        rows = []
        while slot <= local - dt.timedelta(minutes=3):
            key = slot.strftime("%Y-%m-%dT%H:%M")
            rows.append(("gse", "actual", key, Jsonb({"slot": key, "period": "03M", "values": [
                {"block": "TOTAL CONSUMPTION", "b3": "", "el": "P", "interval": "MvAvr03m", "value": 1500.5}]}),
                __import__("hashlib").sha256(key.encode()).hexdigest(), slot.replace(tzinfo=TBILISI) + dt.timedelta(minutes=1)))
            slot += dt.timedelta(minutes=3)
        with self.admin.cursor() as cur:
            cur.executemany("INSERT INTO demandcast.live_records (channel,kind,key,content,content_sha256,received_utc) "
                            "VALUES (%s,%s,%s,%s,%s,%s)", rows)
        self.admin.commit()
        first = live_model.run(self.writer)
        self.assertGreaterEqual(len(first), 1)
        self.assertEqual(live_model.run(self.writer), [])
        values = self.app.execute("SELECT horizon, count(*), min(value), max(value) FROM demandcast.issued "
                                  "WHERE model='live_week_ratio' GROUP BY horizon").fetchall()
        for horizon, n, low, high in values:
            self.assertEqual(n, pgstore.horizon_sizes()[horizon])
            self.assertEqual((low, high), (1500.5, 1500.5))   # flat week: ratio 1, exact source value

    def test_live_nowcast_issues_through_the_writer_role(self):
        """src.live_nowcast on nine days of synthetic GSE slots; a repeat run issues nothing."""
        from psycopg.types.json import Jsonb
        from src import live_model, live_nowcast
        now = self.admin.execute("SELECT clock_timestamp()").fetchone()[0]
        local = now.astimezone(TBILISI).replace(tzinfo=None, second=0, microsecond=0)
        slot = local.replace(minute=local.minute - local.minute % 3) - dt.timedelta(days=9)
        rows = []
        while slot <= local - dt.timedelta(minutes=3):
            key = slot.strftime("%Y-%m-%dT%H:%M")
            rows.append(("gse", "actual", key, Jsonb({"slot": key, "period": "03M", "values": [
                {"block": "TOTAL CONSUMPTION", "b3": "", "el": "P", "interval": "MvAvr03m", "value": 1500.5}]}),
                __import__("hashlib").sha256(key.encode()).hexdigest(), slot.replace(tzinfo=TBILISI) + dt.timedelta(minutes=1)))
            slot += dt.timedelta(minutes=3)
        with self.admin.cursor() as cur:
            cur.executemany("INSERT INTO demandcast.live_records (channel,kind,key,content,content_sha256,received_utc) "
                            "VALUES (%s,%s,%s,%s,%s,%s)", rows)
        self.admin.commit()
        first = live_model.run(self.writer, model=live_nowcast.MODEL, predict=live_nowcast.values, prefix=live_nowcast.PREFIX)
        self.assertGreaterEqual(len(first), 1)
        self.assertEqual(live_model.run(self.writer, model=live_nowcast.MODEL, predict=live_nowcast.values, prefix=live_nowcast.PREFIX), [])
        values = self.app.execute("SELECT horizon, count(*), min(value), max(value) FROM demandcast.issued "
                                  "WHERE model='live_nowcast' GROUP BY horizon").fetchall()
        for horizon, n, low, high in values:
            self.assertEqual(n, pgstore.horizon_sizes()[horizon])
            self.assertEqual((low, high), (1500.5, 1500.5))   # flat week: ratio 1, exact source value

    def test_live_xgboost_issues_through_the_writer_role(self):
        """src.live_xgb on twelve days of flat synthetic GSE slots; a repeat run issues nothing."""
        from psycopg.types.json import Jsonb
        from src import live_model, live_xgb
        now = self.admin.execute("SELECT clock_timestamp()").fetchone()[0]
        local = now.astimezone(TBILISI).replace(tzinfo=None, second=0, microsecond=0)
        slot = local.replace(minute=local.minute - local.minute % 3) - dt.timedelta(days=12)
        rows = []
        while slot <= local - dt.timedelta(minutes=3):
            key = slot.strftime("%Y-%m-%dT%H:%M")
            rows.append(("gse", "actual", key, Jsonb({"slot": key, "period": "03M", "values": [
                {"block": "TOTAL CONSUMPTION", "b3": "", "el": "P", "interval": "MvAvr03m", "value": 1500.5}]}),
                __import__("hashlib").sha256(key.encode()).hexdigest(), slot.replace(tzinfo=TBILISI) + dt.timedelta(minutes=1)))
            slot += dt.timedelta(minutes=3)
        with self.admin.cursor() as cur:
            cur.executemany("INSERT INTO demandcast.live_records (channel,kind,key,content,content_sha256,received_utc) "
                            "VALUES (%s,%s,%s,%s,%s,%s)", rows)
        self.admin.commit()
        first = live_model.run(self.writer, model=live_xgb.MODEL, predict=live_xgb.values,
                               prefix=live_xgb.PREFIX, days_back=live_xgb.DAYS)
        self.assertGreaterEqual(len(first), 1)
        self.assertEqual(live_model.run(self.writer, model=live_xgb.MODEL, predict=live_xgb.values,
                                        prefix=live_xgb.PREFIX, days_back=live_xgb.DAYS), [])
        values = self.app.execute("SELECT horizon, count(*), min(value), max(value) FROM demandcast.issued "
                                  "WHERE model='live_xgboost' GROUP BY horizon").fetchall()
        for horizon, n, low, high in values:
            self.assertEqual(n, pgstore.horizon_sizes()[horizon])
            self.assertAlmostEqual(low, 1500.5, places=3)   # flat series: correction ~0
            self.assertAlmostEqual(high, 1500.5, places=3)
