"""SARIMAX challenger on synthetic hours: shape, missing-data rules, no look-ahead."""
import math
import unittest
from datetime import datetime, timedelta

from src import live_sarimax as ls

H = timedelta(hours=1)


def series(end, days=28, noise=0.0):
    t, out = end - H * (days * 24 - 1), {}
    i = 0
    while t <= end:
        out[ls.k(t)] = 1500 + 300 * math.sin(2 * math.pi * t.hour / 24) + 40 * (t.weekday() >= 5) + noise * math.sin(i * 1.7)
        t += H
        i += 1
    return out


class Sarimax(unittest.TestCase):
    newest = datetime(2026, 12, 19, 9)

    def test_day_ahead_forecast_is_close_on_a_periodic_series(self):
        hours = series(self.newest, noise=5.0)
        targets = [datetime(2026, 12, 20) + H * h for h in range(24)]
        out = ls.predict_at(hours, self.newest, targets)
        self.assertEqual(len(out), 24)
        truth = [1500 + 300 * math.sin(2 * math.pi * t.hour / 24) + 40 * (t.weekday() >= 5) for t in targets]
        self.assertLess(max(abs(a - b) for a, b in zip(out, truth)), 60)

    def test_future_values_are_not_used(self):
        hours = series(self.newest + H * 48)
        cut = {key: v for key, v in hours.items() if datetime.fromisoformat(key[0]) + H * (key[1] - 1) <= self.newest}
        later = {**cut, **{key: v + 900 for key, v in hours.items() if key not in cut}}
        targets = [self.newest + H * s for s in (1, 6, 24)]
        self.assertEqual(ls.predict_at(cut, self.newest, targets), ls.predict_at(later, self.newest, targets))

    def test_non_converged_fit_is_missing(self):
        from unittest.mock import patch
        hours = series(self.newest, noise=5.0)
        with patch.object(ls, "converged", return_value=False):
            self.assertIsNone(ls.predict_at(hours, self.newest, [self.newest + H]))
        class R:
            mle_retvals = {"converged": False}
        self.assertFalse(ls.converged(R()))
        R.mle_retvals = {"converged": True}
        self.assertTrue(ls.converged(R()))
        R.mle_retvals = None
        self.assertFalse(ls.converged(R()))

    def test_invalid_outputs_are_missing(self):
        self.assertIsNone(ls.valid([1.0, -0.5]))
        self.assertIsNone(ls.valid([1.0, float("nan")]))
        self.assertIsNone(ls.valid([float("inf")]))
        self.assertEqual(ls.valid([0.0, 2.0]), [0.0, 2.0])
        hours = {key: v - 1700 for key, v in series(self.newest).items()}   # series dips below zero
        out = ls.predict_at(hours, self.newest, [self.newest + H * s for s in range(1, 25)])
        self.assertIsNone(out)

    def test_missing_rules(self):
        hours = series(self.newest, days=10)
        self.assertIsNone(ls.predict_at(hours, self.newest, [self.newest + H]))           # < MIN_OBS
        self.assertIsNone(ls.predict_at(series(self.newest), self.newest, [self.newest + H * 200]))  # lead > 168
        gap = series(self.newest)
        del gap[ls.k(self.newest + H - timedelta(hours=168))]                              # exog of the target
        self.assertIsNone(ls.predict_at(gap, self.newest, [self.newest + H]))


if __name__ == "__main__":
    unittest.main()
