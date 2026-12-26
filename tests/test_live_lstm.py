"""NumPy LSTM on synthetic hours: exact gradients, no look-ahead, missing-data rules."""
import math
import unittest
from datetime import datetime, timedelta

import numpy as np

from src import live_lstm as ll

H = timedelta(hours=1)


def series(end, days=30):
    t, out = end - H * (days * 24 - 1), {}
    while t <= end:
        out[ll.k(t)] = 1500 + 300 * math.sin(2 * math.pi * t.hour / 24) + 0.5 * (t - end) / H
        t += H
    return out


class Lstm(unittest.TestCase):
    newest = datetime(2026, 12, 19, 9)

    def test_gradient_matches_finite_differences(self):
        rng = np.random.default_rng(1)
        p = ll.init(rng)
        x, y = rng.normal(size=(3, 5, 3)), rng.normal(size=(3, ll.LEADS))
        _, g = ll.loss_grad(p, x, y)
        for key in ("W", "b", "V", "c"):
            idx = tuple(rng.integers(0, s) for s in p[key].shape)
            old = p[key][idx]
            p[key][idx] = old + 1e-6
            up = ll.loss_grad(p, x, y)[0]
            p[key][idx] = old - 1e-6
            down = ll.loss_grad(p, x, y)[0]
            p[key][idx] = old
            self.assertAlmostEqual(g[key][idx], (up - down) / 2e-6, delta=1e-5 + 1e-3 * abs(g[key][idx]), msg=key)

    def test_forecast_and_no_look_ahead(self):
        hours = series(self.newest + H * 48)
        cut = {key: v for key, v in hours.items() if datetime.fromisoformat(key[0]) + H * (key[1] - 1) <= self.newest}
        later = {**cut, **{key: v + 900 for key, v in hours.items() if key not in cut}}
        targets = [datetime(2026, 12, 20) + H * h for h in range(24)]
        a, b = ll.predict_at(cut, self.newest, targets), ll.predict_at(later, self.newest, targets)
        self.assertEqual(a, b)
        truth = [hours[ll.k(t)] for t in targets]
        self.assertLess(max(abs(u - v) for u, v in zip(a, truth)), 100)

    def test_missing_rules(self):
        self.assertIsNone(ll.predict_at(series(self.newest, days=10), self.newest, [self.newest + H]))
        self.assertIsNone(ll.predict_at(series(self.newest), self.newest, [self.newest + H * 49]))
        gap = series(self.newest)
        del gap[ll.k(self.newest - H * 3)]
        self.assertIsNone(ll.predict_at(gap, self.newest, [self.newest + H]))


if __name__ == "__main__":
    unittest.main()
