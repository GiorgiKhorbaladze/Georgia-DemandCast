"""Incomplete current-hour marker on the overview (ported from #58). Synthetic only."""
import unittest
from datetime import date

import pandas as pd

from src.dashboard.simple import current_hour

DAY = date(2026, 12, 31)


def hour(label, slots, mean=1800.0, day="2026-12-31"):
    return {"date": day, "hour_label": label, "mean": mean, "slots": slots, "complete": slots == 20}


class CurrentHour(unittest.TestCase):
    def test_incomplete_newest_hour_marked_at_its_start(self):
        x, y, n = current_hour([hour(9, 20), hour(10, 7, 1812.5)], None, DAY)
        self.assertEqual(x, pd.Timestamp("2026-12-31 09:00"))   # label 10 = 09:00-10:00
        self.assertEqual((y, n), (1812.5, 7))

    def test_complete_newest_hour_not_marked(self):
        self.assertIsNone(current_hour([hour(9, 7), hour(10, 20)], None, DAY))

    def test_stored_complete_hour_not_marked(self):
        frame = pd.DataFrame({"date": ["2026-12-31"], "hour": [10], "actual": [1800.0]})
        self.assertIsNone(current_hour([hour(10, 7)], frame, DAY))

    def test_other_day_or_no_feed(self):
        self.assertIsNone(current_hour([hour(24, 5, day="2026-12-30")], None, DAY))
        self.assertIsNone(current_hour(None, None, DAY))


if __name__ == "__main__":
    unittest.main()
