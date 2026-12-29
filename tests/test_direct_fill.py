"""Display-only direct fill of recent complete hours (fake GSE, no network)."""
import unittest
from datetime import datetime

from src.live import direct_fill
from tests.test_live import FakeHTTP

DAY = "2026-12-29"


class Missing(unittest.TestCase):
    def test_only_complete_unstored_newest_three(self):
        now = datetime(2026, 12, 29, 12, 40)
        self.assertEqual(direct_fill.missing_hours(DAY, set(range(1, 6)), now), [10, 11, 12])
        self.assertEqual(direct_fill.missing_hours(DAY, set(range(1, 12)), now), [12])   # 11:00-12:00
        self.assertEqual(direct_fill.missing_hours(DAY, set(range(1, 13)), now), [])     # 12:xx incomplete

    def test_hour_counts_only_after_its_end(self):
        self.assertEqual(direct_fill.missing_hours(DAY, set(range(1, 12)), datetime(2026, 12, 29, 11, 59)), [])


class Fill(unittest.TestCase):
    def test_complete_hour_mean_matches_slots(self):
        http = FakeHTTP(datetime(2026, 12, 29, 12, 36))
        out = direct_fill.fill(DAY, [12], http=http)
        # hour label 12 = slots 11:03..12:00; FakeHTTP value = 1500 + 10*hour + minute/10
        expected = [1500 + 10 * 11 + m / 10 for m in range(3, 60, 3)] + [1500 + 10 * 12]
        self.assertAlmostEqual(out[12], sum(expected) / 20)
        self.assertEqual(len(http.calls), 20)
        self.assertTrue(all("/fact/" in u for u in http.calls))

    def test_hour_with_missing_slot_not_returned(self):
        http = FakeHTTP(datetime(2026, 12, 29, 12, 36), missing={"2026-12-29T11:30"})
        self.assertEqual(direct_fill.fill(DAY, [12], http=http), {})

    def test_incomplete_hour_not_returned(self):
        http = FakeHTTP(datetime(2026, 12, 29, 12, 36))     # 12:39..13:00 not yet published
        self.assertEqual(direct_fill.fill(DAY, [13], http=http), {})

    def test_gse_down(self):
        self.assertEqual(direct_fill.fill(DAY, [12], http=FakeHTTP(datetime(2026, 12, 29, 12, 36), gse_up=False)), {})


class Gate(unittest.TestCase):
    def test_no_direct_feed_no_fetch(self):
        from unittest import mock
        import src.dashboard.simple as simple
        with mock.patch.object(simple, "cached_direct") as c:
            self.assertEqual(simple.direct_hours(mock.Mock(live={"direct": False}), None, datetime(2026, 12, 29).date()), {})
        self.assertFalse(c.called)


if __name__ == "__main__":
    unittest.main()
