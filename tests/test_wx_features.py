import unittest

import numpy as np
import pandas as pd

from src.forecast import wx_features as wf


def synthetic(days=200, seed=0):
    idx = pd.date_range("2025-01-01", periods=24 * days, freq="h", tz="Asia/Tbilisi")
    rng = np.random.default_rng(seed)
    season = 10 + 12 * np.sin(2 * np.pi * (idx.dayofyear - 110) / 365.25)
    base = season + 4 * np.sin(2 * np.pi * (idx.hour - 9) / 24)
    temps = pd.DataFrame({c: base + off + rng.normal(0, 1, len(idx)) for c, off in
                          zip(wf.CITIES, (0, .5, -1, 2, 1.5))}, index=idx)
    heat = np.clip(16 - temps.tbilisi, 0, None)
    cool = np.clip(temps.tbilisi - 23, 0, None)
    demand = pd.Series(1500 + 40 * heat + 30 * cool + 100 * np.sin(2 * np.pi * idx.hour / 24)
                       - 80 * (idx.dayofweek >= 5) + rng.normal(0, 10, len(idx)), index=idx)
    return demand, temps


class FoldBoundary(unittest.TestCase):
    def test_params_ignore_rows_after_fit_end(self):
        d, t = synthetic()
        end = d.index[24 * 150]
        a = wf.fit_weather_params(d, t, end)
        d2, t2 = d.copy(), t.copy()
        d2[d2.index >= end] = 1e9
        t2[t2.index >= end] = 99.0
        b = wf.fit_weather_params(d2, t2, end)
        self.assertEqual(a, b)
        self.assertEqual(a["fit_end"], end.isoformat())

    def test_weights_valid_and_thresholds_from_grid(self):
        d, t = synthetic()
        p = wf.fit_weather_params(d, t, d.index[24 * 150])
        self.assertAlmostEqual(sum(p["weights"].values()), 1.0)
        self.assertTrue(all(w >= 0 for w in p["weights"].values()))
        self.assertIn(p["heat_base"], wf.HEAT_GRID)
        self.assertIn(p["cool_base"], wf.COOL_GRID)
        self.assertLess(p["heat_base"], p["cool_base"])

    def test_short_history_refused(self):
        d, t = synthetic(days=40)
        with self.assertRaises(ValueError):
            wf.fit_weather_params(d, t, d.index[-1])


class Features(unittest.TestCase):
    def setUp(self):
        self.d, self.t = synthetic(days=120)
        self.p = {"heat_base": 16.0, "cool_base": 23.0, "weights": {c: .2 for c in wf.CITIES}}

    def test_degree_hours(self):
        dh = wf.degree_hours(pd.Series([10.0, 16.0, 20.0, 25.0]), 16, 23)
        self.assertEqual(dh.hdh.tolist(), [6, 0, 0, 0])
        self.assertEqual(dh.cdh.tolist(), [0, 0, 0, 2])

    def test_lags_and_rolling_look_backward_only(self):
        f = wf.demand_features(self.d)
        i = 100
        self.assertEqual(f.lag1.iloc[i], self.d.iloc[i - 1])
        self.assertEqual(f.lag2.iloc[i], self.d.iloc[i - 2])
        self.assertEqual(f.lag24.iloc[i], self.d.iloc[i - 24])
        self.assertAlmostEqual(f.roll6_mean.iloc[i], self.d.iloc[i - 6:i].mean())
        self.assertAlmostEqual(f.roll24_std.iloc[i], self.d.iloc[i - 24:i].std())
        d2 = self.d.copy(); d2.iloc[i:] = 0.0
        self.assertTrue(wf.demand_features(d2).iloc[:i + 1].equals(f.iloc[:i + 1]))

    def test_lags_for_horizon(self):
        self.assertEqual(wf.lags_for_horizon(1), (1, 2, 24))
        self.assertEqual(wf.lags_for_horizon(24), (24,))
        self.assertEqual(wf.lags_for_horizon(31), ())

    def test_temperature_windows_and_change(self):
        f = wf.temperature_features(self.t, self.p)
        tw = self.t.mean(axis=1)
        self.assertAlmostEqual(f.t_mean72h.iloc[200], tw.iloc[129:201].mean())
        self.assertAlmostEqual(f.t_delta24.iloc[200], tw.iloc[200] - tw.iloc[176])
        self.assertTrue(np.isnan(f.t_mean48h.iloc[46]))

    def test_calendar_and_interactions(self):
        cal = wf.calendar_features(self.d.index)
        self.assertEqual(cal.holiday.iloc[0], 1)          # 1 January
        self.assertEqual(cal.season.iloc[0], "winter")
        f = wf.build(self.d, self.t, self.p, "actual_archive")
        self.assertTrue((f.cdh_x_winter[cal.season != "winter"] == 0).all())
        for col in ("t_tbilisi", "t_zugdidi", "hdh", "cdh", "t_mean24h", "lag24", "roll6_std", "hdh_x_hour_sin"):
            self.assertIn(col, f)

    def test_gap_refused(self):
        with self.assertRaises(ValueError):
            wf.demand_features(self.d.drop(self.d.index[10]))


class Provenance(unittest.TestCase):
    def test_actual_weather_cannot_feed_issued_forecast(self):
        d, t = synthetic(days=30)
        p = {"heat_base": 16.0, "cool_base": 23.0, "weights": {c: .2 for c in wf.CITIES}}
        research = wf.build(d, t, p, "actual_archive")
        with self.assertRaises(ValueError):
            wf.require_issued(research)
        self.assertIs(wf.require_issued(wf.build(d, t, p, "issued_vintage")).attrs["weather_source"], "issued_vintage")
        with self.assertRaises(ValueError):
            wf.build(d, t, p, "observed")


if __name__ == "__main__":
    unittest.main()
