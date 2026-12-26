"""Ten-page dashboard: every page in both languages, with and without data and results.
Synthetic archives and results only."""
import gzip
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

import numpy as np
import pandas as pd
from streamlit.testing.v1 import AppTest

from src import results
from src.dashboard import derived
from src.dashboard.pages import PAGES, metrics_table

APP = str(Path(__file__).resolve().parents[1] / "app.py")
HEADER = "source_date,source_hour,source_value,workbook_sha256\r\n"


def synthetic_archive(start="2023-01-01", end="2024-12-31", drop=(), duplicate=()):
    days = pd.date_range(start, end, freq="D")
    rows = []
    for i, day in enumerate(days):
        for h in range(1, 25):
            if (str(day.date()), h) in drop:
                continue
            value = 1500 + 300 * np.cos(2 * np.pi * day.day_of_year / 365) + 150 * np.sin(np.pi * h / 24) + (i % 7) * 5
            line = f"{day.date()},{h},{value:.3f},abc\r\n"
            rows.append(line)
            if (str(day.date()), h) in duplicate:
                rows.append(line)
    return HEADER + "".join(rows)


def synthetic_results(folder, start="2023-01-01"):
    metrics = {"mae": 50.0, "rmse": 70.0, "wape_pct": 3.0, "bias": -1.0, "peak_mae": 60.0, "peak_bias": 2.0,
               "peak_timing_mae_hours": 1.5, "coverage": 1.0, "cpu_seconds": 2.0}
    horizon = {"pairs": 48, "origins": 2, "models": {
        "daily_naive": dict(metrics, mae=62.0, common_pairs=dict(metrics, mae=61.0)),
        "ridge": dict(metrics, common_pairs=dict(metrics)),
        "prophet": {"status": "not run: No module named 'prophet'"}}}
    report = {"status": "synthetic", "period": "validation", "weather": "not used",
              "horizons": {"rolling24": horizon, "day_ahead": horizon, "d7": horizon, "d30": horizon,
                           "m12": {"models": {"seasonal_naive": dict(metrics, by_lead_mae={"1": 10.0, "2": 12.0})}}}}
    (folder / "tournament_validation.json").write_text(json.dumps(report))
    targets = np.arange(400 * 24, 402 * 24)
    table = pd.DataFrame({"cutoff": 0, "target": targets, "actual": 1600.0, "daily_naive": 1610.0, "ridge": 1595.0})
    (folder / "forecasts_validation_day_ahead.csv.gz").write_bytes(gzip.compress(table.to_csv(index=False).encode()))
    (folder / "bundle.json").write_text(json.dumps({"archive_sha256": "", "series_start": start}))
    sens = {"status": "synthetic", "train_years": [2023], "holdout_year": 2024, "best_by_holdout_mae": "equal",
            "weightings": {"equal": {"base_heat": 16.0, "base_cool": 20.0, "train_r2": 0.7, "heat_slope_per_degC": 20.0,
                                     "cool_slope_per_degC": 30.0, "holdout_mae": 80.0, "holdout_bias": -5.0,
                                     "weights": {"tbilisi": 1.0}}},
            "yearly_slopes": {"2023": {"heat_slope": 20.0, "cool_slope": 30.0, "r2": 0.7}}}
    (folder / "weather_sensitivity.json").write_text(json.dumps(sens))
    days = pd.date_range("2023-01-01", "2024-12-31", freq="D")
    pd.DataFrame({"date": days.date, "temperature": 15 + 10 * np.sin(np.arange(len(days)) / 58)}).to_csv(
        folder / "daily_temperature.csv", index=False)


