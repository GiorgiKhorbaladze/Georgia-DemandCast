"""Archive-only grids and cadence tests, without external dependencies."""
import datetime as dt
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

from src import issue, pgstore
from src.live import TBILISI


class Issuance(TestCase):
    def setUp(self):
        self.days = pd.date_range(end="2026-12-10", periods=730)
        self.y = 1200.0 + np.tile(np.arange(24), (730, 1)) + np.arange(730)[:, None]
        self.now = dt.datetime(2026, 12, 13, 9, 12, tzinfo=TBILISI)

    def test_day_ahead_window(self):
        for hour in range(24):
            self.assertEqual("day_ahead" in issue.horizons(self.now.replace(hour=hour)), 8 <= hour < 12)

    def test_repeats_last_complete_week(self):
        target = pd.date_range("2026-12-11", periods=35)
        preds = issue.predictions(self.days, self.y, target)
        np.testing.assert_array_equal(preds["weekly_naive"], np.tile(self.y[-7:], (5, 1)))
        expected = np.mean(self.y[-28:].reshape(4, 7, 24), axis=0)
        np.testing.assert_array_equal(preds["four_week_mean"], np.tile(expected, (5, 1)))
        with self.assertRaises(ValueError):
            issue.predictions(self.days, self.y, self.days[-1:])

    def test_monthly_cutoff_and_sums(self):
        _, grid = pgstore.grid("m12", self.now)
        values = np.full_like(self.y, 1000.0)
        values[-10:] = 2000  # December inputs must not leak into a December nowcast.
        result = issue.horizon_values("m12", grid, self.days, values)
        for profile in result.values():
            np.testing.assert_allclose(profile[:3], np.asarray([31, 31, 28])*24000)

    def test_whole_batches_and_retry(self):
        conn = MagicMock()
        found = {}
        def sql(statement, args=None):
            if "clock_timestamp" in statement:
                return MagicMock(fetchone=lambda: (self.now,))
            if args:
                return [(m,) for m in found.get(args[0], [])]
        def write(conn, model, version, h, cut, values, weather):
            self.assertIn("2026-11-30" if h == "m12" else "2026-12-10", version)
            self.assertEqual(weather, "none")
            self.assertEqual(len(values), pgstore.horizon_sizes()[h])
            self.assertEqual(values[0]["timing"], "forecast" if h == "day_ahead" else "nowcast")
            found.setdefault(h, []).append(model)
            return h + model
        conn.execute.side_effect = sql
        with patch.object(issue, "archive", return_value=(self.days, self.y, "a"*64)), \
                patch.object(pgstore, "issue_forecast", side_effect=write):
            self.assertEqual(issue.run(conn)["issued"], 15)
            self.assertEqual(issue.run(conn)["issued"], 0)
            self.now = self.now.replace(day=10)
            with self.assertRaises(ValueError):
                issue.run(conn)
