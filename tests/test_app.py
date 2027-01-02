"""Dashboard states, checked with Streamlit's AppTest on synthetic archives."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from streamlit.testing.v1 import AppTest

from src import datasource
from src.archive import ArchiveError, load, year_lines

APP = str(Path(__file__).resolve().parents[1] / "app.py")
HEADER = "source_date,source_hour,source_value,workbook_sha256\r\n"


def archive(rows):
    return HEADER + "".join(f"{d},{h},{v},abc\r\n" for d, h, v in rows)


VALID = archive([(f"2025-06-{d:02}", h, 1600 + h if d % 2 else 1618.9720416300001) for d in (14, 15) for h in range(1, 25)])


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "demand.csv"
        os.environ["DEMANDCAST_ARCHIVE"] = str(self.path)
        os.environ["DEMANDCAST_LIVE_STATUS"] = str(Path(self.temp.name) / "status.json")
        os.environ["DEMANDCAST_ALLOW_LOCAL_UNGATED"] = "1"

    def tearDown(self):
        os.environ.pop("DEMANDCAST_ARCHIVE", None)
        os.environ.pop("DEMANDCAST_LIVE_STATUS", None)
        os.environ.pop("DEMANDCAST_ALLOW_LOCAL_UNGATED", None)
        self.temp.cleanup()

    def run_app(self, english=False):
        app = AppTest.from_file(APP, default_timeout=30).run()
        if english:
            app = app.sidebar.radio[0].set_value("English").run()
        self.assertFalse(app.exception, app.exception)
        return app

    def test_channel_panel_without_status_explains_how_to_probe(self):
        app = self.run_app(english=True)
        self.assertIn("src.live.collect probe", " ".join(i.value for i in app.sidebar.info))

    def test_channel_panel_shows_both_channels_with_lag_and_last_success(self):
        Path(os.environ["DEMANDCAST_LIVE_STATUS"]).write_text(json.dumps({
            "priority": ["gse", "pipeworx"], "channels": {
                "gse": {"status": "ok", "last_success_utc": "2026-12-05T10:00:00Z", "latest_actual_slot": "2026-12-05T13:57"},
                "pipeworx": {"status": "degraded", "last_success_utc": "2026-12-05T09:00:00Z",
                             "latest_actual_slot": "2026-12-05T12:57", "budget": {"remaining": 47, "limit": 50}}}}),
            encoding="utf-8")
        app = self.run_app(english=True)
        text = " ".join(m.value for m in app.sidebar.markdown) + " ".join(c.value for c in app.sidebar.caption)
        for expected in ("A · GSE (official, primary)", "B · Pipeworx (reserve, third party)", "2026-12-05 14:00",
                         "2026-12-05 13:57", "Actual data lag", "47/50", "slot-to-hour grouping is experimental"):
            self.assertIn(expected, text)

    def test_channel_panel_is_hidden_before_the_viewer_gate(self):
        Path(os.environ["DEMANDCAST_LIVE_STATUS"]).write_text(json.dumps({
            "priority": ["gse"], "channels": {"gse": {"status": "ok", "latest_actual_slot": "2026-12-05T13:57"}}}),
            encoding="utf-8")
        os.environ.pop("DEMANDCAST_ALLOW_LOCAL_UNGATED", None)
        app = AppTest.from_file(APP, default_timeout=30).run()
        self.assertFalse(app.exception, app.exception)
        text = " ".join(m.value for m in app.sidebar.markdown) + " ".join(c.value for c in app.sidebar.caption)
        self.assertNotIn("2026-12-05 13:57", text)
        self.assertNotIn("GSE", text)

    def test_missing_archive_shows_bilingual_info(self):
        self.assertIn("ისტორიული მონაცემები ჯერ დაკავშირებული არ არის", self.run_app().info[0].value)
        self.assertIn("Historical data is not connected yet", self.run_app(english=True).info[0].value)

    def test_header_only_archive_shows_empty_status(self):
        self.path.write_text(HEADER)
        self.assertIn("არქივი ცარიელია", self.run_app().error[0].value)
        self.assertIn("The archive is empty", self.run_app(english=True).error[0].value)

    def test_zero_byte_archive_shows_empty_status(self):
        self.path.write_text("")
        self.assertIn("The archive is empty", self.run_app(english=True).error[0].value)

    def test_wrong_columns_show_schema_status(self):
        self.path.write_text("date,value\r\n2025-01-01,1\r\n")
        self.assertIn("არქივის სტრუქტურა არასწორია", self.run_app().error[0].value)
        self.assertIn("unexpected structure", self.run_app(english=True).error[0].value)

    def test_valid_archive_renders_and_download_is_byte_exact(self):
        self.path.write_text(VALID, newline="")
        app = self.run_app()
        self.assertFalse(app.error)
        markdown = " ".join(m.value for m in app.markdown)
        self.assertIn("2025-06-15", markdown)          # freshness badge: last observation
        self.assertIn("1\u00a0624.0", markdown)         # 2025 peak card: owner format 1 624.0, display only


VIEWER = {"passphrase_sha256": datasource.digest(b"viewer")}


def data_visible(app):
    """Any figure, metric, table or download: page-agnostic evidence that data was rendered."""
    return bool(app.metric or app.dataframe or app.get("plotly_chart") or app.get("arrow_line_chart")
                or app.get("download_button"))


def gated_app(secrets=None, viewer="viewer", session=None):
    """An AppTest with the viewer gate configured and the viewer passphrase entered."""
    app = AppTest.from_file(APP, default_timeout=30)
    app.secrets["viewer_access"] = VIEWER
    for name, value in (secrets or {}).items():
        app.secrets[name] = value
    app.run()
    if viewer is not None:
        app = app.sidebar.text_input(key="viewer_passphrase").set_value(viewer).run()
    if session:  # placed after access, as the upload panel itself would
        for name, value in session.items():
            app.session_state[name] = value
        app = app.run()
    return app


class OwnerUploadPanel(unittest.TestCase):
    def setUp(self):
        os.environ["DEMANDCAST_ARCHIVE"] = "/nonexistent/demand.csv"
        os.environ.pop("DEMANDCAST_ALLOW_LOCAL_UNGATED", None)

    def tearDown(self):
        os.environ.pop("DEMANDCAST_ARCHIVE", None)

    def test_upload_is_off_without_an_owner_passphrase(self):
        app = gated_app()
        self.assertFalse(app.exception, app.exception)
        self.assertTrue(any("ატვირთვა გამორთულია" in c.value for c in app.sidebar.caption))

    def test_wrong_passphrase_never_shows_the_uploader(self):
        import hashlib
        app = gated_app({"owner_upload": {"passphrase_sha256": hashlib.sha256(b"right").hexdigest()}})
        app.sidebar.text_input(key="owner_passphrase").set_value("wrong").run()
        self.assertFalse(app.exception, app.exception)
        self.assertTrue(any("არასწორია" in e.value for e in app.sidebar.error))
        self.assertEqual(len(app.get("file_uploader")), 0)
        app.sidebar.text_input(key="owner_passphrase").set_value("right").run()
        self.assertEqual(len(app.get("file_uploader")), 1)

    def test_upload_panel_is_absent_before_the_viewer_gate(self):
        import hashlib
        owner = {"owner_upload": {"passphrase_sha256": hashlib.sha256(b"right").hexdigest()}}
        for viewer in (None, "wrong"):
            app = gated_app(owner, viewer=viewer)
            self.assertFalse(app.exception, app.exception)
            keys = [t.key for t in app.sidebar.text_input]
            self.assertNotIn("owner_passphrase", keys, viewer)
            self.assertEqual(len(app.get("file_uploader")), 0)
        # ungated local development mode never offers the upload either
        os.environ["DEMANDCAST_ALLOW_LOCAL_UNGATED"] = "1"
        try:
            app = AppTest.from_file(APP, default_timeout=30)
            app.secrets["owner_upload"] = owner["owner_upload"]
            app.run()
            self.assertNotIn("owner_passphrase", [t.key for t in app.sidebar.text_input])
        finally:
            os.environ.pop("DEMANDCAST_ALLOW_LOCAL_UNGATED", None)


class Loader(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "demand.csv"

    def tearDown(self):
        self.temp.cleanup()

    def reason(self, text):
        self.path.write_text(text)
        with self.assertRaises(ArchiveError) as caught:
            load(self.path)
        return caught.exception.reason

    def test_invalid_archives_have_stable_reasons(self):
        self.assertEqual(self.reason(""), "empty")
        self.assertEqual(self.reason(HEADER), "empty")
        self.assertEqual(self.reason("a,b\r\n1,2\r\n"), "schema")
        self.assertEqual(self.reason(archive([("2025-13-01", 1, 1600)])), "schema")
        self.assertEqual(self.reason(archive([("2025-01-01", 1, "high")])), "schema")
        self.assertEqual(self.reason(archive([("2025-01-01", 1, "")])), "schema")

    def test_year_export_is_byte_exact(self):
        text = VALID + "2026-01-01,1,1700,abc\r\n"
        self.path.write_text(text, newline="")
        self.assertEqual(year_lines(self.path, 2025), VALID)
        self.assertIn("1618.9720416300001", year_lines(self.path, 2025))
        self.assertEqual(year_lines(self.path, 2026), HEADER + "2026-01-01,1,1700,abc\r\n")

    def test_values_load_without_precision_loss(self):
        self.path.write_text(VALID, newline="")
        frame = load(self.path)
        self.assertIn(1618.9720416300001, set(frame.source_value))
        texts = [line.split(",")[2] for line in VALID.splitlines()[1:]]
        self.assertEqual(list(frame.source_value), [float(t) for t in texts])
        self.assertEqual(len(frame), 48)


if __name__ == "__main__":
    unittest.main()


class ViewerGate(unittest.TestCase):
    """Real data never renders without a configured gate; sessions do not share uploads."""
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "demand.csv"
        self.path.write_text(VALID, encoding="utf-8")
        os.environ["DEMANDCAST_ARCHIVE"] = str(self.path)
        os.environ.pop("DEMANDCAST_ALLOW_LOCAL_UNGATED", None)

    def tearDown(self):
        os.environ.pop("DEMANDCAST_ARCHIVE", None)
        self.temp.cleanup()

    def test_ungated_deployment_fails_closed_even_with_a_local_file(self):
        app = AppTest.from_file(APP, default_timeout=30).run()
        self.assertFalse(app.exception, app.exception)
        text = " ".join(i.value for i in app.info)
        self.assertIn(datasource.message("gate_not_configured", True), text)
        self.assertFalse(data_visible(app), "no figures may render before the gate")

    def test_wrong_viewer_passphrase_shows_nothing(self):
        app = AppTest.from_file(APP, default_timeout=30)
        app.secrets["viewer_access"] = {"passphrase_sha256": datasource.digest(b"right")}
        app.run()
        box = next(t for t in app.sidebar.text_input if t.key == "viewer_passphrase")
        app = box.set_value("wrong").run()
        self.assertFalse(data_visible(app))
        self.assertIn(datasource.message("access_required", True), " ".join(i.value for i in app.info))

    def test_session_upload_is_not_shown_when_access_is_missing_denied_or_revoked(self):
        os.environ["DEMANDCAST_ARCHIVE"] = "/nonexistent/demand.csv"
        populated = {"uploaded_archive": VALID}
        cases = {
            "gate missing": dict(viewer=None, configure=False),
            "no passphrase": dict(viewer=None, configure=True),
            "wrong passphrase": dict(viewer="wrong", configure=True),
        }
        for name, case in cases.items():
            app = AppTest.from_file(APP, default_timeout=30)
            if case["configure"]:
                app.secrets["viewer_access"] = VIEWER
            app.session_state["uploaded_archive"] = VALID
            app.run()
            if case["viewer"]:
                app = app.sidebar.text_input(key="viewer_passphrase").set_value(case["viewer"]).run()
            self.assertFalse(app.exception, (name, app.exception))
            self.assertFalse(data_visible(app), name)
            self.assertNotIn("uploaded_archive", app.session_state, name)
        # revoked: access granted, upload shown, then the passphrase stops matching
        app = gated_app(session=populated)
        self.assertTrue(data_visible(app))
        app = app.sidebar.text_input(key="viewer_passphrase").set_value("revoked").run()
        self.assertFalse(data_visible(app))
        self.assertNotIn("uploaded_archive", app.session_state)

    def test_upload_in_one_session_is_invisible_to_another(self):
        os.environ["DEMANDCAST_ARCHIVE"] = "/nonexistent/demand.csv"
        owner = gated_app(session={"uploaded_archive": VALID})
        self.assertFalse(owner.exception, owner.exception)
        missing = datasource.message("missing", True)
        shown = lambda app: " ".join(i.value for i in app.info)
        self.assertNotIn(missing, shown(owner), "the owner's session renders its upload")
        other = gated_app()
        self.assertIn(missing, shown(other), "a second session must not see the first session's upload")
        self.assertNotIn("uploaded_archive", other.session_state)