class Pages(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.folder = Path(self.temp.name)
        os.environ["DEMANDCAST_ARCHIVE"] = str(self.folder / "demand.csv")
        os.environ["DEMANDCAST_RESULTS"] = str(self.folder / "results")
        os.environ["DEMANDCAST_ALLOW_LOCAL_UNGATED"] = "1"  # local development mode for page rendering tests

    def tearDown(self):
        os.environ.pop("DEMANDCAST_ARCHIVE", None)
        os.environ.pop("DEMANDCAST_RESULTS", None)
        os.environ.pop("DEMANDCAST_ALLOW_LOCAL_UNGATED", None)
        self.temp.cleanup()

    def open(self, page, english=False):
        app = AppTest.from_file(APP, default_timeout=60)
        app.query_params["page"] = page
        app.run()
        if english:
            app = app.sidebar.radio[0].set_value("English").run()
        self.assertFalse(app.exception, f"{page}: {app.exception}")
        return app

    @staticmethod
    def text(app):
        return " ".join(m.value for m in app.markdown) + " ".join(c.value for c in app.caption)

    def test_every_page_renders_without_data_and_shows_no_figures(self):
        for key, georgian, english in PAGES:
            ka, en = self.open(key), self.open(key, english=True)
            self.assertIn(georgian, [s.value for s in ka.subheader])
            self.assertIn(english, [s.value for s in en.subheader])
            if key not in ("methodology",):
                self.assertTrue(any(w in self.text(en) for w in ("not connected", "No figures", "not issued", "none")),
                                f"{key} has no empty state")
            self.assertEqual(len(en.dataframe), 0, f"{key} shows a table without data")

    def test_every_page_renders_with_archive_and_results(self):
        (self.folder / "demand.csv").write_text(synthetic_archive(), newline="")
        (self.folder / "results").mkdir()
        synthetic_results(self.folder / "results")
        for key, _, _ in PAGES:
            self.open(key)
            self.open(key, english=True)

    def test_models_page_separates_backtest_from_prospective(self):
        (self.folder / "results").mkdir()
        synthetic_results(self.folder / "results")
        app = self.open("models", english=True)
        text = self.text(app)
        self.assertIn("No prospective evaluation yet", text)
        self.assertIn("No production model is selected", " ".join(i.value for i in app.info))
        self.assertGreaterEqual(len(app.dataframe), 5)

    def test_forecasts_page_says_no_forecasts_are_issued(self):
        app = self.open("forecasts", english=True)
        self.assertIn("No operational forecasts are issued yet", self.text(app))

    def test_query_parameter_selects_the_page(self):
        app = self.open("quality", english=True)
        self.assertEqual(app.sidebar.radio(key="page").value, "quality")


class PrivacyGate(unittest.TestCase):
    """QA 2026-12-12 (#12 P2): with a populated archive AND populated results, no page in either
    language - opened directly by ?page= - reads, displays or offers either data class unless the
    viewer gate passed; revoked access hides both again."""
    VIEWER = {"passphrase_sha256": hashlib.sha256(b"viewer").hexdigest()}

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.folder = Path(self.temp.name)
        (self.folder / "demand.csv").write_text(synthetic_archive(), newline="")
        (self.folder / "results").mkdir()
        synthetic_results(self.folder / "results")
        os.environ["DEMANDCAST_ARCHIVE"] = str(self.folder / "demand.csv")
        os.environ["DEMANDCAST_RESULTS"] = str(self.folder / "results")
        os.environ.pop("DEMANDCAST_ALLOW_LOCAL_UNGATED", None)

    def tearDown(self):
        for name in ("DEMANDCAST_ARCHIVE", "DEMANDCAST_RESULTS"):
            os.environ.pop(name, None)
        self.temp.cleanup()

    @staticmethod
    def visible(app):
        return bool(app.metric or app.dataframe or app.get("plotly_chart") or app.get("download_button")
                    or app.get("arrow_line_chart"))

    def open(self, page, english, configure, passphrase=None):
        app = AppTest.from_file(APP, default_timeout=60)
        if configure:
            app.secrets["viewer_access"] = self.VIEWER
        app.query_params["page"] = page
        app.run()
        if english:
            app = app.sidebar.radio[0].set_value("English").run()
        if passphrase is not None:
            app = app.sidebar.text_input(key="viewer_passphrase").set_value(passphrase).run()
        self.assertFalse(app.exception, f"{page}: {app.exception}")
        return app

    def test_no_page_in_either_language_shows_data_without_access(self):
        from src import results as results_module
        reads = []
        original = results_module.local_dir
        with mock.patch.object(results_module, "local_dir", side_effect=lambda *a, **k: reads.append(1) or original(*a, **k)):
            for key, _, _ in PAGES:
                for english in (False, True):
                    for label, configure, passphrase in (("gate missing", False, None), ("no passphrase", True, None),
                                                         ("wrong passphrase", True, "wrong")):
                        app = self.open(key, english, configure, passphrase)
                        self.assertFalse(self.visible(app), f"{key} en={english} {label}")
                        self.assertEqual(len(app.subheader), 0, f"{key} en={english} {label}: page rendered")
        self.assertEqual(reads, [], "the results folder was read without access")

    def test_access_shows_data_and_revocation_hides_it_again(self):
        for key in ("overview", "models", "downloads"):
            app = self.open(key, True, True, "viewer")
            self.assertTrue(self.visible(app), f"{key}: data expected with access")
            app = app.sidebar.text_input(key="viewer_passphrase").set_value("revoked").run()
            self.assertFalse(self.visible(app), f"{key}: data still shown after revocation")


class Quality(unittest.TestCase):
    def test_missing_and_duplicate_hours_are_counted(self):
        from io import StringIO
        from src.archive import load
        text = synthetic_archive("2024-01-01", "2024-01-03", drop={("2024-01-02", 5)}, duplicate={("2024-01-03", 7)})
        frame = load(StringIO(text))
        q = derived.compute_quality(frame)
        self.assertEqual(q["missing"], 1)
        self.assertEqual(q["duplicates"], 2)
        self.assertEqual(q["expected"], 72)
        self.assertEqual(int(q["by_year"].loc[2024, "missing_hours"]), 1)


class Results(unittest.TestCase):
    def test_local_folder_and_gzip_fallback(self):
        with TemporaryDirectory() as temp:
            synthetic_results(Path(temp))
            loaded, problems = results.load({}, {"DEMANDCAST_RESULTS": temp})
            self.assertEqual(problems, [])
            self.assertEqual(loaded["_origin"], "local")
            self.assertIn("tournament_validation", loaded)
            self.assertEqual(len(loaded["forecasts_validation_day_ahead"]), 48)

    def test_private_store_reads_prefix_and_skips_404_without_archive_pin(self):
        from urllib.error import HTTPError
        seen = []

        class Response:
            headers = {}

            def __init__(self, body):
                self.body = body

            def read(self, n):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(request, timeout):
            seen.append(request.full_url)
            if request.full_url.endswith("bundle.json"):
                return Response(b'{"series_start": "2021-01-01"}')
            raise HTTPError(request.full_url, 404, "nf", {}, None)

        config = {"kind": "https", "url": "https://store.invalid/demand.csv", "results_prefix": "https://store.invalid/r/",
                  "sha256": "0" * 64}
        loaded, problems = results.load({"private_store": config}, {}, opener)
        self.assertEqual(problems, [])
        self.assertEqual(loaded["bundle"]["series_start"], "2021-01-01")
        self.assertTrue(all(u.startswith("https://store.invalid/r/") for u in seen))

    def test_no_prefix_means_local(self):
        loaded, _ = results.load({"private_store": {"kind": "https", "url": "https://x.invalid/a"}},
                                 {"DEMANDCAST_RESULTS": "/nonexistent"})
        self.assertEqual(loaded, {"_origin": "local"})


class MetricsTable(unittest.TestCase):
    def test_sorted_by_mae_with_not_run_models_kept(self):
        horizon = {"models": {"a": {"mae": 5.0, "common_pairs": {"mae": 4.0}}, "b": {"mae": 3.0},
                              "c": {"status": "not run: x"}}}
        table = metrics_table(horizon)
        self.assertEqual(list(table.index[:2]), ["b", "a"])
        self.assertEqual(table.loc["c", "status"], "not run: x")
        self.assertEqual(metrics_table(horizon, common=True).loc["a", "mae"], 4.0)


if __name__ == "__main__":
    unittest.main()


class GeorgianDates(unittest.TestCase):
    def test_date_axes_have_no_english_month_names_in_georgian(self):
        import plotly.graph_objects as go
        from src.dashboard.theme import localize_dates
        fig = localize_dates(go.Figure(go.Scatter(x=["2026-12-01", "2026-12-02"], y=[1, 2])), True)
        self.assertEqual(fig.layout.xaxis.tickformat, "%d.%m.%Y")
        self.assertIsNone(localize_dates(go.Figure(go.Scatter(x=["2026-12-01"], y=[1])), False).layout.xaxis.tickformat)
        self.assertIsNone(localize_dates(go.Figure(go.Bar(x=[1, 2], y=[1, 2])), True).layout.xaxis.tickformat)
        import pandas as pd
        stamps = pd.date_range("2026-12-01", periods=3, freq="h").values      # hourly datetime64
        self.assertEqual(localize_dates(go.Figure(go.Scatter(x=stamps, y=[1, 2, 3])), True).layout.xaxis.tickformat, "%d.%m %H:%M")
        days = pd.date_range("2026-12-01", periods=3, freq="D").values
        self.assertEqual(localize_dates(go.Figure(go.Scatter(x=days, y=[1, 2, 3])), True).layout.xaxis.tickformat, "%d.%m.%Y")
        self.assertEqual(localize_dates(go.Figure(go.Scatter(x=["2026-11", "2026-12"], y=[1, 2])), True).layout.xaxis.tickformat, "%m.%Y")

    def test_language_is_per_session(self):
        from streamlit.testing.v1 import AppTest
        script = """
import streamlit as st
import plotly.graph_objects as go
from src.dashboard import theme
theme.set_language(st.session_state.get("want", True))
fig = go.Figure(go.Scatter(x=["2026-12-01", "2026-12-02"], y=[1, 2]))
theme.chart(fig)
"""
        ka, en = AppTest.from_string(script), AppTest.from_string(script)
        en.session_state["want"] = False
        ka.run(); en.run(); ka.run()                       # interleaved sessions
        import json
        spec = lambda at: json.loads(at.get("plotly_chart")[0].proto.spec)["layout"].get("xaxis", {}).get("tickformat")
        self.assertEqual(spec(ka), "%d.%m.%Y")
        self.assertIsNone(spec(en))
