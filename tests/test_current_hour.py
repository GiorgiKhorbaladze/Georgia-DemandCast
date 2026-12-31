"""Incomplete current-hour marker on the overview (ported from #58). Synthetic, deterministic."""
import unittest
from datetime import datetime

import pandas as pd

from src.dashboard.simple import CURRENT_HOUR_FRESH_MINUTES, current_hour
from src.live import TBILISI

NOW = datetime(2026, 12, 31, 9, 25, tzinfo=TBILISI)     # hour in progress: label 10 (09:00-10:00)


def hour(label, slots, mean=1800.0, day="2026-12-31"):
    return {"date": day, "hour_label": label, "mean": mean, "slots": slots, "complete": slots == 20}


class CurrentHour(unittest.TestCase):
    def test_incomplete_current_hour_marked_at_its_start(self):
        x, y, n = current_hour([hour(9, 20), hour(10, 7, 1812.5)], None, NOW, "2026-12-31T09:21")
        self.assertEqual(x, pd.Timestamp("2026-12-31 09:00"))
        self.assertEqual((y, n), (1812.5, 7))

    def test_previous_hour_incomplete_bucket_not_called_current(self):
        # only label 9 (08:00-09:00) exists, incomplete: it is not the hour in progress
        self.assertIsNone(current_hour([hour(9, 12)], None, NOW, "2026-12-31T09:21"))

    def test_stale_or_absent_feed_suppressed(self):
        stale = (NOW.replace(tzinfo=None) - pd.Timedelta(minutes=CURRENT_HOUR_FRESH_MINUTES + 1)).strftime("%Y-%m-%dT%H:%M")
        self.assertIsNone(current_hour([hour(10, 3)], None, NOW, stale))
        self.assertIsNone(current_hour([hour(10, 3)], None, NOW, None))
        self.assertIsNone(current_hour([hour(10, 3)], None, NOW, "2026-12-31T09:40"))   # future slot: clock mismatch

    def test_complete_or_stored_hour_not_marked(self):
        self.assertIsNone(current_hour([hour(10, 20)], None, NOW, "2026-12-31T09:21"))
        frame = pd.DataFrame({"date": ["2026-12-31"], "hour": [10], "actual": [1800.0]})
        self.assertIsNone(current_hour([hour(10, 7)], frame, NOW, "2026-12-31T09:21"))

    def test_exact_hour_boundary_suppressed(self):
        # 09:00 sharp: slot 09:00 closes label 9 ('end' grouping); label 10 has no slot yet
        at = datetime(2026, 12, 31, 9, 0, tzinfo=TBILISI)
        self.assertIsNone(current_hour([hour(9, 12)], None, at, "2026-12-31T09:00"))
        # first slot of the new hour arrives: label 10 is current
        later = datetime(2026, 12, 31, 9, 3, 30, tzinfo=TBILISI)
        self.assertEqual(current_hour([hour(9, 12), hour(10, 1)], None, later, "2026-12-31T09:03")[2], 1)

    def test_newest_slot_from_previous_hour_suppressed(self):
        # feed fresh (<= 15 min) but its newest slot still belongs to label 9
        self.assertIsNone(current_hour([hour(9, 12), hour(10, 1)], None,
                                       datetime(2026, 12, 31, 9, 10, tzinfo=TBILISI), "2026-12-31T09:00"))

    def test_slot_keys_are_naive_tbilisi_like_hourly(self):
        from src.live import slot_key
        from src.live.hourly import expected_slots
        self.assertEqual(expected_slots("2026-12-31", 10)[0], "2026-12-31T09:03")
        self.assertEqual(expected_slots("2026-12-31", 10)[-1], "2026-12-31T10:00")
        self.assertEqual(slot_key(datetime(2026, 12, 31, 9, 21)), "2026-12-31T09:21")

    def test_naive_now_rejected(self):
        with self.assertRaises(ValueError):
            current_hour([], None, datetime(2026, 12, 31, 9, 25), "2026-12-31T09:21")


if __name__ == "__main__":
    unittest.main()
