"""Synthetic-workbook tests: no owner data is needed or committed."""
import csv
from calendar import monthrange
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from src import manifest
from src.ingest import build


def make_workbook(path, year, corrupt=None):
    """Write a workbook in the layout of the owner-supplied files."""
    book = Workbook()
    book.remove(book.active)
    for month in range(1, 13):
        sheet = book.create_sheet(f"{month:02}")
        sheet.append([None] * 29)
        sheet.append([None, "პერიოდი", 0, *range(1, 25), "Max", "Min"])
        for day in range(1, monthrange(year, month)[1] + 1):
            hours = [1000 + 10 * h + day for h in range(1, 25)]
            row = [None, day, sum(hours) / 1000, *hours, max(hours), min(hours)]
            if corrupt == "maxmin" and (month, day) == (6, 15):
                row[27] += 1
            if corrupt == "total" and (month, day) == (6, 15):
                row[2] += 0.01
            sheet.append(row)
    book.save(path)


class Ingest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "raw/gse").mkdir(parents=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_valid_workbook_yields_every_hour_including_leap_day(self):
        make_workbook(self.root / "raw/gse/2024.xlsx", 2024)
        build(self.root)
        with open(self.root / "processed/demand.csv", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(len(rows), 366 * 24)
        self.assertIn("2024-02-29", {r["source_date"] for r in rows})
        self.assertEqual({r["source_hour"] for r in rows}, {str(h) for h in range(1, 25)})

    def test_daily_max_min_mismatch_is_rejected_and_last_good_data_kept(self):
        target = self.root / "processed/demand.csv"
        target.parent.mkdir()
        target.write_text("last valid")
        make_workbook(self.root / "raw/gse/2023.xlsx", 2023, corrupt="maxmin")
        with self.assertRaisesRegex(ValueError, "Max/Min mismatch: 2023/6/15"):
            build(self.root)
        self.assertEqual(target.read_text(), "last valid")

    def test_daily_total_mismatch_is_rejected(self):
        make_workbook(self.root / "raw/gse/2023.xlsx", 2023, corrupt="total")
        with self.assertRaisesRegex(ValueError, "Daily total mismatch: 2023/6/15"):
            build(self.root)


class Manifest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.raw = Path(self.temp.name) / "raw"
        self.raw.mkdir()
        self.file = Path(self.temp.name) / "manifest.csv"
        (self.raw / "2021.xlsx").write_bytes(b"a")
        (self.raw / "2022.xlsx").write_bytes(b"b")
        (self.raw / "notes.xlsx").write_bytes(b"ignored")
        self.assertEqual(manifest.main(["--write", "--raw", str(self.raw), "--manifest", str(self.file)]), 0)

    def tearDown(self):
        self.temp.cleanup()

    def check(self):
        return manifest.main(["--check", "--raw", str(self.raw), "--manifest", str(self.file)])

    def test_unchanged_files_pass(self):
        self.assertEqual(sorted(manifest.read(self.file)), ["2021.xlsx", "2022.xlsx"])
        self.assertEqual(self.check(), 0)

    def test_revision_missing_and_new_year_are_all_flagged(self):
        (self.raw / "2021.xlsx").write_bytes(b"revised")
        (self.raw / "2022.xlsx").unlink()
        (self.raw / "2026.xlsx").write_bytes(b"new")
        result = manifest.compare(manifest.scan(self.raw), manifest.read(self.file))
        self.assertEqual(result, {"changed": ["2021.xlsx"], "missing": ["2022.xlsx"], "unregistered": ["2026.xlsx"]})
        self.assertEqual(self.check(), 1)


if __name__ == "__main__":
    unittest.main()
