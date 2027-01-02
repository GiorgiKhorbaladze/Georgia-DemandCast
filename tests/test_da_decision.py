"""One Day-Ahead decision time everywhere: issued_at <= D-1 17:00:00 Asia/Tbilisi, inclusive
(owner-confirmed, Source-Discovery 4b; db/008). Boundary cases 16:59 / 17:00 / 17:01."""
import datetime as dt
import os
import unittest
from pathlib import Path

from src import pgstore
from src.forecast import registry

ROOT = Path(__file__).resolve().parents[1]
DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
UTC = dt.timezone.utc


class Callers(unittest.TestCase):
    def test_registry_decision(self):
        self.assertEqual(registry.DECISION["day_ahead"], (1, 17))
        self.assertEqual(registry.decision_utc("day_ahead", dt.date(2027, 1, 3)), dt.datetime(2027, 1, 2, 13, tzinfo=UTC))

    def test_grid_switches_target_day_at_1700(self):
        for utc_time, day in (("12:59:59", "2027-01-03"), ("13:00:00", "2027-01-03"),
                              ("13:00:00.000001", "2027-01-04"), ("13:01:00", "2027-01-04"),
                              ("08:30:00", "2027-01-03"), ("19:59:59.999999", "2027-01-04"),
                              ("20:00:00", "2027-01-04")):            # 20:00 UTC = 00:00 Jan 3 Tbilisi -> Jan 4
            now = dt.datetime.fromisoformat(f"2027-01-02T{utc_time}+00:00")
            self.assertEqual(pgstore.grid("day_ahead", now)[1][0][0], f"{day}/1", utc_time)

    def test_grid_timezone_conversion(self):
        from zoneinfo import ZoneInfo
        same = dt.datetime(2027, 1, 2, 17, 0, tzinfo=ZoneInfo("Asia/Tbilisi"))        # aware non-UTC input
        self.assertEqual(pgstore.grid("day_ahead", same)[1][0][0], "2027-01-03/1")
        late = same + dt.timedelta(microseconds=1)
        self.assertEqual(pgstore.grid("day_ahead", late)[1][0][0], "2027-01-04/1")

    def test_all_layers_agree_at_each_boundary(self):
        """grid target day, file-registry acceptance and scoring eligibility, at 16:59, 17:00,
        17:00:00.000001 and 17:01 Tbilisi; the DB guard for the same instants is in Database."""
        import tempfile
        from src.score_live import _match
        for utc, accepted in (("12:59:00", True), ("13:00:00", True), ("13:00:00.000001", False), ("13:01:00", False)):
            now = dt.datetime.fromisoformat(f"2027-01-02T{utc}+00:00")
            cut, grid = pgstore.grid("day_ahead", now)
            self.assertEqual(grid[0][0] == "2027-01-03/1", accepted, utc)
            decision = registry.decision_utc("day_ahead", dt.date(2027, 1, 3))
            self.assertEqual(now <= decision, accepted, utc)
            with tempfile.TemporaryDirectory() as d:
                path = f"{d}/r.jsonl"
                call = lambda: registry.issue(path, "m", "v", ("2027-01-02", 12), [("2027-01-03", h) for h in range(1, 25)],
                                              [1.0] * 24, "day_ahead", clock=lambda: now)
                if accepted:
                    call()
                else:
                    with self.assertRaises(ValueError):
                        call()
            rows = [("actual", f"2027-01-03T00:{m:02d}" if m < 60 else "2027-01-03T01:00", now + dt.timedelta(days=3), [100.0])
                    for m in range(3, 61, 3)]
            rows.append(("forecast", "2027-01-03", now - dt.timedelta(hours=1), list(range(24))))
            got = _match([("m", "v", "2027-01-03/1", now, "id", 100.0, "c", "none")], rows, now + dt.timedelta(days=3))
            self.assertEqual(not got.empty, accepted, utc)

    def test_no_caller_keeps_the_old_1200_rule(self):
        checks = {"src/live_model.py": "< 12", "src/live_nowcast.py": "local.hour < 12", "src/issue.py": "local.hour < 12",
                  "src/score_live.py": "time '12:00'", "src/forecast/registry.py": "(1, 12)",
                  "db/008_da_decision_1700.sql": "interval '12 hours'"}
        for path, old in checks.items():
            self.assertNotIn(old, (ROOT / path).read_text(), path)
        self.assertIn("interval '17 hours' - interval '4 hours'", (ROOT / "db/008_da_decision_1700.sql").read_text())
        self.assertIn(ROOT / "db/008_da_decision_1700.sql", pgstore.SCHEMA_FILES)

    def test_every_caller_window_is_timestamp_precise(self):
        from unittest import mock
        from src import issue, live_nowcast
        from zoneinfo import ZoneInfo
        cases = (("07:59:59.999999", False), ("08:00:00", True), ("16:59:59.999999", True), ("17:00:00", True),
                 ("17:00:00.000001", False), ("17:01:00", False), ("17:59:00", False))
        for t, inside in cases:
            local = dt.datetime.fromisoformat(f"2027-01-02T{t}")
            self.assertEqual(pgstore.in_da_window(local), inside, t)
            self.assertEqual(pgstore.in_da_window(local.replace(tzinfo=ZoneInfo("Asia/Tbilisi"))), inside, t)
            self.assertEqual("day_ahead" in issue.horizons(local.replace(tzinfo=ZoneInfo("Asia/Tbilisi"))), inside, t)
            origin = local.replace(tzinfo=ZoneInfo("Asia/Tbilisi")).astimezone(UTC)
            with mock.patch("src.compare_live.actuals", return_value={}), \
                    mock.patch.object(live_nowcast, "slots", return_value={}), \
                    mock.patch.object(live_nowcast, "forecast", return_value=None) as f:
                live_nowcast.backtest([], [], [origin])
            self.assertEqual(any(len(c.args[3]) == 24 and c.args[3][0].hour == 0 for c in f.call_args_list), inside, t)
        src = (ROOT / "src/live_model.py").read_text()
        self.assertIn('horizon == "day_ahead" and not pgstore.in_da_window(local)', src)
        for path in ("src/live_model.py", "src/live_nowcast.py", "src/issue.py"):
            self.assertNotIn("local.hour < 17", (ROOT / path).read_text(), path)

    def test_old_database_guard_skips_only_day_ahead(self):
        import contextlib
        from unittest import mock
        from src import live_model

        class Conn:
            def transaction(self):
                return contextlib.nullcontext()

        def refuse(conn, model, version, horizon, *a):
            if horizon == "day_ahead":
                raise RuntimeError("issued_after_decision_time (D-1 12:00 Tbilisi, EXPERIMENTAL)")
            return "rid"
        with mock.patch.object(live_model.pgstore, "issue_forecast", side_effect=refuse):
            self.assertIsNone(live_model.issue_one(Conn(), "m", "v", "day_ahead", "c", []))
            self.assertEqual(live_model.issue_one(Conn(), "m", "v", "rolling24", "c", []), "rid")
        with mock.patch.object(live_model.pgstore, "issue_forecast", side_effect=RuntimeError("timing_mismatch")):
            with self.assertRaises(RuntimeError):
                live_model.issue_one(Conn(), "m", "v", "day_ahead", "c", [])
        with mock.patch.object(live_model.pgstore, "issue_forecast",
                               side_effect=RuntimeError("issued_after_decision_time")):
            with self.assertRaises(RuntimeError):                          # never tolerated for rolling24
                live_model.issue_one(Conn(), "m", "v", "rolling24", "c", [])


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Database(unittest.TestCase):
    """The server clock cannot be set, so the guard expression is evaluated by PostgreSQL itself at
    fixed instants, and one real issue checks the installed function end to end."""
    def setUp(self):
        self.conn = pgstore.connect(DSN)
        self.conn.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        self.conn.commit()

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def guard(self):
        src = self.conn.execute("SELECT pg_get_functiondef('demandcast.issue_forecast(jsonb)'::regprocedure)").fetchone()[0]
        line = next(l for l in src.splitlines() if "IF issued > ((target_day" in l)
        return line.split("IF issued >", 1)[1].rsplit("THEN", 1)[0].strip()

    def refused(self, guard, issued_utc, target_day="2027-01-03"):
        expr = guard.replace("target_day", "%(d)s::date")
        return self.conn.execute(f"SELECT %(t)s::timestamptz > {expr}", {"t": issued_utc, "d": target_day}).fetchone()[0]

    def test_installed_guard_boundaries(self):
        pgstore.apply_schema(self.conn, [ROOT / "db/001_schema.sql"])
        old = self.guard()
        self.assertTrue(self.refused(old, "2027-01-02T08:00:01Z"))                  # 001: 12:00 rule
        pgstore.apply_schema(self.conn, [ROOT / "db/008_da_decision_1700.sql"])
        new = self.guard()
        for t, want in (("2027-01-02T12:59:00Z", False), ("2027-01-02T13:00:00Z", False),
                        ("2027-01-02T17:00:00+04:00", False), ("2027-01-02T17:00:00.000001+04:00", True),
                        ("2027-01-02T13:00:00.000001Z", True), ("2027-01-02T13:01:00Z", True),
                        ("2027-01-02T08:00:01Z", False)):
            self.assertEqual(self.refused(new, t), want, t)
        pgstore.apply_schema(self.conn, [ROOT / "db/008_da_decision_1700.sql"])     # idempotent
        self.assertEqual(self.guard(), new)
        grants = self.conn.execute("SELECT has_function_privilege('demandcast_ingest', 'demandcast.issue_forecast(jsonb)', 'EXECUTE'),"
                                   " has_function_privilege('public', 'demandcast.issue_forecast(jsonb)', 'EXECUTE')").fetchone()
        self.assertEqual(grants, (True, False))

    def test_real_issue_follows_the_1700_rule(self):
        import psycopg
        pgstore.apply_schema(self.conn, pgstore.SCHEMA_FILES)
        now = self.conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(UTC)
        local = now + dt.timedelta(hours=4)
        tomorrow = (local.date() + dt.timedelta(days=1)).isoformat()
        cut, grid = pgstore.grid("rolling24", now)
        vals = [{"target": f"{tomorrow}/{h}", "timing": "forecast", "value": 1.0} for h in range(1, 25)]
        if local.time() < dt.time(16, 59):
            self.assertTrue(pgstore.issue_forecast(self.conn, "m", "1", "day_ahead", cut, vals))
        elif local.time() > dt.time(17, 0, 1):
            with self.assertRaises(psycopg.Error) as ctx:
                pgstore.issue_forecast(self.conn, "m", "1", "day_ahead", cut, vals)
            self.assertIn("issued_after_decision_time (D-1 17:00 Tbilisi)", str(ctx.exception))
        else:
            self.skipTest("too close to 17:00 Tbilisi for a wall-clock check")


if __name__ == "__main__":
    unittest.main()
