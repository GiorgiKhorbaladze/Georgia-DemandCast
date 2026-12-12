import json
import unittest
from pathlib import Path

import pandas as pd

from src import analytics

ROOT = Path(__file__).resolve().parents[1]


def frame(days):
    rows = [(pd.Timestamp(d), h, v + h, "SYNTHETIC") for d, v in days for h in range(1, 25)]
    return pd.DataFrame(rows, columns=["source_date", "source_hour", "source_value", "workbook_sha256"])


class IdenticalDays(unittest.TestCase):
    def test_finds_exact_copies_only(self):
        f = frame([("2026-10-01", 1000.0), ("2026-10-02", 1000.5), ("2026-11-01", 1000.0)])
        out = analytics.identical_days(f)
        self.assertEqual(out.dates.tolist(), ["2026-10-01, 2026-11-01"])

    def test_incomplete_days_ignored_and_values_untouched(self):
        f = frame([("2026-10-01", 1000.0), ("2026-11-01", 1000.0)])
        f = f.drop(index=30)  # 2026-11-01 now has 23 hours
        before = f.copy()
        self.assertTrue(analytics.identical_days(f).empty)
        pd.testing.assert_frame_equal(f, before)


class NotesFile(unittest.TestCase):
    def test_notes_are_bilingual_and_record_only(self):
        data = json.loads((ROOT / "config/data_quality_notes.json").read_text(encoding="utf-8"))
        dates = {n["date"]: n["type"] for n in data["notes"]}
        self.assertEqual(dates, {"2026-10-01": "identical_profile", "2026-11-01": "identical_profile",
                                 "2026-11-16": "daily_control_mismatch"})
        for n in data["notes"]:
            self.assertTrue(n["ka"] and n["en"])
            self.assertIn("Not changed", n["en"])


if __name__ == "__main__":
    unittest.main()
