"""Issue #4 acceptance gates that AppTest/unit tests can verify (synthetic data only)."""
import os
import socket
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import plotly.graph_objects as go
import pandas as pd

from src import datasource as ds
from src.dashboard.pages import PAGES
from src.dashboard.theme import show_gaps
from tests.test_app import archive
from tests.test_dashboard import synthetic_archive, synthetic_results

from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app.py")


class Fixtures(unittest.TestCase):
    def reason(self, text):
        try:
            ds.from_text(text, "t", "t")
        except Exception as exc:
            return getattr(exc, "reason", None) or str(exc)
        return "accepted"

    def test_zero_values_are_kept_not_rejected_or_altered(self):
        # Rule for zero/negative values is an owner decision: kept exactly as the source gives them.
        a = ds.from_text(archive([("2025-01-01", 1, 0)]), "t", "t")
        self.assertEqual(float(a.frame.source_value.iloc[0]), 0.0)


class Gaps(unittest.TestCase):
    def test_line_breaks_at_missing_hours_and_values_unchanged(self):
        t = list(pd.date_range("2026-12-01", periods=6, freq="h"))
        del t[3]
        fig = show_gaps(go.Figure(go.Scatter(x=t, y=[1, 2, 3, 5, 6], mode="lines")))
        ys = list(fig.data[0].y)
        self.assertEqual(ys, [1, 2, 3, None, 5, 6])
        self.assertFalse(fig.data[0].connectgaps)

    def test_regular_series_is_untouched(self):
        t = list(pd.date_range("2026-12-01", periods=4, freq="h"))
        fig = show_gaps(go.Figure(go.Scatter(x=t, y=[1, 2, 3, 4], customdata=[[1], [2], [3], [4]])))
        self.assertEqual(list(fig.data[0].y), [1, 2, 3, 4])
        self.assertEqual(len(fig.data[0].customdata), 4)

    def test_customdata_and_text_are_padded_at_the_gap(self):
        t = list(pd.date_range("2026-12-01", periods=5, freq="h"))
        del t[2]
        fig = show_gaps(go.Figure(go.Scatter(x=t, y=[10, 11, 13, 14], mode="lines",
                                             customdata=[["a", 1], ["b", 2], ["d", 4], ["e", 5]],
                                             text=["a", "b", "d", "e"])))
        tr = fig.data[0]
        self.assertEqual(list(tr.y), [10, 11, None, 13, 14])
        self.assertEqual([list(c) for c in tr.customdata], [["a", 1], ["b", 2], [None, None], ["d", 4], ["e", 5]])
        self.assertEqual(list(tr.text), ["a", "b", None, "d", "e"])
        self.assertEqual(len(tr.x), 5)


class TouchTargets(unittest.TestCase):
    def test_small_streamlit_controls_get_44px_hit_boxes(self):
        import re
        from src.dashboard.theme import CSS
        for label in ("Choose date range", "Open", "Help for", "Scroll tabs right"):
            self.assertIn(label, CSS, label)
        rule = CSS[CSS.index('[aria-label="Choose date range"]'):]
        rule = rule[:rule.index("}}") if "}}" in rule else rule.index("}")]
        self.assertTrue(re.search(r"min-width: 44px", rule) and re.search(r"min-height: 44px", rule))
        self.assertIn(".modebar-btn {min-width: 44px; min-height: 44px", CSS)


class Heatmap(unittest.TestCase):
    def test_year_labels_are_categories(self):
        from src.dashboard.theme import heatmap
        fig = heatmap([[1, 2], [3, 4]], ["01", "02"], ["2023", "2024"])
        self.assertEqual(fig.layout.yaxis.type, "category")
        self.assertEqual(fig.layout.xaxis.type, "category")


class App(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        folder = Path(self.temp.name)
        (folder / "demand.csv").write_text(synthetic_archive(), newline="")
        (folder / "results").mkdir()
        synthetic_results(folder / "results")
        self.env = patch.dict(os.environ, {"DEMANDCAST_ARCHIVE": str(folder / "demand.csv"),
                                           "DEMANDCAST_RESULTS": str(folder / "results"),
                                           "DEMANDCAST_ALLOW_LOCAL_UNGATED": "1"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_language_survives_reload_via_url(self):
        app = AppTest.from_file(APP, default_timeout=60)
        app.query_params["lang"] = "en"
        app.query_params["page"] = "history"
        app.run()
        self.assertEqual(app.sidebar.radio[0].value, "English")
        app.run()                                             # rerun
        self.assertEqual(app.sidebar.radio[0].value, "English")
        self.assertEqual(app.query_params["lang"], "en")
        self.assertEqual(app.query_params["page"], "history")

    def test_no_network_requests_from_page_reruns(self):
        calls = []

        def refuse(*args, **kwargs):
            calls.append(args[:1])
            raise OSError("network disabled in test")
        with patch.object(socket, "create_connection", refuse), patch.object(socket.socket, "connect", refuse):
            for key, _, _ in PAGES:
                app = AppTest.from_file(APP, default_timeout=60)
                app.query_params["page"] = key
                app.run()
                app.run()
                self.assertFalse(app.exception, key)
        self.assertEqual(calls, [])

    def test_stale_archive_is_flagged(self):
        app = AppTest.from_file(APP, default_timeout=60)
        app.query_params["page"] = "quality"
        app.query_params["lang"] = "en"
        app.run()
        text = " ".join(m.value for m in app.markdown)
        self.assertIn("days since last observation", text)
        self.assertIn("dc-warn", text)                       # synthetic archive ends 2024-12-31


if __name__ == "__main__":
    unittest.main()
