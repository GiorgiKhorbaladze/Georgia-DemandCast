"""live_model.run Day-Ahead versioning against real tables (PostgreSQL, synthetic).

The issue time is the database clock; to replay a day it is substituted in the connection wrapper
and the batch is written with the issue time given, bypassing the server-side guard, which has its
own boundary tests (test_da_decision). What is tested here is the issuer: repeated runs, one new
version only when the input cutoff advances, no duplicate at the same cutoff, versions immutable,
concurrent runs serialised, and no Day-Ahead issue after D-1 17:00:00.
"""
import datetime as dt
import os
import threading
import unittest
import uuid
from unittest.mock import patch

from src import live_model, pgstore, score_live

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
UTC = dt.timezone.utc
DAY = dt.date(2031, 5, 6)             # synthetic; far from the real clock


def local(h, m=0, s=0, us=0):
    return dt.datetime.combine(DAY, dt.time(h, m, s, us)) - dt.timedelta(hours=4)   # Tbilisi -> UTC (naive)


class Clock:
    """Wraps a connection so that `SELECT clock_timestamp()` returns a chosen instant."""

    def __init__(self, conn, at):
        self.conn, self.at = conn, at.replace(tzinfo=UTC)

    def execute(self, q, *a, **k):
        if q.strip() == "SELECT clock_timestamp()":
            at = self.at

            class R:
                def fetchone(self):
                    return (at,)
            return R()
        return self.conn.execute(q, *a, **k)

    def transaction(self):
        return self.conn.transaction()


def direct_issue(conn, model, version, horizon, cut, batch, weather="none"):
    at = conn.at
    rid = uuid.uuid4()
    conn.conn.execute("INSERT INTO demandcast.forecast_batches (run_id, issued_at, model, model_version, horizon,"
                      " input_cutoff, weather_vintage, payload_sha256) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                      (rid, at, model, version, horizon, cut, weather, "0" * 64))
    for i, v in enumerate(batch):
        conn.conn.execute("INSERT INTO demandcast.forecast_values (run_id, position, target, timing, value)"
                          " VALUES (%s,%s,%s,%s,%s)", (rid, i, v["target"], v["timing"], v["value"]))
    return rid


def predict(hours, grid, now_local):
    """Fake model; like the real ones it reports the START of the newest complete input hour."""
    return [1000.0 + now_local.hour] * len(grid), now_local.replace(minute=0, second=0, microsecond=0) - dt.timedelta(hours=1)


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Issuer(unittest.TestCase):
    def setUp(self):
        import psycopg
        self.pg = psycopg
        c = psycopg.connect(DSN, autocommit=True)
        c.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        c.close()
        self.admin = pgstore.connect(DSN)
        pgstore.apply_schema(self.admin, [pgstore.ROOT / "db" / n for n in
                                          ("001_schema.sql", "002_supabase.sql", "003_ops.sql", "008_da_decision_1700.sql")])
        self.admin.commit()
        p = patch.object(pgstore, "issue_forecast", direct_issue)   # once per test: threads must not patch
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.admin.close()

    def run_at(self, at, conn=None):
        own = conn is None
        conn = conn or pgstore.connect(DSN)
        try:
            ids = live_model.run(Clock(conn, at), predict=predict)
            conn.commit()
            return ids
        finally:
            if own:
                conn.close()

    def da(self):
        rows = self.admin.execute("SELECT run_id, issued_at, input_cutoff FROM demandcast.forecast_batches "
                                  "WHERE horizon='day_ahead' ORDER BY issued_at").fetchall()
        self.admin.rollback()
        return rows

    def test_versions_advance_with_cutoff_no_duplicates(self):
        self.run_at(local(8, 5))
        self.run_at(local(8, 40))                     # same cutoff (label 8): no second version
        self.run_at(local(12, 5))
        self.run_at(local(16, 59, 59))
        self.run_at(local(16, 59, 59))                # repeat: nothing new
        cuts = [r[2] for r in self.da()]
        self.assertEqual(cuts, [f"{DAY}/8", f"{DAY}/12", f"{DAY}/16"])

    def test_delayed_actuals_never_advance_the_cutoff(self):
        """At 16:05 the 15:00-16:00 hour has not arrived (newest complete input = 14:00-15:00, label 15):
        the version is stored with cutoff /15, not the wall-clock /16. A repeat while still delayed
        adds nothing; once the hour arrives (16:52) a new version /16 is issued."""
        arrived = {"newest": None}

        def delayed(hours, grid, now_local):
            return [1.0] * len(grid), arrived["newest"]
        arrived["newest"] = dt.datetime.combine(DAY, dt.time(14))
        for at in (local(16, 5), local(16, 20)):
            with patch.object(live_model, "values", delayed):
                c = pgstore.connect(DSN)
                live_model.run(Clock(c, at), predict=delayed)
                c.commit()
                c.close()
        arrived["newest"] = dt.datetime.combine(DAY, dt.time(15))
        c = pgstore.connect(DSN)
        live_model.run(Clock(c, local(16, 52)), predict=delayed)
        c.commit()
        c.close()
        self.assertEqual([r[2] for r in self.da()], [f"{DAY}/15", f"{DAY}/16"])

    def test_no_day_ahead_after_1700(self):
        self.run_at(local(17, 0, 0))                  # inclusive: allowed
        self.run_at(local(17, 0, 0, 1))               # 17:00:00.000001: not in the window
        self.run_at(local(18, 30))
        self.assertEqual([r[1].astimezone(UTC).replace(tzinfo=None) for r in self.da()], [local(17, 0, 0)])

    def test_versions_immutable(self):
        self.run_at(local(9, 10))
        rid = self.da()[0][0]
        for q in ("UPDATE demandcast.forecast_values SET value = 0 WHERE run_id = %s",
                  "DELETE FROM demandcast.forecast_batches WHERE run_id = %s"):
            with self.assertRaises(self.pg.Error):
                self.admin.execute(q, (rid,))
            self.admin.rollback()
        self.run_at(local(10, 10))
        self.assertEqual(len(self.da()), 2)

    def test_concurrent_runs_issue_once(self):
        errors, conns = [], [pgstore.connect(DSN) for _ in range(4)]
        barrier = threading.Barrier(4)

        def go(c):
            try:
                barrier.wait()
                self.run_at(local(11, 20), conn=c)
            except Exception as exc:
                errors.append(exc)
        ts = [threading.Thread(target=go, args=(c,)) for c in conns]
        [t.start() for t in ts]
        [t.join() for t in ts]
        [c.close() for c in conns]
        self.assertEqual(errors, [])
        self.assertEqual(len(self.da()), 1)
        n = self.admin.execute("SELECT count(*) FROM demandcast.forecast_batches WHERE horizon='rolling24'").fetchone()[0]
        self.admin.rollback()
        self.assertEqual(n, 1)

    def test_roles_over_a_replayed_day(self):
        for h in (8, 13, 16):
            self.run_at(local(h, 30))
        q = score_live.VERSIONS.replace("split_part(target,'/',1) <= (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Tbilisi')::date::text", "true")
        roles = {(r[3].astimezone(UTC) + dt.timedelta(hours=4)).hour: r[8]
                 for r in self.admin.execute(q).fetchall() if r[2].endswith("/1")}
        self.admin.rollback()
        self.assertEqual(roles, {8: "fallback", 13: "preliminary", 16: "final"})
