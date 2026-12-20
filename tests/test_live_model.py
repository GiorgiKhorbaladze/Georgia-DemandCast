"""live_week_ratio on synthetic hours (no database)."""
import unittest
from datetime import datetime, timedelta

from src import live_model as lm

NOW = datetime(2026, 3, 20, 10, 30)  # local


def week(level=1000.0, recent=1100.0):
    """Ten days of hours; the last 3 complete hours (07-10) at `recent`, the rest at `level`."""
    hours, t = {}, NOW.replace(minute=0) - timedelta(days=10)
    while t < NOW.replace(minute=0):
        hours[lm.key(t)] = recent if t >= NOW.replace(minute=0) - timedelta(hours=3) else level
        t += timedelta(hours=1)
    return hours


class Model(unittest.TestCase):
    def test_week_ago_value_scaled_by_recent_level(self):
        grid = [("2026-03-20/12", "forecast"), ("2026-03-21/1", "forecast")]
        vals, newest = lm.values(week(), grid, NOW)
        self.assertEqual(newest, datetime(2026, 3, 20, 9))
        self.assertAlmostEqual(vals[0], 1000.0 * 1.1)
        self.assertAlmostEqual(vals[1], 1000.0 * 1.1)

    def test_any_missing_hour_skips_instead_of_inventing(self):
        hours = week()
        del hours[lm.key(datetime(2026, 3, 13, 11))]           # week-ago reference of target 2026-03-20/12
        self.assertEqual(lm.values(hours, [("2026-03-20/12", "forecast")], NOW), (None, None))
        hours = week()
        del hours[lm.key(datetime(2026, 3, 20, 8))]            # breaks the recent consecutive run
        self.assertEqual(lm.values(hours, [("2026-03-20/12", "forecast")], NOW), (None, None))

    def test_uses_only_hours_ended_by_issue_time(self):
        hours = week()
        hours[lm.key(datetime(2026, 3, 20, 10))] = 9e9         # the hour in progress at 10:30
        vals, newest = lm.values(hours, [("2026-03-20/12", "forecast")], NOW)
        self.assertEqual(newest, datetime(2026, 3, 20, 9))
        self.assertAlmostEqual(vals[0], 1100.0)


if __name__ == "__main__":
    unittest.main()
