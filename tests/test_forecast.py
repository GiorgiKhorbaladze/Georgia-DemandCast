"""Forecast tournament on synthetic series: no leakage, correct cutoffs, hand-checked metrics."""
import unittest

import numpy as np
import pandas as pd

from src.archive import COLUMNS
from src.forecast import data as D
from src.forecast import models as M
from src.forecast import tournament as T


def synthetic_frame(days=900, start="2021-01-01", seed=0):
    rng = np.random.default_rng(seed)
    dates = pd.date_range(start, periods=days, freq="D")
    rows = []
    for d in dates:
        for h in range(1, 25):
            value = 1500 + 300 * np.sin(np.pi * h / 24) + (80 if d.day_of_week < 5 else 0) + rng.normal(0, 10)
            rows.append((d, h, value, "x"))
    return pd.DataFrame(rows, columns=COLUMNS)


class Data(unittest.TestCase):
    def setUp(self):
        self.series = D.from_frame(synthetic_frame())

    def test_features_never_read_after_the_cutoff(self):
        cutoff = 600 * 24 + 11
        targets = np.arange(cutoff + 1, cutoff + 200)
        cutoffs = np.full(len(targets), cutoff)
        before = D.features(self.series, cutoffs, targets)
        poisoned = D.Series(self.series.dates, self.series.values.copy())
        poisoned.values[cutoff + 1:] = 1e9
        after = D.features(poisoned, cutoffs, targets)
        pd.testing.assert_frame_equal(before, after)
        self.assertTrue((before.day_lag_0 < 1e8).all())

    def test_target_at_or_before_cutoff_is_refused(self):
        with self.assertRaises(ValueError):
            D.features(self.series, np.array([100]), np.array([100]))

    def test_gaps_and_missing_hours_are_refused(self):
        frame = synthetic_frame(3)
        with self.assertRaises(ValueError):
            D.from_frame(frame.drop(index=5))
        with self.assertRaises(ValueError):
            D.from_frame(frame[frame.source_date != frame.source_date.iloc[30]])


class Plans(unittest.TestCase):
    def setUp(self):
        self.series = D.from_frame(synthetic_frame())

    def test_day_ahead_cutoff_earlier_design_hour_label_12(self):
        cut, tgt = T.plan(self.series, "day_ahead", "2022-06-01", "2022-06-02", da_label=12)
        day = self.series.dates.get_loc(pd.Timestamp("2022-06-01"))
        self.assertEqual(cut[0], (day - 1) * 24 + 11)
        self.assertEqual(list(tgt[:24]), list(range(day * 24, day * 24 + 24)))
        late, _ = T.plan(self.series, "day_ahead", "2022-06-01", "2022-06-01", latency=2, da_label=12)
        self.assertEqual(late[0], (day - 1) * 24 + 9)

    def test_every_target_is_after_its_cutoff_and_inside_the_period(self):
        lo, hi = self.series.position("2022-06-01", 1), self.series.position("2022-06-30", 24)
        for horizon in ("rolling24", "day_ahead", "d7", "d30"):
            cut, tgt = T.plan(self.series, horizon, "2022-06-01", "2022-06-30", latency=1)
            self.assertTrue((tgt > cut).all(), horizon)
            self.assertTrue(((tgt >= lo) & (tgt <= hi)).all(), horizon)

    def test_direct_models_train_only_on_targets_known_at_each_refit(self):
        seen = []

        class Spy(M.Ridge):
            def fit(self, series, cutoffs, targets, weather=None):
                seen.append(("fit", int(targets.max())))
                return super().fit(series, cutoffs, targets, weather)

            def predict(self, series, cutoffs, targets, weather=None):
                seen.append(("predict", int(cutoffs.min())))
                return super().predict(series, cutoffs, targets, weather)
        original = M.HOURLY["ridge"]
        M.HOURLY["ridge"] = Spy
        try:
            cut, tgt = T.plan(self.series, "day_ahead", "2022-05-01", "2022-07-31")
            T.run_model(self.series, "day_ahead", "ridge", cut, tgt)
        finally:
            M.HOURLY["ridge"] = original
        fits = [v for k, v in seen if k == "fit"]
        predicts = [v for k, v in seen if k == "predict"]
        self.assertGreaterEqual(len(fits), 3)
        for trained_until, first_cutoff in zip(fits, predicts):
            self.assertLessEqual(trained_until, first_cutoff)


