import gzip
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from src import comparison


def sample(days):
    return pd.DataFrame({
        "date": pd.date_range("2024-01-01", periods=days).repeat(24),
        "hour": np.tile(np.arange(1, 25), days),
        "actual": np.tile([20] + [10] * 23, days),
        "model": np.tile([10, 30] + [10] * 22, days),
    })


class Comparison(unittest.TestCase):
    def test_metrics_and_sorting(self):
        frame = sample(7)
        frame["alpha"] = frame.model
        frame["perfect"] = frame.actual
        board = comparison.leaderboard(frame.sample(frac=1, random_state=2), 7)
        self.assertEqual(list(board.Model), ["perfect", "alpha", "model"])
        self.assertTrue((board.iloc[0, 1:] == 0).all())
        row = board.iloc[2]
        for name, expected in {
            "MAE": 30 / 24, "RMSE": (500 / 24) ** .5, "Bias": 10 / 24,
            "WAPE": 12, "MAPE": 250 / 24, "sMAPE": (200 / 3 + 100) / 24,
            "Peak MAE": 10, "Peak timing MAE (h)": 1,
        }.items():
            self.assertAlmostEqual(row[name], expected, msg=name)

    def test_zero_target_and_peak_ties(self):
        frame = sample(7)
        frame["actual"] = 0
        frame["model"] = np.where(frame.hour.isin([2, 3]), 1, 0)
        row = comparison.leaderboard(frame, 7).iloc[0]
        self.assertTrue(np.isnan(row.WAPE) and np.isnan(row.MAPE))
        self.assertAlmostEqual(row.sMAPE, 400 / 24)
        self.assertEqual(row["Peak timing MAE (h)"], 1)
        self.assertAlmostEqual(row.Bias, 2 / 24)

    def test_one_window_for_all_models(self):
        frame = sample(10)
        frame["other"] = frame.actual.astype(float)
        frame.loc[0, "model"] = 1000  # too old
        frame.loc[8 * 24, "other"] = np.nan
        frame.loc[8 * 24, "model"] = 1000  # excluded for both models
        frame.loc[9 * 24, "other"] = 1000  # partial last day
        frame = frame.iloc[:-1]
        board = comparison.leaderboard(frame, 7)
        self.assertEqual(list(board.MAE), [0, 1.25])
        with self.assertRaises(ValueError):
            comparison.leaderboard(frame, 30)
        with self.assertRaises(ValueError):
            comparison.leaderboard(pd.concat([frame, frame.iloc[:1]]), 7)
        with self.assertRaises(ValueError):
            comparison.leaderboard(frame.assign(hour=0), 7)

    def test_integrity_and_target_alignment(self):
        frame = sample(365)
        archive = frame.iloc[:, :3].copy()
        archive.columns = ["source_date", "source_hour", "source_value"]
        raw = frame.to_csv(index=False).encode()
        with (patch.object(comparison, "FILE") as file,
              patch.object(comparison.public, "approved") as approved,
              patch.object(comparison.published, "archive", return_value=SimpleNamespace(frame=archive))):
            file.read_bytes.return_value = gzip.compress(raw)
            approved.return_value = False
            with self.assertRaises(ValueError):
                comparison.load()
            approved.assert_called_once_with("comparison", comparison.datasource.digest(raw))
            approved.return_value = True
            self.assertTrue(pd.api.types.is_datetime64_any_dtype(comparison.load().date))
            archive.loc[0, "source_value"] += 1
            with self.assertRaises(ValueError):
                comparison.load()

    def test_public_comparison(self):
        df = comparison.load()
        self.assertEqual(len(df), 365 * 24)
        for days in (7, 30, 90, 365):
            result = comparison.leaderboard(df, days)
            self.assertEqual(set(result.Model), set(df.columns[3:]))
            self.assertTrue(result.MAE.is_monotonic_increasing)
            self.assertTrue(np.isfinite(result.iloc[:, 1:].to_numpy()).all())
            expected = (df.weekly_naive - df.actual).abs().tail(days * 24).mean()
            self.assertAlmostEqual(result.set_index("Model").loc["weekly_naive", "MAE"], expected)
