"""LSTM / GRU challengers: leakage-safe samples and a working fit (synthetic; skipped without torch)."""
import importlib.util
import unittest

import numpy as np

from src.forecast import data as D, tournament as T
from tests.test_forecast import synthetic_frame

HAVE_TORCH = importlib.util.find_spec("torch") is not None


class Samples(unittest.TestCase):
    def test_inputs_end_at_the_cutoff(self):
        from src.forecast import rnn
        s = D.from_frame(synthetic_frame(60))
        c = 30 * 24 + 15
        f = synthetic_frame(60)
        f.loc[f.index[c + 1:], "source_value"] = 1e9                # everything after the cutoff
        poisoned = D.from_frame(f)
        self.assertEqual(poisoned.values[c + 1], 1e9)
        cut, tgt = np.full(24, c), np.arange(31 * 24, 32 * 24)
        a = rnn.LSTM()._samples(s, cut, tgt)
        b = rnn.LSTM()._samples(poisoned, cut, tgt)
        np.testing.assert_array_equal(a[0], b[0])              # inputs identical
        np.testing.assert_array_equal(a[1], b[1])


@unittest.skipUnless(HAVE_TORCH, "torch not installed")
class Fit(unittest.TestCase):
    def test_gru_and_lstm_forecast_day_ahead(self):
        s = D.from_frame(synthetic_frame(400))
        d = s.dates
        cut, tgt = T.plan(s, "day_ahead", str(d[385].date()), str(d[392].date()), latency=1)
        actual = s.values[tgt]
        naive = T.metrics(actual, T.run_model(s, "day_ahead", "weekly_naive", cut, tgt, latency=1))["mae"]
        for name in ("gru", "lstm"):
            fc = T.run_model(s, "day_ahead", name, cut, tgt, latency=1)
            self.assertFalse(np.isnan(fc).any(), name)
            self.assertLess(T.metrics(actual, fc)["mae"], naive * 2, name)


class Inference(unittest.TestCase):
    def test_predict_never_reads_target_values(self):
        import numpy as np
        from src.forecast import data as D, rnn
        from tests.test_forecast import synthetic_frame
        s = D.from_frame(synthetic_frame(30))
        cut = np.array([20 * 24 - 1] * 24)
        tgt = np.arange(20 * 24, 21 * 24)
        m = rnn.LSTM()
        x1, c1, y1, k1, _ = m._samples(s, cut, tgt, labels=False)
        v = s.values.astype(float).copy()
        v[tgt] = np.nan                                                          # future unknown
        s = D.Series(s.dates, v)
        x2, c2, y2, k2, _ = m._samples(s, cut, tgt, labels=False)
        np.testing.assert_array_equal(x1, x2)
        self.assertFalse(y2.any() or k2.any())