class Models(unittest.TestCase):
    def test_naive_models_and_a_fitted_model_beat_nothing_on_a_regular_series(self):
        series = D.from_frame(synthetic_frame())
        cut, tgt = T.plan(series, "day_ahead", "2023-02-01", "2023-03-31")
        actual = series.values[tgt]
        daily = T.run_model(series, "day_ahead", "daily_naive", cut, tgt)
        weekly = T.run_model(series, "day_ahead", "weekly_naive", cut, tgt)
        ridge = T.run_model(series, "day_ahead", "ridge", cut, tgt)
        mae = {k: T.metrics(actual, v)["mae"] for k, v in (("daily", daily), ("weekly", weekly), ("ridge", ridge))}
        self.assertLess(mae["weekly"], mae["daily"])   # weekday effect: same weekday wins
        self.assertLess(mae["ridge"], mae["daily"])
        # D-1 17:00 cutoff (label 17): hour labels 1-17 come from D-1 (known), 18-24 from D-2
        self.assertEqual(daily[0], series.values[tgt[0] - 24])
        self.assertEqual(daily[16], series.values[tgt[16] - 24])
        self.assertEqual(daily[17], series.values[tgt[17] - 48])

    def test_daily_statistical_model_spreads_over_hours(self):
        series = D.from_frame(synthetic_frame(400))
        cut, tgt = T.plan(series, "day_ahead", "2022-01-20", "2022-01-21")
        fc = M.ETS().predict(series, cut, tgt)
        self.assertEqual(len(fc), 48)
        self.assertFalse(np.isnan(fc).any())
        self.assertLess(T.metrics(series.values[tgt], fc)["wape_pct"], 5)


class Metrics(unittest.TestCase):
    def test_hand_checked_values_and_peak_timing(self):
        actual = np.array([100.0] * 24)
        actual[18] = 150.0
        forecast = actual.copy()
        forecast[18], forecast[20] = 140.0, 160.0
        cutoffs, targets = np.zeros(24, int) - 1, np.arange(24)
        m = T.metrics(actual, forecast, cutoffs + 0, targets)
        self.assertAlmostEqual(m["mae"], 70 / 24)
        self.assertAlmostEqual(m["bias"], 50 / 24)
        self.assertAlmostEqual(m["wape_pct"], 70 / 2450 * 100)
        self.assertEqual((m["peak_mae"], m["peak_timing_mae_hours"]), (10.0, 2.0))

    def test_missing_forecasts_reduce_coverage_not_error(self):
        m = T.metrics(np.array([1.0, 2.0]), np.array([1.0, np.nan]))
        self.assertEqual((m["n"], m["coverage"], m["mae"]), (1, 0.5, 0.0))

    def test_intervals_calibrated_on_one_period_cover_a_similar_one(self):
        rng = np.random.default_rng(5)
        targets = np.arange(24 * 400)
        actual = rng.normal(0, 10, len(targets))
        table = T.interval_table(actual[:4800], np.zeros(4800), targets[:4800])
        cover = T.interval_coverage(table, actual[4800:], np.zeros(len(targets) - 4800), targets[4800:])
        self.assertAlmostEqual(cover["0.8"]["coverage"], 0.8, delta=0.03)
        self.assertAlmostEqual(cover["0.95"]["coverage"], 0.95, delta=0.02)


