"""Regression for the 2026-12-29 owner report: card showed slot 12:36 while the chart's Actual
line ended ~04:00, because the store (pg-sync) had slots only to 05:48."""
import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from src.compare_live import actuals, plan_vs_actual
from src.dashboard.simple import STORE_LAG_WARN_MINUTES, freshness, provisional_hour
from src.live import TBILISI

DAY = "2026-12-29"


def records(last_slot):
    """3-minute actual records from 00:03 to last_slot, received 2 min after each slot."""
    out, t = [], datetime(2026, 12, 29, 0, 3)
    while t <= last_slot:
        out.append(("actual", t.strftime("%Y-%m-%dT%H:%M"), (t + timedelta(minutes=2)).replace(tzinfo=TBILISI), [1500.0 + t.hour]))
        t += timedelta(minutes=3)
    return out


NOW = datetime(2026, 12, 29, 12, 40, tzinfo=TBILISI).astimezone(timezone.utc)


class StoreLag(unittest.TestCase):
    def test_stale_store_ends_at_its_last_complete_hour(self):
        act = actuals(records(datetime(2026, 12, 29, 5, 48)), [DAY], NOW)
        self.assertEqual(max(h for _, h in act), 5)          # label 5 = 04:00-05:00, hour start 04:00
        self.assertNotIn((DAY, 6), act)                       # 05:03-05:48 is incomplete: never a fact

    def test_fresh_store_reaches_the_last_complete_hour(self):
        act = actuals(records(datetime(2026, 12, 29, 12, 36)), [DAY], NOW)
        self.assertEqual(max(h for _, h in act), 12)          # 11:00-12:00 complete; 12:xx is not

    def test_freshness_warns_for_collection_delay(self):
        info, warn = freshness(("2026-12-29T05:48", datetime(2026, 12, 29, 1, 52, tzinfo=timezone.utc)),
                               {"latest_slot": "2026-12-29T12:36"}, NOW.astimezone(TBILISI))
        self.assertTrue(warn)
        self.assertEqual((info["now"], info["live_slot"], info["stored_slot"]), ("12:40", "12:36", "2026-12-29T05:48"))
        _, warn = freshness(("2026-12-29T12:00", None), {"latest_slot": "2026-12-29T12:36"}, NOW.astimezone(TBILISI))
        self.assertFalse(warn)
        self.assertGreater(STORE_LAG_WARN_MINUTES, 60)

    def test_freshness_without_store(self):
        info, warn = freshness(None, {"latest_slot": "2026-12-29T12:36"}, NOW.astimezone(TBILISI))
        self.assertFalse(warn)
        self.assertIsNone(info["stored_slot"])


class Provisional(unittest.TestCase):
    def frame(self, hours):
        return pd.DataFrame([(DAY, h, pd.Timestamp(DAY) + pd.Timedelta(hours=h - 1), 1500.0, None) for h in hours],
                            columns=["date", "hour", "time", "actual", "plan"])

    def test_incomplete_current_hour_is_marked_not_filled(self):
        live = [{"date": DAY, "hour_label": 13, "mean": 1600.0, "slots": 4, "complete": False}]
        x, y, n = provisional_hour(live, self.frame([1, 2]), pd.Timestamp(DAY).date())
        self.assertEqual((x, y, n), (pd.Timestamp("2026-12-29 12:00"), 1600.0, 4))

    def test_complete_or_stored_hour_not_shown_as_provisional(self):
        today = pd.Timestamp(DAY).date()
        self.assertIsNone(provisional_hour([{"date": DAY, "hour_label": 13, "mean": 1.0, "slots": 20, "complete": True}], None, today))
        self.assertIsNone(provisional_hour([{"date": DAY, "hour_label": 2, "mean": 1.0, "slots": 3, "complete": False}],
                                           self.frame([1, 2]), today))
        self.assertIsNone(provisional_hour([{"date": "2026-12-28", "hour_label": 24, "mean": 1.0, "slots": 3, "complete": False}], None, today))


if __name__ == "__main__":
    unittest.main()
