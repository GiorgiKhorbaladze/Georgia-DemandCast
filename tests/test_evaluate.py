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
        self.assertEqual(r["segments"]["peak_hour"]["good"]["n"], 9)           # full days only
        self.assertEqual(r["common_full_days"], 9)
        self.assertEqual(r["segments"]["winter"]["good"]["n"], 239)
        self.assertEqual(r["segments"]["summer"]["good"], {"n": 0})


class Robustness(unittest.TestCase):
    def setUp(self):
        self.dates = pd.date_range("2024-01-01", periods=3, freq="D")
        n = 72
        a = 1000 + 100 * np.sin(np.arange(n) / 24 * 2 * np.pi) + np.arange(n) % 24
        self.f = pd.DataFrame({"cutoff": 0, "target": np.arange(n), "actual": a, "m": a + 3.0, "k": a - 1.0})

    def test_shuffled_rows_give_identical_results(self):
        a = E.evaluate(self.f, self.dates, ["m", "k"])
        b = E.evaluate(self.f.sample(frac=1, random_state=3), self.dates, ["m", "k"])
        self.assertEqual(a, b)

    def test_duplicates_refused_unless_a_lead_is_chosen(self):
        early = self.f.assign(cutoff=-24, m=self.f.m + 100)
        both = pd.concat([early, self.f])
        with self.assertRaises(ValueError):
            E.evaluate(both, self.dates, ["m", "k"])
        r = E.evaluate(both, self.dates, ["m", "k"], dedupe="last_cutoff")
        self.assertEqual((r["forecast_rows"], r["common_hours"]), (72, 72))
        self.assertAlmostEqual(r["overall"]["m"]["mae"], 3.0)                     # the latest origin

    def test_partial_day_has_no_peak_or_daily_metrics(self):
        part = self.f[self.f.target < 30]                                         # day 0 full, day 1 partial
        r = E.evaluate(part, self.dates, ["m", "k"])
        self.assertEqual(r["overall"]["m"]["days"], 1)
        self.assertEqual(r["segments"]["peak_hour"]["m"]["n"], 1)

    def test_empty_and_no_full_day_are_json_safe(self):
        import json
        for frame in (self.f.assign(m=np.nan), self.f[self.f.target < 10]):
            r = E.evaluate(frame, self.dates, ["m", "k"])
            json.dumps(r, allow_nan=False)
            self.assertEqual(r["ranking"], [])