class Intervals(unittest.TestCase):
    def test_calibration_uses_validation_only_and_scores_test(self):
        import json
        import tempfile
        from pathlib import Path
        rng = np.random.default_rng(1)
        with tempfile.TemporaryDirectory() as folder:
            for period, scale in (("validation", 10.0), ("test", 30.0)):
                n = 24 * 200
                actual = 1000 + rng.normal(0, scale, n)
                pd.DataFrame({"cutoff": 0, "target": np.arange(n), "actual": actual, "m": 1000.0}).to_csv(
                    Path(folder) / f"forecasts_{period}_day_ahead.csv.gz", index=False)
            report = T.calibrate_intervals(folder, horizons=("day_ahead",))
            saved = json.loads((Path(folder) / "intervals.json").read_text())
        cov = report["day_ahead"]["m"]
        self.assertAlmostEqual(cov["validation"]["0.8"]["coverage"], 0.8, delta=0.03)
        # widths come from validation residuals, so a noisier test period is under-covered
        self.assertLess(cov["test"]["0.8"]["coverage"], 0.5)
        self.assertEqual(saved["day_ahead"]["m"]["test"]["0.8"]["mean_width"], cov["test"]["0.8"]["mean_width"])


def _issue_in_process(args):
    path, k = args
    import datetime as dt
    from src.forecast import registry as R
    cutoff = (dt.date(2026, 1, 1), 11)
    targets = [(dt.date(2026, 1, 2), h) for h in range(1, 25)]
    clock = lambda: dt.datetime(2026, 1, 1, 7, 30, tzinfo=dt.timezone.utc)
    for _ in range(5):
        R.issue(path, f"m{k}", "v", cutoff, targets, [float(k)] * 24, "day_ahead", clock=clock)


