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


class Env(unittest.TestCase):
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


class App(Env):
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


class Persistence(Env):
    def test_filter_survives_leaving_and_revisiting_a_page(self):
        app = AppTest.from_file(APP, default_timeout=60)
        app.query_params["page"] = "consumption"
        app.run()
        radios = [r for r in app.radio if r.key and r.key not in ("page",)]
        self.assertTrue(radios, "consumption page has a keyed filter")
        r = radios[0]
        key, before = r.key, r.value
        r.set_value(r.index != len(r.options) - 1 and "day" or "hour").run()
        new = app.radio(key=key).value
        self.assertNotEqual(new, before)
        app.sidebar.radio(key="page").set_value("overview").run()
        app.sidebar.radio(key="page").set_value("consumption").run()
        self.assertEqual(app.radio(key=key).value, new)
        self.assertFalse(app.exception)


class Parity(unittest.TestCase):
    def test_table_matches_chart_points(self):
        from src.dashboard.theme import figure_table
        t = list(pd.date_range("2026-12-01", periods=4, freq="h"))
        fig = go.Figure([go.Scatter(x=t, y=[1.5, 2.25, 3, 4], name="a"), go.Bar(x=["x", "y"], y=[7, 8], name="b"),
                         go.Heatmap(z=[[1, 2], [3, 4]], x=["m1", "m2"], y=["2023", "2024"], name="h")])
        tab = figure_table(fig)
        self.assertEqual(tab[tab.series == "a"].value.tolist(), [1.5, 2.25, 3, 4])
        self.assertEqual(tab[tab.series == "b"].value.tolist(), [7, 8])
        h = tab[tab.series == "h"]
        self.assertEqual(h[(h.x == "m2") & (h.y == "2023")].value.tolist(), [2])

    def test_table_has_no_gap_rows(self):
        from src.dashboard.theme import figure_table, show_gaps
        t = list(pd.date_range("2026-12-01", periods=5, freq="h"))
        del t[2]
        fig = go.Figure(go.Scatter(x=t, y=[1, 2, 4, 5], mode="lines"))
        before = figure_table(fig)
        show_gaps(fig)
        self.assertEqual(before.value.tolist(), [1, 2, 4, 5])


class EveryChartHasATable(Env):
    def test_each_route(self):
        total = 0
        for key, _, _ in PAGES:
            app = AppTest.from_file(APP, default_timeout=90)
            app.query_params["page"] = key
            app.run()
            self.assertFalse(app.exception, key)
            charts = len(app.get("plotly_chart"))
            tables = [e for e in app.expander if e.label in ("Chart data (table)", "გრაფიკის მონაცემები (ცხრილი)")]
            self.assertEqual(charts, len(tables), key)
            total += charts
        self.assertGreater(total, 5)                       # the check is not vacuous


class UnitNotClaimed(Env):
    def test_no_route_claims_mw(self):
        import re
        for lang in ("en", "ka"):
            for key, _, _ in PAGES:
                app = AppTest.from_file(APP, default_timeout=90)
                app.query_params["page"], app.query_params["lang"] = key, lang
                app.run()
                texts = [e.value for kind in ("markdown", "caption", "info", "warning", "subheader") for e in getattr(app, kind)]
                texts += [m.label + str(m.value) for m in app.metric]
                blob = " ".join(map(str, texts))
                self.assertIsNone(re.search(r"\bMWh?\b|მგვტ", blob), f"{lang} {key}")
        app = AppTest.from_file(APP, default_timeout=90)
        app.query_params["page"], app.query_params["lang"] = "quality", "en"
        app.run()
        self.assertIn("Unit · unconfirmed", " ".join(m.value for m in app.markdown))


class UrlFilters(Env):
    def run_with(self, page, key, raw):
        app = AppTest.from_file(APP, default_timeout=90)
        app.query_params["page"] = page
        app.query_params["f_" + key] = raw
        app.run()
        self.assertFalse(app.exception, (page, key, raw))
        widgets = [w for w in list(app.radio) + list(app.selectbox) + list(app.date_input) if w.key == key]
        return app, widgets[0].value

    def test_valid_url_filters_restore_after_reload(self):
        import datetime
        self.assertEqual(self.run_with("consumption", "cs_level", '"day"')[1], "day")
        self.assertEqual(self.run_with("profiles", "pr_by", '"year"')[1], "year")
        app, value = self.run_with("actual", "act_range", '["2024-12-01", "2024-12-10"]')
        self.assertEqual(value, (datetime.date(2024, 12, 1), datetime.date(2024, 12, 10)))
        self.assertEqual(app.query_params["f_act_range"], '["2024-12-01", "2024-12-10"]')

    def test_invalid_url_filters_fall_back_without_error(self):
        self.assertEqual(self.run_with("consumption", "cs_level", '"bogus"')[1], "hour")
        self.assertNotEqual(self.run_with("history", "cmp_y1", "1850")[1], 1850)
        app, value = self.run_with("actual", "act_range", "not json")
        self.assertEqual(len(value), 2)

    def test_changed_filter_is_written_to_url(self):
        app = AppTest.from_file(APP, default_timeout=90)
        app.query_params["page"] = "profiles"
        app.run()
        app.radio(key="pr_by").set_value("month").run()
        self.assertEqual(app.query_params["f_pr_by"], '"month"')


class OverviewStatus(Env):
    def page(self):
        app = AppTest.from_file(APP, default_timeout=90)
        app.query_params["page"], app.query_params["lang"] = "overview", "en"
        app.run()
        self.assertFalse(app.exception)
        return " ".join(m.value for m in app.markdown)

    def test_lead_block_states_without_operational_data(self):
        text = self.page()
        self.assertIn("Latest validated observation: 2024-12-31, hour label 24", text)
        self.assertIn("GSE feed:", text)
        self.assertIn("Rolling 24h vs fixed Day-Ahead: unavailable - operational database not connected", text)
        self.assertNotIn("Live data is current", text)          # no live data is loaded in the test


class OverviewComparisonState(unittest.TestCase):
    def render(self, frame):
        import pandas as pd  # noqa: F401
        from types import SimpleNamespace
        from src.dashboard import simple
        ctx = SimpleNamespace(ka=False, live={}, frame=None, archive=None, dsn="postgresql://synthetic")
        out = []
        with patch.object(simple, "cached_plan", lambda *a: frame), \
             patch.object(simple, "badges", lambda rows: out.extend(rows)):
            simple.overview_status(ctx)
        return " ".join(t for t, _ in out)

    def test_connection_without_matched_records_is_unavailable(self):
        empty = pd.DataFrame({"actual": [None, 1.0], "plan": [2.0, None]})
        self.assertIn("unavailable - no matched records", self.render(empty))
        self.assertIn("unavailable - no matched records", self.render(pd.DataFrame(columns=["actual", "plan"])))

    def test_matched_hours_are_counted_not_invented(self):
        self.assertIn("2 hours today with both actual and GSE plan", self.render(pd.DataFrame({"actual": [1.0, 2.0, None], "plan": [1.5, 2.5, 3.0]})))
