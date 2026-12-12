import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src import results, results_bundle


ARCHIVE = "source_date,source_hour,source_value,workbook_sha256\n" + "".join(
    f"2026-01-01,{h},{1000 + h}.5,SYNTHETIC\n" for h in range(1, 25))


class Builder(unittest.TestCase):
    def test_all_periods_horizons_and_split_are_bundled_and_loadable(self):
        with TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "a.csv").write_text(ARCHIVE)
            tour = tmp / "t"
            tour.mkdir()
            for period in results.PERIODS:
                (tour / f"tournament_{period}.json").write_text(json.dumps({"horizons": {}}))
                for h in results.HORIZONS:
                    with gzip.open(tour / f"forecasts_{period}_{h}.csv.gz", "wt") as f:
                        f.write("cutoff,target,actual,ridge\n0,1,1001.5,1000.12345\n")
            (tour / "test2026_split.json").write_text(json.dumps({"day_ahead": {"added_2026-10-22_to_12-10": {
                "pairs": 1, "ridge": {"MAE": 1.4, "RMSE": 1.4, "WAPE_pct": 0.1, "bias": -1.4}}}}))
            bundle = results_bundle.build(tmp / "a.csv", tour, tmp / "out")
            self.assertEqual(len([f for f in bundle["files"] if f.startswith("forecasts_")]), 12)
            loaded, problems = results.load(secrets={}, env={"DEMANDCAST_RESULTS": str(tmp / "out")})
            self.assertEqual(problems, [])
            self.assertTrue(results.has(loaded, "test2026_split"))
            frame = loaded["forecasts_test2026_d30"]
            self.assertEqual(str(frame.actual.iloc[0]), "1001.5")      # actuals unchanged
            self.assertEqual(frame.ridge.iloc[0], 1000.123)             # forecasts rounded to 3 dp


if __name__ == "__main__":
    unittest.main()
