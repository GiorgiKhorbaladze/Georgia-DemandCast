"""Historical analytics on synthetic archives with hand-checkable answers."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pandas as pd

from src import analytics
from src.archive import COLUMNS


def archive(start, days, value):
    """Hourly synthetic archive; value(date, hour) gives each source value."""
    dates = pd.date_range(start, periods=days, freq="D")
    rows = [(d, h, value(d, h), "x") for d in dates for h in range(1, 25)]
    return pd.DataFrame(rows, columns=COLUMNS)


def flat_by_year(d, h):
    return {2023: 100, 2024: 110}[d.year]


class Annual(unittest.TestCase):
    def setUp(self):
        frame = archive("2023-01-01", 731, flat_by_year)  # 2023 (365 d) and 2024 (366 d)
        self.data = analytics.prepare(frame)
        self.annual = analytics.annual(self.data)

    def test_sum_mean_and_hours(self):
        self.assertEqual(list(self.annual.hours), [8760, 8784])
        self.assertEqual(list(self.annual["sum"]), [876000, 966240])
        self.assertEqual(list(self.annual["mean"]), [100, 110])

    def test_growth_of_mean_is_leap_neutral_and_sum_is_not(self):
        self.assertAlmostEqual(self.annual.loc[2024, "growth_mean_pct"], 10.0)
        self.assertAlmostEqual(self.annual.loc[2024, "growth_sum_pct"], (966240 / 876000 - 1) * 100)
        self.assertGreater(self.annual.loc[2024, "growth_sum_pct"], 10.0)

    def test_load_factor_is_one_for_flat_load(self):
        self.assertEqual(list(self.annual.load_factor), [1.0, 1.0])


class Extremes(unittest.TestCase):
    def test_peak_and_minimum_keep_date_and_source_hour_label(self):
        def value(d, h):
            if (d.month, d.day, h) == (7, 15, 19):
                return 2500.25
            if (d.month, d.day, h) == (4, 2, 5):
                return 900.5
            return 1500
        a = analytics.annual(analytics.prepare(archive("2025-01-01", 365, value)))
        self.assertEqual(a.loc[2025, "peak"], 2500.25)
        self.assertEqual(str(a.loc[2025, "peak_date"]), "2025-07-15")
        self.assertEqual(a.loc[2025, "peak_hour_label"], 19)
        self.assertEqual(a.loc[2025, "min"], 900.5)
        self.assertEqual(str(a.loc[2025, "min_date"]), "2025-04-02")
        self.assertEqual(a.loc[2025, "min_hour_label"], 5)


class Profiles(unittest.TestCase):
    def setUp(self):
        # Weekdays 1000 + hour, weekends 800 + hour; 2025-01-06 is a Monday.
        self.frame = archive("2025-01-06", 28, lambda d, h: (800 if d.day_of_week >= 5 else 1000) + h)

    def test_weekly_profile_rows_and_values(self):
        table = analytics.weekly_profile(analytics.prepare(self.frame))
        self.assertEqual(list(table.index), analytics.WEEKDAYS)
        self.assertEqual(table.loc["Mon", 1], 1001)
        self.assertEqual(table.loc["Sun", 24], 824)

    def test_weekday_weekend_ratio(self):
        table = analytics.day_types(analytics.prepare(self.frame))
        self.assertEqual(table.loc[1, "weekday"], 1001)
        self.assertEqual(table.loc[1, "weekend"], 801)
        self.assertAlmostEqual(table.loc[1, "weekend_to_weekday"], 801 / 1001)
        self.assertNotIn("holiday", table.columns)

    def test_verified_holidays_are_separated_only_when_supplied(self):
        data = analytics.prepare(self.frame, holidays=["2025-01-07"])  # a Tuesday
        table = analytics.day_types(data)
        self.assertEqual(table.loc[1, "holiday"], 1001)
        self.assertEqual(int(data.holiday.sum()), 24)

    def test_seasonal_index_is_relative_to_the_same_year(self):
        frame = archive("2025-01-01", 365, lambda d, h: 200 if d.month == 1 else 100)
        m = analytics.monthly(analytics.prepare(frame))
        annual_mean = (31 * 200 + 334 * 100) / 365
        self.assertAlmostEqual(m.loc[(2025, 1), "seasonal_index"], 200 / annual_mean)
        self.assertAlmostEqual(m.loc[(2025, 2), "seasonal_index"], 100 / annual_mean)


class Duration(unittest.TestCase):
    def test_curve_is_sorted_and_complete(self):
        frame = archive("2025-01-01", 365, lambda d, h: d.day_of_year * 100 + h)
        curves = analytics.duration_curves(analytics.prepare(frame))
        curve = curves[2025]
        self.assertEqual(len(curve), 8760)
        self.assertTrue(curve.value.is_monotonic_decreasing)
        self.assertEqual(curve.exceedance_pct.iloc[-1], 100)
        summary = analytics.duration_summary(curves)
        self.assertEqual(summary.loc[2025, "P100"], curve.value.min())
        self.assertEqual(summary.loc[2025, "P0.1"], curve.value.iloc[8])  # 0.1 % of 8760 hours = 9th value


class Precision(unittest.TestCase):
    def test_fractional_values_counted_and_not_rounded(self):
        frame = archive("2025-06-01", 2, lambda d, h: 1618.9720416300001 if d.day == 2 else 1600)
        data = analytics.prepare(frame)
        profile = analytics.precision_profile(data)
        self.assertEqual(int(profile.loc[(2025, 6), "fractional"]), 24)
        self.assertEqual(analytics.annual(data).loc[2025, "peak"], 1618.9720416300001)


class DailyViews(unittest.TestCase):
    def test_daily_peak_and_minimum_labels(self):
        days = analytics.daily(analytics.prepare(archive("2024-01-01", 3, lambda d, h: h if h != 19 else 50)))
        self.assertEqual(list(days.peak_hour_label), [19, 19, 19])
        self.assertEqual(list(days.min_hour_label), [1, 1, 1])
        self.assertEqual(list(days.hours), [24, 24, 24])
        self.assertEqual(days["sum"].iloc[0], sum(range(1, 25)) - 19 + 50)

    def test_peak_timing_counts_days_per_month_and_hour_label(self):
        days = analytics.daily(analytics.prepare(archive("2024-01-30", 3, lambda d, h: h if d.month == 1 else 25 - h)))
        table = analytics.peak_timing(days)
        self.assertEqual(table.loc[1, 24], 2)
        self.assertEqual(table.loc[2, 1], 1)

    def test_unusual_day_is_flagged_against_the_same_weekday(self):
        def value(d, h):
            if d == pd.Timestamp("2024-03-13"):
                return 50.0
            return 100.0 + d.day_of_year % 5  # small, irregular variation
        days = analytics.daily(analytics.prepare(archive("2024-01-01", 120, value)))
        flagged = analytics.unusual_days(days)
        self.assertEqual([str(d) for d in flagged.index], ["2024-03-13"])
        self.assertEqual(flagged.iloc[0].weekday, "Wed")
        self.assertLess(flagged.iloc[0].robust_score, -3.5)

    def test_flat_neighbours_do_not_raise(self):
        days = analytics.daily(analytics.prepare(archive("2024-01-01", 60, lambda d, h: 100)))
        self.assertTrue(analytics.unusual_days(days).empty)


class Outputs(unittest.TestCase):
    def test_build_writes_tables_with_status_line_and_report(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "demand.csv"
            archive("2024-01-01", 400, lambda d, h: 1000 + h).assign(
                source_date=lambda f: f.source_date.dt.strftime("%Y-%m-%d")).to_csv(path, index=False)
            out = Path(temp) / "analytics"
            analytics.build(path, out)
            annual = (out / "annual.csv").read_text()
            self.assertTrue(annual.startswith("# MW hourly values as stored"))
            self.assertTrue((out / "duration_curves.csv").exists())
            report = (out / "report.html").read_text(encoding="utf-8")
            self.assertIn("PRIVATE, EXPERIMENTAL", report)
            self.assertIn("series composition UNCONFIRMED", report)

    def test_default_output_is_ignored_by_git(self):
        import subprocess
        code = subprocess.run(["git", "check-ignore", "-q", "--no-index", "data/analytics/report.html"],
                              cwd=analytics.ROOT).returncode
        self.assertEqual(code, 0)


class ComparisonsAndAnomalies(unittest.TestCase):
    def test_monthly_yoy_and_cagr(self):
        data = analytics.prepare(archive("2023-01-01", 731, flat_by_year))
        yoy = analytics.monthly_yoy(data)
        self.assertAlmostEqual(yoy[("change_pct", 2)].loc[2024], 10.0)  # leap February still +10 %
        self.assertTrue(pd.isna(yoy[("change_pct", 1)].loc[2023]))
        self.assertAlmostEqual(analytics.cagr(analytics.annual(data)), 10.0)

    def test_compare_periods(self):
        data = analytics.prepare(archive("2023-01-01", 731, flat_by_year))
        table = analytics.compare_periods(data, 2023, 2024)
        self.assertEqual((table.loc["hours", "first"], table.loc["hours", "second"]), (8760, 8784))
        self.assertAlmostEqual(table.loc["mean", "difference_pct"], 10.0)
        month = analytics.compare_periods(data, (2023, 2), (2024, 2))
        self.assertEqual((month.loc["hours", "first"], month.loc["hours", "second"]), (672, 696))
        with self.assertRaises(ValueError):
            analytics.compare_periods(data, 2020, 2024)

    def test_holiday_impact_uses_same_weekday_neighbours(self):
        holiday = pd.Timestamp("2024-05-26")  # a Sunday
        frame = archive("2024-04-01", 120, lambda d, h: 50 if d == holiday else 100)
        days = analytics.daily(analytics.prepare(frame, [holiday]))
        impact = analytics.holiday_impact(days, [holiday, pd.Timestamp("2030-01-01")])
        self.assertEqual(list(impact.index.astype(str)), ["2024-05-26"])
        self.assertAlmostEqual(impact.ratio.iloc[0], 0.5)

    def test_hourly_anomaly_and_flat_run_are_listed_not_changed(self):
        def value(d, h):
            if d == pd.Timestamp("2024-03-10") and h == 7:
                return 900
            if d == pd.Timestamp("2024-03-20") and h in (3, 4, 5, 6):
                return 77.5
            return 100 + h + (d.day % 5)
        frame = archive("2024-03-01", 31, value)
        data = analytics.prepare(frame)
        hits = analytics.hourly_anomalies(data)
        self.assertIn(("2024-03-10", 7), {(str(r.date), r.hour_label) for r in hits.itertuples()})
        runs = analytics.flat_runs(data)
        self.assertEqual(runs[["start_hour_label", "end_hour_label", "hours", "value"]].values.tolist(), [[3, 6, 4, 77.5]])
        self.assertEqual(int(frame.source_value.max()), 900)  # inputs untouched

    def test_bundled_calendar_names_its_confirmation(self):
        from src import calendar_ge
        self.assertIn("owner-confirmed", calendar_ge.SOURCE)
        dates = calendar_ge.holiday_dates([2025])
        self.assertIn(pd.Timestamp("2025-04-20").date(), dates)  # Orthodox Easter 2025
        self.assertTrue(all(d.year == 2025 for d in dates))

    def test_build_labels_holiday_source_when_applied(self):
        from src import calendar_ge
        with TemporaryDirectory() as folder:
            path = Path(folder) / "demand.csv"
            archive("2024-01-01", 60, lambda d, h: 100 + h).assign(
                source_date=lambda f: f.source_date.dt.strftime("%Y-%m-%d")).to_csv(path, index=False)
            analytics.build(path, Path(folder) / "out", calendar_ge.holiday_dates([2024]))
            first = (Path(folder) / "out/annual.csv").read_text().splitlines()[0]
            self.assertIn("owner-confirmed", first)
            self.assertTrue((Path(folder) / "out/holiday_impact.csv").exists())


if __name__ == "__main__":
    unittest.main()
