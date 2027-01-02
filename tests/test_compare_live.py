"""Plan/forecast vs actual matching on synthetic records (no database)."""
import unittest
from datetime import datetime, timedelta, timezone

from src import compare_live as cl
from src.live import TBILISI
from src.live.hourly import expected_slots

DAY = "2026-03-10"
NOW = datetime(2026, 3, 12, tzinfo=timezone.utc)


def stamp(local):
    return local.replace(tzinfo=TBILISI).astimezone(timezone.utc)


def actual_rows(day, hour, value, drop=0):
    slots = expected_slots(day, hour, "end")[drop:]
    return [("actual", s, stamp(datetime.fromisoformat(s)) + timedelta(minutes=1), [value]) for s in slots]


class Matching(unittest.TestCase):
    def test_complete_hours_only_and_plan_before_the_day(self):
        records = actual_rows(DAY, 5, 1000.5) + actual_rows(DAY, 6, 1200.0, drop=1)
        early = [float(h) for h in range(1, 25)]
        late = [9999.0] * 24
        records += [("forecast", DAY, stamp(datetime(2026, 3, 9, 15)), early),
                    ("forecast", DAY, stamp(datetime(2026, 3, 10, 9)), late)]  # revised during the day: not the plan
        act = cl.actuals(records, [DAY], NOW)
        self.assertEqual(act, {(DAY, 5): 1000.5})          # hour 6 misses one slot: left out, not filled
        plan = cl.plans(records, [DAY])
        self.assertEqual(plan[DAY, 5], 5.0)

    def test_lead_time_picks_the_latest_eligible_issue(self):
        start = cl.hour_start(DAY, 10).astimezone(timezone.utc)
        rows = [("m", "archive-v1/2026-03-01/x", f"{DAY}/10", start - timedelta(hours=7), 1.0),
                ("m", "archive-v1/2026-03-01/x", f"{DAY}/10", start - timedelta(hours=2), 2.0),
                ("m", "archive-v1/2026-03-01/x", f"{DAY}/10", start - timedelta(minutes=30), 3.0)]
        self.assertEqual(cl.pick_issues(rows, 1)["m", DAY, 10][0], 2.0)
        self.assertEqual(cl.pick_issues(rows, 6)["m", DAY, 10][0], 1.0)
        da = [("m", "v", f"{DAY}/10", stamp(datetime(2026, 3, 9, 11)), 4.0),
              ("m", "v", f"{DAY}/10", stamp(datetime(2026, 3, 9, 13)), 5.0),
              ("m", "v", f"{DAY}/10", stamp(datetime(2026, 3, 9, 17)), 6.0),                 # 17:00:00: allowed
              ("m", "v", f"{DAY}/10", stamp(datetime(2026, 3, 9, 17, 0, 0, 1)), 7.0)]       # after 17:00
        self.assertEqual(cl.pick_issues(da, "decision")["m", DAY, 10][0], 6.0)
        self.assertEqual(cl.pick_issues(da, "legacy1200")["m", DAY, 10][0], 4.0)         # labelled legacy variant

    def test_gse_plan_is_the_version_received_by_the_same_decision_time(self):
        def rec(local, value):
            return ("forecast", DAY, stamp(local), [value] * 24)
        records = [rec(datetime(2026, 3, 9, 11), 1.0), rec(datetime(2026, 3, 9, 16, 59), 2.0),
                   rec(datetime(2026, 3, 9, 17, 0, 0, 1), 3.0), rec(datetime(2026, 3, 9, 23), 4.0)]
        self.assertEqual(cl.plans(records, [DAY], "decision")[DAY, 1], 2.0)
        self.assertEqual(cl.plans(records, [DAY], "legacy1200")[DAY, 1], 1.0)
        self.assertEqual(cl.plans(records, [DAY])[DAY, 1], 4.0)                           # plan page: before the day

    def test_metrics(self):
        m = cl.metrics([110.0, 90.0, None], [100.0, 100.0, 100.0])
        self.assertEqual(m["hours"], 2)
        self.assertAlmostEqual(m["MAE"], 10.0)
        self.assertAlmostEqual(m["WAPE %"], 10.0)
        self.assertAlmostEqual(m["bias"], 0.0)


if __name__ == "__main__":
    unittest.main()


class Review(unittest.TestCase):
    """QA on f3e8b8d: lead boundaries, receipt validity and the today/tomorrow chart."""

    def test_six_day_lead_boundary(self):
        horizon, lead = cl.LEADS["d6"]
        self.assertEqual((horizon, lead), ("d7", 144))
        self.assertEqual(cl.LEAD_NAMES["d6"][1], "6 days ahead")
        start = cl.hour_start(DAY, 10).astimezone(timezone.utc)
        exact = [("m", "v", f"{DAY}/10", start - timedelta(hours=144), 1.0)]
        late = [("m", "v", f"{DAY}/10", start - timedelta(hours=144) + timedelta(minutes=1), 2.0)]
        self.assertIn(("m", DAY, 10), cl.pick_issues(exact, lead))
        self.assertNotIn(("m", DAY, 10), cl.pick_issues(late, lead))

    def test_seven_day_lead_is_not_offered_because_it_cannot_exist(self):
        from src import pgstore
        issued = datetime(2026, 3, 1, 8, 7, tzinfo=timezone.utc)
        _, grid = pgstore.grid("d7", issued)
        day, label = grid[-1][0].split("/")
        lead = cl.hour_start(day, int(label)).astimezone(timezone.utc) - issued
        self.assertLess(lead, timedelta(hours=168))
        self.assertNotIn("d7", cl.LEADS)

    def test_record_received_before_its_slot_is_invalid(self):
        rows = actual_rows(DAY, 5, 1000.0)
        kind, slot, _, value = rows[0]
        rows[0] = (kind, slot, stamp(datetime.fromisoformat(slot)) - timedelta(minutes=1), value)
        self.assertEqual(cl.actuals(rows, [DAY], NOW), {})

    def test_today_chart_shows_actual_and_both_plans(self):
        import pandas as pd
        from datetime import date
        from src.dashboard.simple import today_traces
        today = date(2026, 12, 19)
        frame = pd.DataFrame({"date": ["2026-12-19"] * 2, "hour": [1, 2],
                              "time": pd.to_datetime(["2026-12-19 00:00", "2026-12-19 01:00"]),
                              "actual": [1500.0, None], "plan": [1490.0, 1480.0]})
        feed = [{"date": "2026-12-19", "values": [1.0] * 24}, {"date": "2026-12-20", "values": [2.0] * 24}]
        names = [t[0] for t in today_traces(frame, feed, today, ka=False)]
        self.assertEqual(names, ["Actual", "Plan, today", "Plan, tomorrow"])
        tomorrow = today_traces(frame, feed, today, ka=False)[-1]
        self.assertEqual(str(tomorrow[1][0]), "2026-12-20 00:00:00")
        self.assertEqual(list(tomorrow[2]), [2.0] * 24)
        names = [t[0] for t in today_traces(None, feed, today, ka=False)]   # no store: plans only
        self.assertEqual(names, ["Plan, today", "Plan, tomorrow"])
