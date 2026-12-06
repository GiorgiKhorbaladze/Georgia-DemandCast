import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from src.ingest import build

class AtomicImport(unittest.TestCase):
    def test_invalid_upload_preserves_last_good_data(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "raw/gse").mkdir(parents=True)
            (root / "raw/gse/2025.xlsx").write_bytes(b"invalid")
            (root / "processed").mkdir()
            target = root / "processed/demand.csv"
            target.write_text("last valid")
            from zipfile import BadZipFile
            with self.assertRaises(BadZipFile):
                build(root)
            self.assertEqual(target.read_text(), "last valid")