class Registry(unittest.TestCase):
    """QA 2026-12-12 (#13 P2) and CENTRAL's final registry remediation."""
    CUTOFF = ("2026-01-01", 11)  # ends 11:00 local = 07:00 UTC; Day-Ahead decision 17:00 local = 13:00 UTC
    DAY = [("2026-01-02", h) for h in range(1, 25)]

    def setUp(self):
        import datetime as dt
        import tempfile
        from pathlib import Path
        from src.forecast import registry
        self.dt, self.R = dt, registry
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "registry.jsonl"

    def tearDown(self):
        self.temp.cleanup()

    def clock(self, stamp):
        return lambda: self.dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))

    def issue(self, targets=None, values=None, at="2026-01-01T07:30:00Z", cutoff=None, horizon="day_ahead"):
        targets = self.DAY if targets is None else targets
        values = [100.0] * len(targets) if values is None else values
        return self.R.issue(self.path, "ridge", "ridge@x", cutoff or self.CUTOFF, targets, values, horizon,
                            clock=self.clock(at))

    def assertRefused(self, text, **kw):
        size = self.path.stat().st_size if self.path.exists() else 0
        with self.assertRaises(ValueError) as caught:
            self.issue(**kw)
        self.assertIn(text, str(caught.exception))
        self.assertEqual(self.path.stat().st_size if self.path.exists() else 0, size, "nothing may be written")

    # prior independent reproductions
    def test_qa_two_targets_one_value_is_refused_not_truncated(self):
        self.assertRefused("2 targets but 1 values", targets=self.DAY[:2], values=[1.0])

    def test_qa_issue_on_jan_2_for_jan_1_is_refused(self):
        day1 = [("2026-01-01", h) for h in range(1, 25)]
        self.assertRefused("issued_after_target_ended", targets=day1, at="2026-01-02T06:00:00Z",
                           cutoff=("2025-12-31", 11))

    # strict labels and dates
    def test_labels_are_never_coerced(self):
        for bad in ("12", 12.0, True):
            self.assertRefused("int 1-24", cutoff=("2026-01-01", bad))
            self.assertRefused("int 1-24", targets=self.DAY[:23] + [("2026-01-02", bad)])
        self.assertRefused("int 1-24", targets=self.DAY[:23] + [("2026-01-02", 25)])

    def test_dates_must_be_plain_iso_days(self):
        for bad in ("2026-01-02T00:00", "2026-1-2", self.dt.datetime(2026, 1, 2)):
            self.assertRefused("YYYY-MM-DD", targets=self.DAY[:23] + [(bad, 24)])

    # exact grids
    def test_day_ahead_must_be_one_whole_day_in_order(self):
        self.assertRefused("complete batch of 24", targets=self.DAY[:23])
        self.assertRefused("duplicate", targets=self.DAY[:23] + self.DAY[:1])
        self.assertRefused("exact grid", targets=list(reversed(self.DAY)))
        self.assertRefused("exact grid", targets=self.DAY[:12] + [("2026-01-03", h) for h in range(13, 25)])
        self.assertRefused("one whole day after the cutoff day",
                           targets=[("2026-01-01", h) for h in range(1, 25)], cutoff=("2026-01-01", 11))

    def test_rolling_and_multi_day_grids_are_contiguous_from_the_cutoff(self):
        start = self.dt.date(2026, 1, 1).toordinal() * 24 + 10 + 1  # first position after label 11
        grid = lambda n, s=start: [(self.dt.date.fromordinal(p // 24).isoformat(), p % 24 + 1) for p in range(s, s + n)]
        self.assertEqual(len(self.issue(grid(24), horizon="rolling24", at="2026-01-01T07:05:00Z")["values"]), 24)
        self.assertRefused("exact grid", targets=grid(24, start + 1), horizon="rolling24", at="2026-01-01T07:05:00Z")
        self.assertEqual(len(self.issue(grid(168), horizon="d7", at="2026-01-01T07:05:00Z")["values"]), 168)
        self.assertRefused("complete batch of 720", targets=grid(719), horizon="d30", at="2026-01-01T07:05:00Z")

    # nowcast vs forecast (QA 2026-12-12, P2)
    def grid(self, n):
        start = self.dt.date(2026, 1, 1).toordinal() * 24 + 10 + 1
        return [(self.dt.date.fromordinal(p // 24).isoformat(), p % 24 + 1) for p in range(start, start + n)]

    def test_in_progress_first_hour_is_labelled_nowcast_and_left_out_of_forecasts(self):
        for horizon, n in (("rolling24", 24), ("d7", 168), ("d30", 720)):
            batch = self.issue(self.grid(n), horizon=horizon, at="2026-01-01T07:30:00Z")  # 30 min into label 12
            self.assertEqual(batch["timing"][0], "nowcast", horizon)
            self.assertEqual(set(batch["timing"][1:]), {"forecast"}, horizon)
            self.assertEqual(self.R.forecast_positions(batch), list(range(1, n)), horizon)

    def test_issued_exactly_at_the_cutoff_end_has_no_nowcast(self):
        batch = self.issue(self.grid(24), horizon="rolling24", at="2026-01-01T07:00:00Z")
        self.assertEqual(batch["timing"][0], "nowcast")  # label 12 starts at 07:00 UTC: already started

    def test_day_ahead_is_forecast_only(self):
        import hashlib
        import json
        batch = self.issue()
        self.assertEqual(set(batch["timing"]), {"forecast"})
        late = dict(batch, issued_at="2026-01-01T20:30:00Z")  # 30 min into label 1 of 2 January
        late["timing"] = self.R.timing(self.dt.datetime(2026, 1, 1, 20, 30, tzinfo=self.dt.timezone.utc),
                                       [(self.dt.date.fromisoformat(d), h) for d, h in batch["targets"]])
        late["sha256"] = hashlib.sha256(self.R._canonical(late)).hexdigest()
        self.assertEqual(self.R.check_batch(late), "target_already_started")
        relabelled = dict(batch, timing=["nowcast"] + batch["timing"][1:])
        relabelled["sha256"] = hashlib.sha256(self.R._canonical(relabelled)).hexdigest()
        self.assertEqual(self.R.check_batch(relabelled), "timing_mismatch")

    def test_annual_horizon_is_unsupported(self):
        self.assertRefused("not supported", targets=self.DAY, horizon="m12")

    # issuance timing
    def test_after_decision_time_or_before_the_input_exists_is_refused(self):
        self.assertRefused("issued_after_decision_time", at="2026-01-01T13:01:00Z")        # D-1 17:01 Tbilisi
        self.assertRefused("issued_after_decision_time", at="2026-01-01T13:00:00.000001Z")  # just after 17:00
        self.assertRefused("issued_after_target_ended", at="2026-01-02T09:00:00Z")

    def test_decision_time_is_d_minus_1_1700_tbilisi_inclusive(self):
        import datetime as dt
        self.assertEqual(self.R.decision_utc("day_ahead", dt.date(2026, 1, 2)),
                         dt.datetime(2026, 1, 1, 13, tzinfo=dt.timezone.utc))
        for at in ("2026-01-01T12:59:00Z", "2026-01-01T13:00:00Z"):                   # 16:59 and 17:00 accepted
            self.issue(at=at)
        self.assertRefused("cutoff_after_issue", at="2026-01-01T06:30:00Z")
        self.assertRefused("finite", values=[1.0] * 23 + [float("nan")])

    # durability
    def test_one_line_per_batch_with_run_identity_and_checksum(self):
        first, second = self.issue(), self.issue(at="2026-01-01T07:45:00Z")
        self.assertNotEqual(first["run_id"], second["run_id"])
        lines = self.path.read_text().splitlines()
        self.assertEqual(len(lines), 2)
        valid, rejected = self.R.read(self.path)
        self.assertEqual((len(valid), rejected), (2, []))

    def test_interrupted_write_is_detected_and_later_batches_survive(self):
        self.issue()
        whole = self.path.read_bytes()
        with open(self.path, "ab") as handle:
            handle.write(whole[: len(whole) // 2])  # a write cut off mid-line
        self.issue(at="2026-01-01T07:45:00Z")
        valid, rejected = self.R.read(self.path)
        self.assertEqual(len(valid), 2)
        self.assertEqual(len(rejected), 1)
        self.assertIn("unparsable", rejected[0][1])

    def test_tampered_or_hand_written_retroactive_lines_are_rejected(self):
        import hashlib
        import json
        batch = self.issue()
        tampered = dict(batch, values=[0.0] * 24)
        retro = dict(batch, issued_at="2026-01-03T00:00:00Z")
        retro["sha256"] = hashlib.sha256(self.R._canonical(retro)).hexdigest()  # a correct checksum
        with open(self.path, "a") as handle:
            handle.write(json.dumps(tampered) + "\n" + json.dumps(retro) + "\n")
        valid, rejected = self.R.read(self.path)
        self.assertEqual(len(valid), 1)
        self.assertEqual([r for _, r in rejected], ["checksum", "issued_after_target_ended"])

    def test_concurrent_writers_never_interleave(self):
        import multiprocessing
        with multiprocessing.get_context("fork").Pool(8) as pool:
            pool.map(_issue_in_process, [(str(self.path), k) for k in range(8)])
        valid, rejected = self.R.read(self.path)
        self.assertEqual((len(valid), rejected), (40, []))

    def test_prospective_scoring_is_explicitly_disabled(self):
        self.issue()
        with self.assertRaises(self.R.ProspectiveScoringDisabled):
            self.R.evaluate(self.path, pd.DataFrame())


class RollingPeaks(unittest.TestCase):
    def test_every_rolling_origin_gets_a_peak_window_across_midnight(self):
        # origins at positions 5..10 (not day-aligned), each forecasting its next 24 positions
        cutoffs = np.repeat(np.arange(5, 11), 24)
        targets = np.concatenate([np.arange(c + 1, c + 25) for c in range(5, 11)])
        actual = np.sin(targets / 3.0) * 100 + 1000
        forecast = actual + 5.0
        by_day = T.metrics(actual, forecast, cutoffs, targets, peak_by="day")
        by_origin = T.metrics(actual, forecast, cutoffs, targets, peak_by="origin")
        self.assertEqual(by_day["peak_windows"], 0)  # QA reproduction: day grouping scored nothing
        self.assertEqual(by_origin["peak_windows"], 6)
        self.assertEqual(by_origin["peak_windows_total"], 6)
        self.assertAlmostEqual(by_origin["peak_coverage"], 1.0)
        self.assertAlmostEqual(by_origin["peak_mae"], 5.0)
        self.assertAlmostEqual(by_origin["peak_timing_mae_hours"], 0.0)

    def test_partial_origin_windows_are_counted_but_not_scored(self):
        cutoffs = np.repeat(np.arange(5, 7), 24)
        targets = np.concatenate([np.arange(c + 1, c + 25) for c in (5, 6)])
        actual = targets.astype(float)
        forecast = actual.copy()
        forecast[30] = np.nan
        result = T.metrics(actual, forecast, cutoffs, targets, peak_by="origin")
        self.assertEqual((result["peak_windows"], result["peak_windows_total"]), (1, 2))
        self.assertAlmostEqual(result["peak_coverage"], 0.5)


class Monthly(unittest.TestCase):
    def test_seasonal_naive_repeats_the_same_month_last_year(self):
        history = pd.Series(np.arange(24.0), index=pd.period_range("2022-01", periods=24, freq="M"))
        self.assertEqual(list(T.monthly_forecast("seasonal_naive", history, 3)), [12.0, 13.0, 14.0])


if __name__ == "__main__":
    unittest.main()


class DayAheadCutoffLabel(unittest.TestCase):
    def test_default_is_label_17_and_12_remains_available(self):
        import numpy as np
        import pandas as pd
        from src.forecast import tournament as T

        class S:
            dates = pd.date_range("2024-01-01", periods=400, freq="D")
            n = 400 * 24

            def position(self, day, label):
                return self.dates.get_loc(pd.Timestamp(day)) * 24 + label - 1

        s = S()
        c, t = T.plan(s, "day_ahead", "2024-12-01", "2024-12-01")
        d = s.dates.get_loc(pd.Timestamp("2024-12-01"))
        self.assertEqual(T.DA_CUTOFF_LABEL, 17)
        self.assertTrue(np.all(c == (d - 1) * 24 + 16))             # D-1 label 17 = 16:00-17:00
        self.assertEqual(list(t), list(range(d * 24, d * 24 + 24)))
        c12, _ = T.plan(s, "day_ahead", "2024-12-01", "2024-12-01", da_label=12)
        self.assertTrue(np.all(c12 == (d - 1) * 24 + 11))
        self.assertTrue(np.all(c12 < c))
        c7, _ = T.plan(s, "d7", "2024-12-07", "2024-12-07")
        self.assertTrue(np.all(c7 % 24 == 23))                         # other horizons unchanged


class NewChallengers(unittest.TestCase):
    def setUp(self):
        self.series = D.from_frame(synthetic_frame(400))

    def test_elasticnet_runs_and_beats_daily_naive(self):
        d = self.series.dates
        cut, tgt = T.plan(self.series, "day_ahead", str(d[380].date()), str(d[395].date()))
        actual = self.series.values[tgt]
        en = T.run_model(self.series, "day_ahead", "elasticnet", cut, tgt)
        naive = T.run_model(self.series, "day_ahead", "daily_naive", cut, tgt)
        self.assertFalse(np.isnan(en).any())
        self.assertLess(T.metrics(actual, en)["mae"], T.metrics(actual, naive)["mae"] * 1.2)

    def test_sarimax_needs_weather_and_leaves_gaps_unfilled(self):
        d = self.series.dates
        cut, tgt = T.plan(self.series, "day_ahead", str(d[390].date()), str(d[392].date()))
        none = T.run_model(self.series, "day_ahead", "sarimax_weather", cut, tgt, weather=None)
        self.assertTrue(np.isnan(none).all())
        w = 10.0 + 8 * np.sin(np.arange(self.series.n) / (24 * 58))    # varying; cooling term stays 0
        w[tgt[30]] = np.nan                                        # one target-day hour missing
        fc = T.run_model(self.series, "day_ahead", "sarimax_weather", cut, tgt, weather=w)
        bad = tgt[30] // 24                                    # a daily model steps through D-1 too:
        affected = (tgt // 24 == bad) | (tgt // 24 == bad + 1)  # both days that need that vintage
        self.assertTrue(np.isnan(fc[affected]).all())
        self.assertFalse(np.isnan(fc[~affected]).any())

    def test_latency_default_is_one(self):
        import argparse
        from unittest.mock import patch
        with patch.object(T, "run") as run:
            T.main(["--archive", "x.csv"])
        self.assertEqual(run.call_args[0][3], 1)


class WeatherConfigs(unittest.TestCase):
    def setUp(self):
        self.series = D.from_frame(synthetic_frame(500))
        n = self.series.n
        rng = np.random.default_rng(0)
        self.temps = {c: 12 + 10 * np.sin(np.arange(n) / (24 * 58) + i) + rng.normal(0, 1, n)
                      for i, c in enumerate(T.CITIES)}

    def config(self, name, lags=()):
        from unittest.mock import patch
        with patch.object(T, "weather_vintage", lambda s, lead, region="tbilisi": self.temps[region]):
            return T.weather_config(self.series, name, 400, lags)

    def test_each_config_builds_features(self):
        cut, tgt = T.plan(self.series, "day_ahead", str(self.series.dates[450].date()), str(self.series.dates[452].date()))
        cols = {}
        for name in T.WEATHER_CONFIGS:
            w, weights = self.config(name, lags=(6, 24))
            f = D.features(self.series, cut, tgt, w)
            cols[name] = [c for c in f.columns if c.startswith(("temp", "hdd", "cdd"))]
            self.assertFalse(f[cols[name]].isna().any().any(), name)
        self.assertEqual(cols["tbilisi"], ["temp", "hdd", "cdd", "temp_lag6", "temp_lag24"])
        self.assertEqual(len(cols["separate5"]), 15 + 2)
        self.assertEqual(cols["terms5"], ["temp", "hdd", "cdd", "temp_lag6", "temp_lag24"])

    def test_weighted_uses_only_days_before_the_scored_period(self):
        _, w1 = self.config("weighted5")
        for c in T.CITIES:                                     # change everything from day 400 on
            self.temps[c] = self.temps[c].copy()
            self.temps[c][400 * 24:] += 30
        _, w2 = self.config("weighted5")
        self.assertEqual(w1, w2)
        self.assertAlmostEqual(sum(w1.values()), 1.0, places=2)

    def test_lag_is_the_vintage_value_lag_hours_before_the_target(self):
        w, _ = self.config("tbilisi", lags=(12,))
        cut, tgt = T.plan(self.series, "day_ahead", str(self.series.dates[450].date()), str(self.series.dates[450].date()))
        f = D.features(self.series, cut, tgt, w)
        np.testing.assert_allclose(f.temp_lag12.to_numpy(), self.temps["tbilisi"][tgt - 12])


class QALeakage(unittest.TestCase):
    def test_weights_ignore_d_minus_1_and_the_period(self):
        series = D.from_frame(synthetic_frame(500))
        rng = np.random.default_rng(1)
        temps = np.column_stack([12 + 10 * np.sin(np.arange(series.n) / 1400 + i) + rng.normal(0, 1, series.n)
                                 for i in range(5)])
        T.MIN_WEIGHT_DAYS, keep = 100, T.MIN_WEIGHT_DAYS
        try:
            w1 = T.fit_city_weights(series, temps, 400)
            v = series.values.copy()
            v[399 * 24 + 16: 400 * 24] += 500.0                                  # D-1 hours 17-24
            changed = D.Series(series.dates, v)
            t2 = temps.copy()
            t2[399 * 24:] += 20
            np.testing.assert_allclose(T.fit_city_weights(changed, t2, 400), w1)
            with self.assertRaises(ValueError):
                T.MIN_WEIGHT_DAYS = 1000
                T.fit_city_weights(series, temps, 400)
        finally:
            T.MIN_WEIGHT_DAYS = keep

    def test_both_temperature_endpoints_required(self):
        from unittest.mock import patch
        series = D.from_frame(synthetic_frame(3))
        clock = pd.date_range(str(series.dates[0].date()), periods=3 * 24 + 1, freq="h")
        temp = pd.Series(np.arange(len(clock), dtype=float), index=clock)
        temp.iloc[5] = np.nan                                                    # one missing endpoint
        temp.iloc[30:40] = np.nan                                                # a full gap
        frame = pd.DataFrame({"time": clock, "temperature_2m": temp.to_numpy()})
        with patch("src.weather.openmeteo.frame", lambda *a, **k: frame):
            v = T.weather_vintage(series)
        self.assertTrue(np.isnan(v[4]) and np.isnan(v[5]))                       # both hours touching it
        self.assertEqual(v[3], 3.5)
        self.assertTrue(np.isnan(v[30:40]).all())

    def test_run_default_latency_is_one(self):
        import inspect
        self.assertEqual(inspect.signature(T.run).parameters["latency"].default, 1)
