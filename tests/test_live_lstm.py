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

    def test_split_is_chronological_with_embargo_and_scaling_is_train_only(self):
        hours = series(self.newest)
        xs, ys, js = ll.samples(hours, self.newest)
        self.assertTrue((np.diff(js) < 0).all())                         # oldest first
        tr, va = ll.split(js)
        self.assertGreaterEqual(js[tr][-1] - js[va][0], ll.LEADS)          # embargo
        sc = ll.scaler(xs[tr])
        self.assertAlmostEqual(sc[0], float(xs[tr][:, :, 0].mean()))
        moved = xs.copy()
        moved[va, :, 0] += 100.0                                           # validation inputs do not move the scaler
        self.assertEqual(ll.scaler(moved[tr]), sc)

    def test_early_stopping_and_fixed_seed(self):
        rng = np.random.default_rng(3)
        x, y = rng.normal(size=(40, 6, 3)), rng.normal(size=(40, ll.LEADS))
        xv, yv = rng.normal(size=(10, 6, 3)), rng.normal(size=(10, ll.LEADS))   # pure noise: stops early
        p1, steps = ll.train(x, y, xv, yv)
        p2, _ = ll.train(x, y, xv, yv)
        self.assertLess(steps, ll.MAX_EPOCHS)
        self.assertTrue(all(np.array_equal(p1[k], p2[k]) for k in p1))

    def test_invalid_outputs_are_missing_not_clipped(self):
        from unittest.mock import patch
        self.assertIsNone(ll.valid([1.0, -1e-9]))
        self.assertIsNone(ll.valid([float("nan")]))
        self.assertEqual(ll.valid([0.0, 3.0]), [0.0, 3.0])
        hours = series(self.newest)
        real = ll.forward
        def broken(p, x):                                   # huge negative r_hat (after unscaling): demand < 0
            out, cache = real(p, x)
            return np.full_like(out, -1e9) if x.shape[0] == 1 else out, cache
        with patch.object(ll, "forward", broken):
            self.assertIsNone(ll.predict_at(hours, self.newest, [self.newest + H]))
        def nan(p, x):
            out, cache = real(p, x)
            return np.full_like(out, np.nan) if x.shape[0] == 1 else out, cache
        with patch.object(ll, "forward", nan):
            self.assertIsNone(ll.predict_at(hours, self.newest, [self.newest + H]))

    def test_missing_rules(self):
        self.assertIsNone(ll.predict_at(series(self.newest, days=10), self.newest, [self.newest + H]))
        self.assertIsNone(ll.predict_at(series(self.newest), self.newest, [self.newest + H * 49]))
        gap = series(self.newest)
        del gap[ll.k(self.newest - H * 3)]
        self.assertIsNone(ll.predict_at(gap, self.newest, [self.newest + H]))


if __name__ == "__main__":
    unittest.main()
