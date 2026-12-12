"""Synthetic tests for the 2026 headed workbook layout, the system events registry and the
blackout treatments. No owner data is used."""
import json
from calendar import monthrange

import numpy as np
import pandas as pd
import tempfile
import unittest
from pathlib import Path
from openpyxl import Workbook

from src import events, ingest
from src.forecast import tournament


def headed_book(path, year=2026, months=3, last_day=None, shift=0, edit=None):
    """Owner-like 2026 layout: units row, header with year columns, hours, Max/Min/Deviation,
    monthly summary rows; days after `last_day` of the last month left empty (template)."""
    book = Workbook()
    book.remove(book.active)
    for month in range(1, 13):
        sheet = book.create_sheet(f"{month:02}")
        pad = [None] * shift
        header = [*pad, "პერიოდი", 2024, "t", "tmax", 2025, "t", "tmax", 2026, "t", "tmax",
                  *[str(h) for h in range(1, 25)], "Max", "Min", "Deviation"]
        sheet.append([*pad, None, "მლნ", None, None, "მლნ", None, None, "მლნ", None, None])
        sheet.append(header)
        for day in range(1, 32):  # template always has 31 rows
            published = month < months or (month == months and (last_day is None or day <= last_day))
            if day > monthrange(year, month)[1] or month > months or not published:
                sheet.append([*pad, day] + [None] * (len(header) - 1))
                continue
            hours = [1000.0 + 10 * h + day + 0.123 for h in range(1, 25)]
            sheet.append([*pad, day, 1.0, 5, 9, 1.0, 5, 9, sum(hours) / 1000, 3, 7, *hours,
                          max(hours), min(hours), max(hours) - min(hours)])
        sheet.append([*pad, "ოპერატიული"])
        sheet.append([*pad, "X ფაქტი"])
        sheet.append([*pad, "სხვაობა"])
        if edit:
            edit(sheet, month)
    book.save(path)
    return path


def synthetic_frame(days=60, blackout_day=45, hours=(3, 4), recovery=5):
    dates = pd.date_range("2026-03-02", periods=days, freq="D")
    rows = []
    for d, day in enumerate(dates):
        for h in range(1, 25):
            v = 1000 + 50 * np.sin(h / 24 * 2 * np.pi) + (0 if day.dayofweek < 5 else -100)
            if d == blackout_day and h in hours:
                v *= 0.2
            if d == blackout_day and h == recovery:
                v *= 0.8
            rows.append((day, h, float(v)))
    frame = pd.DataFrame(rows, columns=["source_date", "source_hour", "source_value"])
    registry = {"events": [{"date": str(dates[blackout_day].date()), "category": "BLACKOUT"}]}
    return frame, registry, dates[blackout_day]



class Integration2026(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._dir.name)

    def tearDown(self):
        self._dir.cleanup()

    def test_headed_partial_year_values_exact(self):
        path = headed_book(self.tmp / "2026.xlsx", months=3, last_day=10)
        assert ingest.is_headed(path)
        obs = list(ingest.headed_observations(path))
        assert len(obs) == (31 + 28 + 10) * 24
        assert obs[0][1] == 1 and obs[23][1] == 24
        assert obs[0][2] == 1000.0 + 10 + 1 + 0.123  # unrounded source value


    def test_headed_layout_located_by_header_not_position(self):
        a = list(ingest.headed_observations(headed_book(self.tmp / "2026.xlsx", months=1)))
        shifted = self.tmp / "s" / "2026.xlsx"
        shifted.parent.mkdir()
        b = list(ingest.headed_observations(headed_book(shifted, months=1, shift=2)))
        assert [x[:3] for x in a] == [x[:3] for x in b]


    def test_headed_max_mismatch_rejected(self):
        def edit(sheet, month):
            if month == 1:
                col = [c.value for c in sheet[2]].index("Max") + 1
                sheet.cell(row=3, column=col, value=1.0)
        path = headed_book(self.tmp / "2026.xlsx", months=1, edit=edit)
        with self.assertRaises(ValueError):
            list(ingest.headed_observations(path))


    def test_headed_partial_day_rejected(self):
        def edit(sheet, month):
            if month == 1:
                col = [c.value for c in sheet[2]].index("5") + 1
                sheet.cell(row=3, column=col).value = None
        path = headed_book(self.tmp / "2026.xlsx", months=1, edit=edit)
        with self.assertRaises(ValueError):
            list(ingest.headed_observations(path))


    def test_control_report_never_changes_hours(self):
        path = headed_book(self.tmp / "2026.xlsx", months=1)
        report = ingest.control_report(path)
        assert report["day_count"] == 31
        obs = list(ingest.headed_observations(path))
        assert obs[0][2] == 1000.0 + 11.123


    def test_registry_holds_no_values_and_no_invented_bounds(self):
        registry = events.load_registry()
        text = json.dumps(registry)
        for event in registry["events"]:
            assert event["category"] in events.CATEGORIES
            if "UNCONFIRMED" in event.get("confirmation", ""):
                assert event.get("start") is None and event.get("end") is None
        assert "source_value" not in text


    def test_regimes_flag_blackout_and_recovery_only_on_confirmed_day(self):
        frame, registry, day = synthetic_frame()
        table = events.regimes(frame, registry)
        on_day = table[table.source_date == day].set_index("source_hour").regime
        assert list(on_day.loc[[3, 4]]) == ["BLACKOUT", "BLACKOUT"]
        assert on_day.loc[5] == "RECOVERY"
        assert (table[table.source_date != day].regime == "NORMAL").all()


    def test_reference_uses_only_earlier_days(self):
        frame, registry, day = synthetic_frame()
        wide = events._wide(frame)
        before = events.reference(wide, day, [])
        later = wide.copy()
        later.loc[day + pd.Timedelta(days=1):] *= 10  # future data must not change the reference
        assert events.reference(later, day, []).equals(before)


    def test_research_series_keeps_actuals_and_marks_estimates(self):
        frame, registry, day = synthetic_frame()
        table = events.regimes(frame, registry)
        values, flagged = events.research_series(frame, table)
        assert flagged.sum() == 3
        np.testing.assert_array_equal(values[~flagged], frame.source_value.to_numpy()[~flagged])
        est = events.expected_normal(frame, table)
        assert (est.actual.to_numpy() == frame.source_value.to_numpy()).all()
        assert (est.curtailed_estimate.dropna() < 0).all()
        assert set(est.series_note[flagged]) == {"expected = ESTIMATE (not actual)"}


    def test_treatments_declared(self):
        assert tournament.TREATMENTS == ("A", "B", "C", "D")
        assert 0 < tournament.DOWN_WEIGHT < 1
        assert tournament.PERIODS["test2026"][0] == "2026-01-01"


