"""Guard against owner data entering Git, whether ignored or force-added."""
from fnmatch import fnmatch
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = ["data/*", "design/*", "*.xlsx", "*.xlsm", "*.xls", "*.zip", "*.7z", "*.rar",
             "*.parquet", "*.duckdb", "*.csv", ".env", ".env.*", "*secrets.toml",
             "docs/private-audit.csv"]


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


@unittest.skipUnless(git("rev-parse", "--git-dir").returncode == 0, "not a git checkout")
class RepositoryHygiene(unittest.TestCase):
    def test_no_tracked_file_matches_a_private_pattern(self):
        tracked = git("ls-files").stdout.splitlines()
        leaked = [p for p in tracked if any(fnmatch(p, f) or fnmatch(Path(p).name, f) for f in FORBIDDEN)]
        self.assertEqual(leaked, [])

    def test_private_paths_are_ignored(self):
        for path in ["2025.xlsx", "Georgia-DemandCast.zip", "data/raw/gse/2026.xlsx",
                     "data/manifest/raw_gse_manifest.csv", "design/IMG_6081.jpeg",
                     "docs/private-audit.csv", "nested/copy/2024.xlsx", ".env",
                     ".streamlit/secrets.toml"]:
            with self.subTest(path=path):
                self.assertEqual(git("check-ignore", "-q", "--no-index", path).returncode, 0)

    def test_code_and_docs_are_not_ignored(self):
        for path in ["app.py", "src/ingest.py", "tests/test_ingest.py", "docs/Backlog.md",
                     ".github/workflows/ci.yml", ".streamlit/config.toml"]:
            with self.subTest(path=path):
                self.assertEqual(git("check-ignore", "-q", "--no-index", path).returncode, 1)


if __name__ == "__main__":
    unittest.main()
