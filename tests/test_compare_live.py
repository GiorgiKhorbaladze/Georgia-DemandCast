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
              ("m", "v", f"{DAY}/10", stamp(datetime(2026, 3, 9, 13)), 5.0)]   # after 12:00: not day-ahead
        self.assertEqual(cl.pick_issues(da, None)["m", DAY, 10][0], 4.0)

    def test_metrics(self):
        m = cl.metrics([110.0, 90.0, None], [100.0, 100.0, 100.0])
        self.assertEqual(m["hours"], 2)
        self.assertAlmostEqual(m["MAE"], 10.0)
        self.assertAlmostEqual(m["WAPE %"], 10.0)
        self.assertAlmostEqual(m["bias"], 0.0)


if __name__ == "__main__":
    unittest.main()
