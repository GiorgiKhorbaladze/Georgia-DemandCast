"""Weather integration and temperature sensitivity on synthetic data (no network)."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import pandas as pd

from src.weather import analysis, openmeteo


class FakeOpener:
    def __init__(self, payload):
        self.payload, self.urls = payload, []

    def __call__(self, request, timeout=None):
        self.urls.append(request.full_url)
        body = io.BytesIO(json.dumps(self.payload).encode())
        body.__enter__ = lambda *a: body
        body.__exit__ = lambda *a: False
        return body


class Client(unittest.TestCase):
    def test_previous_runs_request_and_names(self):
        payload = {"hourly": {"time": ["2024-01-01T00:00"], "temperature_2m_previous_day1": [1.5],
                              "relative_humidity_2m_previous_day1": [80]}}
        opener = FakeOpener(payload)
        with TemporaryDirectory() as cache:
            out = openmeteo.fetch("tbilisi", "2024-01-01", "2024-01-01", "previous_runs", cache=cache, opener=opener)
            again = openmeteo.fetch("tbilisi", "2024-01-01", "2024-01-01", "previous_runs", cache=cache, opener=opener)
        self.assertEqual(out, {"time": ["2024-01-01T00:00"], "temperature_2m": [1.5], "relative_humidity_2m": [80]})
        self.assertEqual(again, out)
        self.assertEqual(len(opener.urls), 1)  # second call served from the cache
        self.assertIn("previous-runs-api.open-meteo.com", opener.urls[0])
        self.assertIn("temperature_2m_previous_day1", opener.urls[0])
        self.assertIn("timezone=Asia%2FTbilisi", opener.urls[0])

    def test_api_error_is_raised_not_cached(self):
        with TemporaryDirectory() as cache:
            with self.assertRaises(RuntimeError):
                openmeteo.fetch("batumi", "2024-01-01", "2024-01-01", cache=cache,
                                opener=FakeOpener({"error": True, "reason": "bad"}))
            self.assertEqual(list(Path(cache).rglob("*.json")), [])

    def test_every_region_has_coordinates_inside_georgia(self):
        for key, (en, ka, lat, lon) in openmeteo.REGIONS.items():
            self.assertTrue(41.0 < lat < 43.6 and 40.0 < lon < 46.8, key)


def synthetic(days=1461, heat=25.0, cool=40.0, bh=16.0, bc=21.0, seed=1):
    rng = np.random.default_rng(seed)
    index = pd.date_range("2021-01-01", periods=days, freq="D")
    temp = pd.Series(14 + 12 * np.sin(2 * np.pi * (index.day_of_year - 110) / 365.25) + rng.normal(0, 2, days), index)
    weekday = np.where(index.day_of_week >= 5, -60.0, 0.0)
    demand = 1500 + weekday + heat * (bh - temp).clip(lower=0) + cool * (temp - bc).clip(lower=0) + rng.normal(0, 5, days)
    return pd.Series(demand, index), temp


class Sensitivity(unittest.TestCase):
    def test_degree_days(self):
        dd = analysis.degree_days(pd.Series([10.0, 18.0, 25.0]), 18, 22)
        self.assertEqual(dd.hdd.tolist(), [8.0, 0.0, 0.0])
        self.assertEqual(dd.cdd.tolist(), [0.0, 0.0, 3.0])

    def test_grid_search_recovers_balance_points_and_slopes(self):
        days, temp = synthetic()
        bh, bc, r2, coef = analysis.search(days, temp)
        self.assertAlmostEqual(bh, 16.0, delta=0.5)
        self.assertAlmostEqual(bc, 21.0, delta=0.5)
        self.assertAlmostEqual(coef["hdd"], 25.0, delta=1.0)
        self.assertAlmostEqual(coef["cdd"], 40.0, delta=2.0)
        self.assertGreater(r2, 0.98)

    def test_holdout_uses_only_training_years(self):
        days, temp = synthetic()
        weather = pd.DataFrame({"time": pd.date_range("2021-01-01", periods=len(temp) * 24, freq="h")})
        weather["temperature_2m"] = np.repeat(temp.to_numpy(), 24)
        weather["region"] = "tbilisi"
        result = analysis.evaluate(days, weather, {"tbilisi": 1.0}, [2021, 2022, 2023], 2024)
        self.assertEqual(result["holdout_year"], 2024)
        self.assertLess(result["holdout_mae"], 15)

    def test_nnls_weights_find_the_driving_region(self):
        days, temp = synthetic()
        hours = pd.date_range("2021-01-01", periods=len(temp) * 24, freq="h")
        rng = np.random.default_rng(3)
        rows = [pd.DataFrame({"time": hours, "region": "tbilisi", "temperature_2m": np.repeat(temp.to_numpy(), 24)}),
                pd.DataFrame({"time": hours, "region": "batumi",
                              "temperature_2m": np.repeat(temp.to_numpy(), 24) * 0 + rng.normal(15, 6, len(hours))})]
        weights = analysis.nnls_weights(days, pd.concat(rows), ["tbilisi", "batumi"])
        self.assertGreater(weights["tbilisi"], 0.8)
        self.assertAlmostEqual(sum(weights.values()), 1.0)

    def test_weightings_are_compared_on_the_same_holdout_days(self):
        # QA #11 P3: one weighting has no temperature for part of 2024; its own MAE would be on fewer days
        days, temp = synthetic()
        hours = pd.date_range("2021-01-01", periods=len(temp) * 24, freq="h")
        good = pd.DataFrame({"time": hours, "region": "tbilisi", "temperature_2m": np.repeat(temp.to_numpy(), 24)})
        gappy = good.assign(region="kutaisi").copy()
        gap = (gappy.time >= "2024-01-01") & (gappy.time < "2024-07-01")
        gappy.loc[gap, "temperature_2m"] = np.nan
        weather = pd.concat([good, gappy])
        results, best, summary = analysis.compare_weightings(
            days, weather, {"full": {"tbilisi": 1.0}, "gappy": {"kutaisi": 1.0}}, [2021, 2022, 2023], 2024)
        self.assertLess(results["gappy"]["holdout_days"], results["full"]["holdout_days"])
        self.assertEqual(summary["common_days"], results["gappy"]["holdout_days"])
        self.assertEqual(results["full"]["common_days"], results["gappy"]["common_days"])
        self.assertLess(summary["common_days"], summary["holdout_days_total"])
        self.assertIn("exploratory", summary["selection"])
        self.assertIn(best, ("full", "gappy"))
        self.assertNotIn("_errors", results["full"])


if __name__ == "__main__":
    unittest.main()