class PartialYear(unittest.TestCase):
    def setUp(self):
        from src import analytics
        self.analytics = analytics
        days = pd.date_range("2025-01-01", "2026-03-10", freq="D")
        frame = pd.DataFrame({"source_date": np.repeat(days, 24), "source_hour": np.tile(np.arange(1, 25), len(days))})
        frame["source_value"] = np.where(frame.source_date.dt.year == 2025, 100.0, 120.0)
        frame["workbook_sha256"] = "x"
        self.data = analytics.prepare(frame)

    def test_partial_year_has_coverage_and_no_growth_or_cagr(self):
        a = self.analytics.annual(self.data)
        self.assertFalse(bool(a.loc[2026, "complete"]))
        self.assertTrue(np.isnan(a.loc[2026, "growth_mean_pct"]))
        self.assertAlmostEqual(a.loc[2026, "coverage_pct"], 69 / 365 * 100)
        self.assertIsNone(self.analytics.cagr(a))  # one complete year only

    def test_same_period_compares_equal_windows(self):
        sp = self.analytics.same_period(self.data)
        self.assertEqual(list(sp.index), [2025, 2026])
        self.assertEqual(list(sp.hours), [69 * 24, 69 * 24])
        self.assertAlmostEqual(sp.loc[2026, "growth_mean_pct"], 20.0)
        self.assertEqual(sp.attrs["window"], "01-01..03-10")


class Upload2026EndToEnd(unittest.TestCase):
    """QA #14 P2: the dashboard upload path must accept a headed 2026 workbook, through the same
    dispatcher as the CLI build, and only after the viewer gate."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name)
        (self.root / "raw/gse").mkdir(parents=True)
        from tests.workbooks import make_workbook
        make_workbook(self.root / "raw/gse/2025.xlsx", 2025)
        headed_book(self.root / "raw/gse/2026.xlsx", months=2, last_day=10)
        self.files = [(f"{y}.xlsx", (self.root / f"raw/gse/{y}.xlsx").read_bytes()) for y in (2026, 2025)]

    def tearDown(self):
        self._dir.cleanup()

    def test_upload_path_equals_cli_build_for_legacy_and_headed_workbooks(self):
        from src.ui_data import process_upload
        ingest.build(self.root)
        expected = (self.root / "processed/demand.csv").read_bytes().decode()
        text = process_upload(self.files)
        self.assertEqual(text, expected)
        self.assertEqual(text.count("\n") - 1, (365 + 31 + 10) * 24)
        self.assertIn("2026-01-01,1,", text)  # January accepted (the legacy parser rejected it)

    def test_uploaded_2026_archive_renders_only_after_the_viewer_gate(self):
        from src.dashboard.pages import PAGES
        from src.ui_data import process_upload
        from tests.test_app import data_visible, gated_app
        text = process_upload(self.files)
        denied = gated_app(viewer="wrong", session={"uploaded_archive": text})
        self.assertFalse(data_visible(denied))
        app = gated_app(session={"uploaded_archive": text})
        for key, _, _ in PAGES:
            app = app.sidebar.radio(key="page").set_value(key).run()
            self.assertFalse(app.exception, key)
            self.assertEqual(app.session_state["page"], key)
        app = app.sidebar.radio(key="page").set_value("overview").run()
        cards = " ".join(str(m.value) for m in app.markdown)
        self.assertIn("2026", cards)
        self.assertTrue(data_visible(app))


class Slices(unittest.TestCase):
    def test_slices_partition_every_hour_including_normal_hours_on_event_days(self):
        from src.forecast.blackout_study import slices
        from src.forecast.data import from_frame
        frame, registry, day = synthetic_frame()
        table = events.regimes(frame, registry)
        masks = slices(from_frame(frame), table)
        parts = sum(masks[k].sum() for k in masks if k != "full")
        self.assertEqual(parts, masks["full"].sum())
        self.assertEqual(masks["event_day_normal"].sum(), 24 - 3)
        self.assertEqual(masks["after7"].sum(), 7 * 24)
