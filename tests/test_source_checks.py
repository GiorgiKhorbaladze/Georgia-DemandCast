"""Max/Min validation and the private manifest, on synthetic files only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import unittest

from src import manifest
from src.ingest import build
from workbooks import data_row, make_workbook


class MaxMin(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "raw/gse").mkdir(parents=True)
        self.target = self.root / "processed/demand.csv"
        self.target.parent.mkdir()
        self.target.write_text("last valid")

    def tearDown(self):
        self.temp.cleanup()

    def assert_rejected(self, column, value, message):
        def edit(sheet, month):
            if month == 6:
                sheet.cell(data_row(6, 15), column).value = value
        make_workbook(self.root / "raw/gse/2023.xlsx", 2023, edit)
        with self.assertRaisesRegex(ValueError, message):
            build(self.root)
        self.assertEqual(self.target.read_text(), "last valid")

    def test_max_mismatch_is_rejected_and_last_good_data_kept(self):
        self.assert_rejected(28, 9999, "Max/Min mismatch: 2023/6/15")

    def test_min_mismatch_is_rejected(self):
        self.assert_rejected(29, 1, "Max/Min mismatch: 2023/6/15")

    def test_missing_max_is_rejected(self):
        self.assert_rejected(28, None, "Max/Min mismatch: 2023/6/15")

    def test_max_min_header_is_required(self):
        def edit(sheet, month):
            if month == 6:
                sheet.cell(2, 28).value = "Peak"
        make_workbook(self.root / "raw/gse/2023.xlsx", 2023, edit)
        with self.assertRaisesRegex(ValueError, "Unexpected hour labels in 2023.xlsx/06"):
            build(self.root)


class Manifest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.raw = Path(self.temp.name) / "raw"
        self.raw.mkdir()
        self.file = Path(self.temp.name) / "manifest/raw_gse_manifest.csv"
        (self.raw / "2021.xlsx").write_bytes(b"a")
        (self.raw / "2022.xlsx").write_bytes(b"b")
        (self.raw / "notes.xlsx").write_bytes(b"ignored")

    def tearDown(self):
        self.temp.cleanup()

    def run_mode(self, mode):
        return manifest.main([mode, "--raw", str(self.raw), "--manifest", str(self.file)])

    def test_default_manifest_is_private_and_ignored(self):
        self.assertEqual(manifest.MANIFEST.relative_to(manifest.ROOT).as_posix(), "data/manifest/raw_gse_manifest.csv")
        ignored = subprocess.run(["git", "check-ignore", "-q", "--no-index", "data/manifest/raw_gse_manifest.csv"],
                                 cwd=manifest.ROOT).returncode
        self.assertEqual(ignored, 0)

    def test_check_without_manifest_fails(self):
        self.assertEqual(self.run_mode("--check"), 2)

    def test_unchanged_files_pass(self):
        self.assertEqual(self.run_mode("--write"), 0)
        self.assertEqual(sorted(manifest.read(self.file)), ["2021.xlsx", "2022.xlsx"])
        self.assertEqual(self.run_mode("--check"), 0)

    def test_revision_missing_and_new_year_are_all_flagged(self):
        self.assertEqual(self.run_mode("--write"), 0)
        (self.raw / "2021.xlsx").write_bytes(b"revised")
        (self.raw / "2022.xlsx").unlink()
        (self.raw / "2026.xlsx").write_bytes(b"new")
        result = manifest.compare(manifest.scan(self.raw), manifest.read(self.file))
        self.assertEqual(result, {"changed": ["2021.xlsx"], "missing": ["2022.xlsx"], "unregistered": ["2026.xlsx"]})
        self.assertEqual(self.run_mode("--check"), 1)


if __name__ == "__main__":
    unittest.main()
