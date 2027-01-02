"""Forecast combinations: out-of-sample by construction, simplex weights valid (synthetic)."""
import unittest

import numpy as np
import pandas as pd

from src.forecast import combine as C


def frame(days=200, seed=0):
    rng = np.random.default_rng(seed)
    n = days * 24
    actual = 1000 + 100 * np.sin(np.arange(n) / 24 * 2 * np.pi) + rng.normal(0, 5, n)
    return pd.DataFrame({"cutoff": np.arange(n) - 10, "target": np.arange(n), "actual": actual,
                         "good": actual + rng.normal(0, 10, n), "biased": actual + 50 + rng.normal(0, 10, n),
                         "noisy": actual + rng.normal(0, 60, n)})


class Combine(unittest.TestCase):
    def test_simplex_weights_nonnegative_sum_to_one(self):
        rng = np.random.default_rng(1)
        x = rng.normal(size=(500, 3))
        w = C.simplex_weights(x, x @ np.array([0.7, 0.3, 0.0]))
        self.assertAlmostEqual(w.sum(), 1.0, places=6)
        self.assertTrue((w >= 0).all())
        np.testing.assert_allclose(w, [0.7, 0.3, 0.0], atol=0.02)

    def test_learns_to_downweight_bad_members_out_of_sample(self):
        r = C.run(frame(), members=("good", "biased", "noisy"))
        m = r["methods"]
        self.assertLess(m["simplex"]["mae"], m["equal"]["mae"])
        self.assertLess(m["stacking"]["mae"], m["equal"]["mae"])
        self.assertGreater(r["weights"][-1]["simplex"]["good"], 0.5)

    def test_weights_never_use_scored_hours(self):
        f = frame()
        base = C.run(f, members=("good", "biased", "noisy"))
        g = f.copy()
        last = g.target >= g.target.max() - 24 * 20 + 1                # poison the last scored month's actuals
        g.loc[last, "actual"] = 1e9
        poisoned = C.run(g, members=("good", "biased", "noisy"))
        self.assertEqual(base["weights"][-1], poisoned["weights"][-1])  # weights for that month unchanged
        self.assertEqual(base["weights"][:-1], poisoned["weights"][:-1])

    def test_first_months_unscored_for_all_methods(self):
        r = C.run(frame(days=70), members=("good", "biased"))
        self.assertLess(r["hours_scored"], 70 * 24)
        self.assertGreater(r["hours_scored"], 0)


class Segmented(unittest.TestCase):
    def test_by_hour_learns_hour_specific_members(self):
        f = frame(days=200)
        night = (f.target % 24) < 12
        f.loc[night, "good"] = f.actual[night] + 80                 # 'good' is bad at night only
        f.loc[night, "noisy"] = f.actual[night] + np.random.default_rng(3).normal(0, 5, night.sum())
        r = C.run(f, members=("good", "noisy"))
        self.assertLess(r["methods"]["by_hour"]["mae"], r["methods"]["simplex"]["mae"])

    def test_by_season_runs_with_dates_and_is_out_of_sample(self):
        import pandas as pd
        f = frame(days=400)
        dates = pd.date_range("2023-01-01", periods=400, freq="D")
        r = C.run(f, members=("good", "biased", "noisy"), dates=dates)
        self.assertIn("by_season", r["methods"])
        g = f.copy()
        last_month_start = (g.target // 24 // 30).max() * 30 * 24     # position-based month of the last scored hours
        g.loc[g.target >= last_month_start, "actual"] = 1e9
        self.assertEqual(C.run(g, members=("good", "biased", "noisy"), dates=dates)["weights"][-1], r["weights"][-1])
