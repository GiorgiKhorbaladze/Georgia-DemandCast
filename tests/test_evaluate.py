"""Segment analysis and ranking on a synthetic common sample."""
import unittest

import numpy as np
import pandas as pd

from src.forecast import evaluate as E


class Evaluate(unittest.TestCase):
    def setUp(self):
        self.dates = pd.date_range("2024-01-01", periods=10, freq="D")
        n = 10 * 24
        actual = 1000 + 100 * np.sin(np.arange(n) / 24 * 2 * np.pi)
        self.f = pd.DataFrame({"cutoff": 0, "target": np.arange(n), "actual": actual,
                               "good": actual + 5, "bad": actual - 50, "gappy": actual})
        self.f.loc[3, "gappy"] = np.nan

    def test_common_sample_segments_and_ranking(self):
        r = E.evaluate(self.f, self.dates, ["good", "bad", "gappy"], holidays=[pd.Timestamp("2024-01-02")])
        self.assertEqual(r["common_hours"], 239)                       # the gappy hour dropped for all
        self.assertEqual(r["ranking"][0]["model"], "gappy")
        self.assertEqual(r["ranking"][-1]["model"], "bad")
        self.assertAlmostEqual(r["overall"]["bad"]["bias"], -50)
        self.assertAlmostEqual(r["overall"]["bad"]["daily_energy_mae"], 1200)   # 24 h x 50 MW
        self.assertEqual(r["overall"]["good"]["days"], 9)                        # day 0 incomplete
        wk = r["segments"]["workday"]["good"]["n"] + r["segments"]["weekend_holiday"]["good"]["n"]
        self.assertEqual(wk, 239)
        self.assertEqual(r["segments"]["peak_hour"]["good"]["n"], 10)
        self.assertEqual(r["segments"]["winter"]["good"]["n"], 239)
        self.assertEqual(r["segments"]["summer"]["good"], {"n": 0})
