import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import BadZipFile

from src.ingest import build
from workbooks import data_row, make_workbook, set_exact_value


class Workbooks(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "raw/gse").mkdir(parents=True)
        self.target = self.root / "processed/demand.csv"

    def tearDown(self):
        self.temp.cleanup()

    def rows(self):
        with open(self.target, newline="") as handle:
            return list(csv.DictReader(handle))

    def assert_rejected(self, edit, message):
        self.target.parent.mkdir()
        self.target.write_text("last valid")
        make_workbook(self.root / "raw/gse/2025.xlsx", 2025, edit)
        with self.assertRaisesRegex(ValueError, message):
            build(self.root)
        self.assertEqual(self.target.read_text(), "last valid")

    def test_invalid_upload_preserves_last_good_data(self):
        (self.root / "raw/gse/2025.xlsx").write_bytes(b"invalid")
        self.target.parent.mkdir()
        self.target.write_text("last valid")
        with self.assertRaises(BadZipFile):
            build(self.root)
        self.assertEqual(self.target.read_text(), "last valid")

    def test_valid_leap_year_with_trailing_empty_rows_is_accepted(self):
        make_workbook(self.root / "raw/gse/2024.xlsx", 2024)
        build(self.root)
        rows = self.rows()
        self.assertEqual(len(rows), 366 * 24)
        self.assertIn("2024-02-29", {r["source_date"] for r in rows})
        self.assertEqual({r["source_hour"] for r in rows}, {str(h) for h in range(1, 25)})

    def test_fractional_values_are_kept_exactly(self):
        # Full-precision floats as stored in recent owner files, and an integer.
        # The Min column is updated because hour 1 was the day's minimum.
        exact = "1111.1111111111113"

        def edit(sheet, month):
            if month == 6:
                r = data_row(6, 15)
                sheet.cell(r, 4).value = 1111.11111111111
                sheet.cell(r, 3).value = sum(sheet.cell(r, c).value for c in range(4, 28)) / 1000
                sheet.cell(r, 29).value = min(sheet.cell(r, c).value for c in range(4, 28))
        path = make_workbook(self.root / "raw/gse/2025.xlsx", 2025, edit)
        set_exact_value(path, 6, "1111.11111111111", exact)
        build(self.root)
        day = {r["source_hour"]: r["source_value"] for r in self.rows() if r["source_date"] == "2025-06-15"}
        self.assertEqual(day["1"], exact)
        self.assertEqual(float(day["1"]), 1111.1111111111113)
        self.assertEqual(day["2"], "1035")

    def test_boolean_hour_value_is_rejected(self):
        def edit(sheet, month):
            if month == 3:
                sheet.cell(data_row(3, 10), 5).value = True
        self.assert_rejected(edit, "Invalid observation: 2025.xlsx/3/10")

    def test_boolean_day_number_is_rejected(self):
        def edit(sheet, month):
            if month == 1:
                sheet.cell(data_row(1, 1), 2).value = True
        self.assert_rejected(edit, "Invalid observation: 2025.xlsx/1/1")

    def test_text_hour_value_is_rejected(self):
        def edit(sheet, month):
            if month == 3:
                sheet.cell(data_row(3, 10), 5).value = "#N/A"
        self.assert_rejected(edit, "Invalid observation: 2025.xlsx/3/10")

    def test_extra_day_after_calendar_is_rejected(self):
        def edit(sheet, month):
            if month == 4:  # April has 30 days; a 31st data row must not be skipped
                hours = [1500] * 24
                for column, value in enumerate([None, 32, 36.0, *hours, 1500, 1500], 1):
                    sheet.cell(data_row(4, 31), column).value = value
        self.assert_rejected(edit, "Unexpected row after the last day: 2025.xlsx/04")

    def test_stray_cell_after_calendar_is_rejected(self):
        def edit(sheet, month):
            if month == 2:
                sheet.cell(data_row(2, 28) + 3, 10).value = 0
        self.assert_rejected(edit, "Unexpected row after the last day: 2025.xlsx/02")

    def test_missing_day_is_rejected(self):
        def edit(sheet, month):
            if month == 12:
                sheet.delete_rows(data_row(12, 31))
        self.assert_rejected(edit, "Missing day: 2025.xlsx/12/31")

    def test_unexpected_header_is_rejected(self):
        def edit(sheet, month):
            if month == 5:
                sheet.cell(2, 4).value = 0
        self.assert_rejected(edit, "Unexpected hour labels in 2025.xlsx/05")


if __name__ == "__main__":
    unittest.main()
