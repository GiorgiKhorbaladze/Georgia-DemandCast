import unittest
from datetime import date, datetime, timedelta

from src.hour_mapping import TBILISI, gse_index, interval


class HourMapping(unittest.TestCase):
    def test_labels_map_to_index(self):
        self.assertEqual([gse_index(h) for h in range(1, 25)], list(range(24)))

    def test_first_and_last_interval(self):
        d = date(2026, 12, 7)
        self.assertEqual(interval(d, 1), (datetime(2026, 12, 7, 0, tzinfo=TBILISI), datetime(2026, 12, 7, 1, tzinfo=TBILISI)))
        start, end = interval(d, 24)
        self.assertEqual(start, datetime(2026, 12, 7, 23, tzinfo=TBILISI))
        self.assertEqual(end, datetime(2026, 12, 8, 0, tzinfo=TBILISI))
        self.assertEqual(end - start, timedelta(hours=1))

    def test_out_of_range_rejected(self):
        for bad in (0, 25, -1, "1", 1.0, True, None):
            with self.assertRaises(ValueError):
                gse_index(bad)

    def test_utc_offset(self):
        self.assertEqual(interval(date(2026, 7, 1), 1)[0].utcoffset(), timedelta(hours=4))

    def test_day_must_be_date(self):
        with self.assertRaises(TypeError):
            interval(datetime(2026, 12, 7), 1)


if __name__ == "__main__":
    unittest.main()
