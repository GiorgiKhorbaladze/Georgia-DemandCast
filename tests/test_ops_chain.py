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
                                         ("001_schema.sql", "002_supabase.sql", "003_ops.sql")])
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
        self.assertEqual(frame.iloc[0].gse_ae, 10)
