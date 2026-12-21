"""Live XGBoost (Issue #34) on synthetic hourly series only."""
import math
import unittest
from datetime import datetime, timedelta

try:
    import xgboost  # noqa: F401
    HAVE_XGB = True
except ImportError:
    HAVE_XGB = False

from src import live_xgb
from src.live_model import key

H = timedelta(hours=1)
T0 = datetime(2026, 11, 1)


def series(days=30, drift=0.0):
    out = {}
    for i in range(days * 24):
        t = T0 + H * i
        v = 1500 + 300 * math.sin(2 * math.pi * (t.hour - 6) / 24) - 120 * (t.weekday() >= 5) + drift * i
        out[key(t)] = round(v, 3)
    return out


@unittest.skipUnless(HAVE_XGB, "xgboost not installed")
class LiveXGBoost(unittest.TestCase):
    def setUp(self):
        self.hours = series(drift=0.2)
        self.newest = T0 + H * (30 * 24 - 1)
        self.targets = [self.newest + H * k for k in range(1, 25)]

    def test_future_hours_never_enter(self):
        """Origin inside the series: changing every hour after it leaves the forecast unchanged."""
        origin = T0 + H * (25 * 24)
        targets = [origin + H * k for k in range(1, 25)]
        first = live_xgb.predict_at(self.hours, origin, targets)
        changed = dict(self.hours)
        for k in range(1, 5 * 24):
            changed[key(origin + H * k)] = 9999.0
        self.assertIsNotNone(first)
        self.assertEqual(first, live_xgb.predict_at(changed, origin, targets))

    def test_training_rows_end_at_origin(self):
        origin = T0 + H * (20 * 24)
        x, _ = live_xgb.training(self.hours, origin)
        # each row's target = origin_row + lead <= origin: newest lag value never after the origin
        x2, _ = live_xgb.training({k: v for k, v in self.hours.items()
                                   if datetime.fromisoformat(k[0]) + H * (k[1] - 1) <= origin}, origin)
        self.assertEqual(x, x2)

    def test_missing_hour_skips(self):
        gap = dict(self.hours)
        del gap[key(self.newest - H * 5)]               # inside lags 1-24 of the origin
        self.assertIsNone(live_xgb.predict_at(gap, self.newest, self.targets))
        gap = dict(self.hours)
        del gap[key(self.targets[3] - live_xgb.WEEK)]    # the target's week-earlier hour
        self.assertIsNone(live_xgb.predict_at(gap, self.newest, self.targets))

    def test_too_little_history_skips(self):
        short = {k: v for k, v in self.hours.items() if datetime.fromisoformat(k[0]) >= T0 + timedelta(days=21)}
        self.assertIsNone(live_xgb.predict_at(short, self.newest, self.targets))

    def test_lead_bounds(self):
        self.assertIsNone(live_xgb.features(self.hours, self.newest, self.newest))
        self.assertIsNone(live_xgb.features(self.hours, self.newest, self.newest + H * (live_xgb.MAX_LEAD + 1)))

    def test_reproducible(self):
        a = live_xgb.predict_at(self.hours, self.newest, self.targets)
        self.assertEqual(a, live_xgb.predict_at(self.hours, self.newest, self.targets))

    def test_learns_a_level_shift_the_ratio_misses(self):
        """Weekly ratio lags a steady drift; the correction should cut the error."""
        origins = [T0 + timedelta(days=24) + H * 6 * k for k in range(8)]
        frame = live_xgb.backtest(self.hours, origins)
        self.assertEqual(frame.origin.nunique(), 8)
        mae = {m: (frame[m] - frame.actual).abs().mean() for m in ("live_xgboost", "live_week_ratio", "weekly_naive")}
        self.assertLess(mae["live_xgboost"], mae["weekly_naive"])
        self.assertLess(mae["live_xgboost"], mae["live_week_ratio"])

    def test_values_hook_uses_the_grid(self):
        from src import pgstore
        from datetime import timezone
        now_local = self.newest + H + timedelta(minutes=10)
        _, grid = pgstore.grid("rolling24", (now_local - timedelta(hours=4)).replace(tzinfo=timezone.utc))
        vals, newest = live_xgb.values(self.hours, grid, now_local)
        self.assertEqual((len(vals), newest), (24, self.newest))


if __name__ == "__main__":
    unittest.main()
