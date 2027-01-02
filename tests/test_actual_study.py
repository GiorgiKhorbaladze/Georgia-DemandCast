"""Actual-weather association study: design matrix per configuration and lags (synthetic)."""
import unittest

import numpy as np
import pandas as pd

from src.weather import actual_study as A


class Design(unittest.TestCase):
    def test_configs_and_lags(self):
        times = pd.date_range("2022-01-01", periods=24 * 10, freq="h")
        temps = pd.DataFrame({c: np.linspace(0, 30, len(times)) + i for i, c in enumerate(A.CITIES)}, index=times)
        w = np.array([1, 0, 0, 0, 0], float)
        for cfg, n in (("none", 0), ("tbilisi", 3), ("mean5", 3), ("separate5", 15), ("terms5", 3), ("weighted5", 3)):
            x = A.design(times, temps, cfg, (), w)
            self.assertEqual(len([c for c in x.columns if not c.startswith(("hw", "hol", "trend"))]), n, cfg)
        x = A.design(times, temps, "weighted5", (6, 24), w)
        np.testing.assert_allclose(x.w5_t.to_numpy(), temps.tbilisi.to_numpy())          # weight 1 on Tbilisi
        self.assertTrue(np.isnan(x.t_lag24.iloc[:24]).all())                             # no value before the data
        self.assertAlmostEqual(x.t_lag6.iloc[30], temps.tbilisi.iloc[24])
        with self.assertRaises(ValueError):
            A.design(times, temps, "bogus")
