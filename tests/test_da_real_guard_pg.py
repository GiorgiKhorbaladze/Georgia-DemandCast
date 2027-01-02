"""End to end with the REAL installed db/008 guard and the server clock, deterministic: a disposable
cluster runs under libfaketime at fixed instants of a synthetic day (tests/pg_faketime.py).
Covers: versions only when the input cutoff advances, no duplicate at the same cutoff, refusal after
D-1 17:00, immutable versions, final/fallback/preliminary roles, the GSE version compared at the
decision time (D-1 17:00) vs at issue time, a GSE release after 17:00 never used, and that scoring
only reads (append-only records, repeatable result)."""
import datetime as dt
import unittest

from tests import pg_faketime as F

DAY = dt.date(2031, 5, 6)                       # target day D; decisions are made on D-1
PREV = DAY - dt.timedelta(days=1)


def utc(day, h, m=0, s=0):
    return (dt.datetime.combine(day, dt.time(h, m, s)) - dt.timedelta(hours=4)).strftime("%Y-%m-%d %H:%M:%S")


def predict(hours, grid, now_local):
    """Fake model; like the real ones it reports the START of the newest complete input hour."""
    return [1000.0 + now_local.hour] * len(grid), now_local.replace(minute=0, second=0, microsecond=0) - dt.timedelta(hours=1)


@unittest.skipUnless(F.available() or F.REQUIRED, "libfaketime or PostgreSQL server binaries not installed")
class RealGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = F.Cluster()

    @classmethod
    def tearDownClass(cls):
        cls.cluster.close()

    def conn_at(self, day, h, m=0, s=0):
        from src import pgstore
        c = pgstore.connect(self.cluster.at(utc(day, h, m, s)))
        self.addCleanup(c.close)
        return c

    def run_issuer(self, day, h, m=0, s=0):
        from src import live_model
        c = self.conn_at(day, h, m, s)
        live_model.run(c, predict=predict)
        c.commit()
        c.close()

    def batches(self, c):
        rows = c.execute("SELECT run_id, input_cutoff FROM demandcast.forecast_batches "
                         "WHERE horizon = 'day_ahead' AND model <> 'probe' ORDER BY issued_at").fetchall()
        c.rollback()
        return rows

    def test_day_replay(self):
        import psycopg
        from psycopg.types.json import Jsonb
        from src import pgstore, score_live
        from src.live.hourly import expected_slots
        c = self.conn_at(PREV, 7)
        pgstore.apply_schema(c, [pgstore.ROOT / "db" / n for n in
                                 ("001_schema.sql", "002_supabase.sql", "003_ops.sql", "008_da_decision_1700.sql")])
        c.commit()
        c.close()
        for h, m, s in ((8, 5, 0), (8, 40, 0), (12, 5, 0), (14, 5, 0), (16, 59, 50), (17, 0, 5), (18, 30, 0)):
            self.run_issuer(PREV, h, m, s)
        # the installed function itself, called directly just before and just after D-1 17:00
        probe = [{"target": f"{DAY}/{h}", "timing": "forecast", "value": 1.0} for h in range(1, 25)]
        c = self.conn_at(PREV, 16, 59, 57)
        self.assertTrue(pgstore.issue_forecast(c, "probe", "1", "day_ahead", f"{PREV}/16", probe))
        c.commit()
        c.close()
        c = self.conn_at(PREV, 17, 0, 3)
        with self.assertRaises(psycopg.Error) as ctx:
            pgstore.issue_forecast(c, "probe", "1", "day_ahead", f"{PREV}/17", probe)
        self.assertIn("issued_after_decision_time (D-1 17:00 Tbilisi)", str(ctx.exception))
        c.rollback()
        c.close()

        # GSE Day-Ahead releases for D, received at 07:30 (1010), 16:30 (1020) and 17:30 (1030) on D-1
        c = self.conn_at(DAY + dt.timedelta(days=1), 1, 30)
        self.assertEqual([b[1] for b in self.batches(c)], [f"{PREV}/8", f"{PREV}/12", f"{PREV}/14", f"{PREV}/16"])
        with self.assertRaises(psycopg.Error):                  # the installed guard, not the issuer
            pgstore.issue_forecast(c, "m", "1", "day_ahead", f"{PREV}/24",
                                   [{"target": f"{DAY}/{h}", "timing": "forecast", "value": 1.0} for h in range(1, 25)])
        c.rollback()
        rid = self.batches(c)[0][0]
        for q in ("UPDATE demandcast.forecast_values SET value = 0 WHERE run_id = %s",
                  "DELETE FROM demandcast.forecast_batches WHERE run_id = %s"):
            with self.assertRaises(psycopg.Error):
                c.execute(q, (rid,))
            c.rollback()
        for hh, mm, value in ((7, 30, 1010), (16, 30, 1020), (17, 30, 1030)):
            c.execute("INSERT INTO demandcast.live_records (channel, kind, key, content, content_sha256, received_utc)"
                      " VALUES ('gse', 'forecast', %s, %s, %s, %s::timestamptz)",
                      (str(DAY), Jsonb({"date": str(DAY), "rows": {"Total Consumption": [value] * 24}}),
                       str(value) * 16, utc(PREV, hh, mm) + "+00"))
        c.commit()
        for slot in expected_slots(str(DAY), 1, "end"):
            pgstore.ingest_live(c, "gse", "actual", slot, {"slot": slot, "period": "03M", "values": [
                {"block": "TOTAL CONSUMPTION", "b3": "", "el": "P", "interval": "MvAvr03m", "value": 1000}]})
        c.commit()

        def one(role, gse_at):
            f = score_live.score(c, role=role, gse_at=gse_at)
            c.rollback()
            f = f[f.hour == 1]
            return None if f.empty else (f.iloc[0].demandcast, f.iloc[0].gse)
        self.assertEqual(one("final", "decision"), (1016.0, 1020.0))
        self.assertEqual(one("final", "issue"), (1016.0, 1020.0))
        self.assertEqual(one("preliminary", "decision"), (1014.0, 1020.0))   # 4 versions: the one before final
        self.assertEqual(one("preliminary", "issue"), (1014.0, 1010.0))
        for role in ("final", "preliminary", "fallback"):                        # one row per target hour
            f = score_live.score(c, role=role)
            c.rollback()
            self.assertEqual(len(f), len(f.drop_duplicates(["model", "date", "hour"])), role)
        self.assertEqual(one("fallback", "decision"), (1008.0, 1020.0))
        self.assertEqual(one("fallback", "issue"), (1008.0, 1010.0))
        self.assertEqual(one("final", "decision"), (1016.0, 1020.0))   # repeatable; 1030 (after 17:00) never used
        with self.assertRaises(psycopg.Error):
            c.execute("UPDATE demandcast.live_records SET content_sha256 = 'x'")
        c.rollback()


if __name__ == "__main__":
    unittest.main()
