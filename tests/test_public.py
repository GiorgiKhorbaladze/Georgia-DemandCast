"""Release v1: anonymous read-only public projection and protected owner paths (synthetic data only)."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from streamlit.testing.v1 import AppTest

from src import datasource, public
from src.dashboard.pages import PAGES
from tests.test_app import APP, VIEWER, data_visible
from tests.test_live_dashboard import MARKER, fill

OWNER = {"passphrase_sha256": datasource.digest(b"owner")}
REAL = "\n".join(["source_date,source_hour,source_value,workbook_sha256"] +
                 [f"2026-10-{d:02},{h},{7777.5 + h},{'a' * 64}" for d in (20, 21) for h in range(1, 25)]) + "\n"


def public_app(extra=None, passphrase=None, english=False):
    app = AppTest.from_file(APP, default_timeout=60)
    app.secrets["viewer_access"] = VIEWER
    app.secrets["public"] = {"enabled": True}
    for name, value in (extra or {}).items():
        app.secrets[name] = value
    app.run()
    if english:
        app = app.sidebar.radio[0].set_value("English").run()
    if passphrase is not None:
        app = app.sidebar.text_input(key="viewer_passphrase").set_value(passphrase).run()
    return app


def text_of(app):
    parts = [str(e.value) for kind in ("markdown", "caption", "warning", "info") for e in app.get(kind)]
    return " ".join(parts)


class Manifest(unittest.TestCase):
    def write(self, entries):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "m.json"
        path.write_text(json.dumps({"version": 1, "datasets": entries}))
        return path

    def test_shipped_manifest_approves_only_the_synthetic_demo(self):
        names = public.manifest()["datasets"]
        self.assertEqual([n for n in names if public.approved(n, sha256="x")], ["synthetic_demo"])

    def test_file_needs_approver_date_and_exact_sha(self):
        ok = {"status": "approved", "kind": "file", "sha256": "abc", "approved_by": "owner", "approved_on": "2026-12-12"}
        path = self.write({"f": ok, "nodate": dict(ok, approved_on=None), "pending": dict(ok, status="pending")})
        self.assertTrue(public.approved("f", "abc", path))
        self.assertFalse(public.approved("f", "abd", path))
        self.assertFalse(public.approved("nodate", "abc", path))
        self.assertFalse(public.approved("pending", "abc", path))
        self.assertFalse(public.approved("absent", "abc", path))

    def test_synthetic_archive_is_marked_and_complete(self):
        archive = datasource.from_text(public.synthetic_text(), "synthetic", "demo")
        self.assertEqual(len(archive.frame), 52080)
        self.assertEqual(set(archive.frame.workbook_sha256), {"SYNTHETIC"})


class PublicSite(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        db = Path(self.temp.name) / "live.sqlite"
        from datetime import datetime, timedelta
        from tests.test_live_dashboard import TBILISI
        now = datetime.now(TBILISI).replace(second=0, microsecond=0)
        fill(db, now - timedelta(minutes=now.minute % 3) - timedelta(hours=2), 40)
        self.env = mock.patch.dict(os.environ, {"DEMANDCAST_LIVE_DB": str(db),
                                                "DEMANDCAST_LIVE_STATUS": str(Path(self.temp.name) / "none.json"),
                                                "DEMANDCAST_ARCHIVE": "/nonexistent"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def test_every_page_in_both_languages_is_readable_anonymously(self):
        for english in (False, True):
            app = public_app(english=english)
            for key, _, _ in PAGES:
                app = app.sidebar.radio(key="page").set_value(key).run()
                self.assertFalse(app.exception, (english, key))
            app = app.sidebar.radio(key="page").set_value("overview").run()
            self.assertTrue(data_visible(app))
            self.assertIn("SYNTHETIC" if english else "სინთეზური", text_of(app))
            self.assertIn("build", text_of(app))

    def test_anonymous_visitor_gets_no_owner_paths_and_no_unapproved_live_data(self):
        app = public_app({"owner_upload": OWNER})
        self.assertEqual(len(app.get("file_uploader")), 0)
        self.assertNotIn("owner_passphrase", [w.key for w in app.get("text_input")])
        app = app.sidebar.radio(key="page").set_value("actual").run()
        for df in app.dataframe:
            self.assertNotIn(MARKER, df.value.to_numpy().ravel().tolist())
        self.assertIn("inactive" if False else "არააქტიური", text_of(app))

    def test_anonymous_visitor_cannot_keep_an_owner_session_archive(self):
        app = public_app()
        app.session_state["uploaded_archive"] = REAL
        app = app.run()
        self.assertNotIn("uploaded_archive", app.session_state)
        self.assertNotIn("7778.5", text_of(app))

    def test_wrong_passphrase_stays_public_and_owner_sign_in_opens_owner_paths(self):
        wrong = public_app({"owner_upload": OWNER}, passphrase="nope")
        self.assertEqual(len(wrong.get("file_uploader")), 0)
        owner = public_app({"owner_upload": OWNER}, passphrase="viewer")
        self.assertIn("owner_passphrase", [w.key for w in owner.get("text_input")])

    def test_postgres_archive_needs_manifest_approval_too(self):
        real = datasource.from_text(REAL, "postgres", "PostgreSQL (historical, published)")
        pg = {"postgres": {"dsn_readonly": "postgresql://demandcast_app@x.invalid/db"}}
        with mock.patch("src.ui_data._cached_resolve", return_value=(real, [])) as resolve:
            app = public_app(pg)
            self.assertIn("სინთეზური", text_of(app))
            self.assertNotIn("7,778", text_of(app))
            self.assertEqual(dict(resolve.call_args.args[2])["dsn_readonly"], pg["postgres"]["dsn_readonly"])
            folder = TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            manifest = public.manifest()
            manifest["datasets"]["historical_archive"].update(status="approved", sha256=real.sha256,
                                                              approved_by="owner", approved_on="2026-12-12")
            path = Path(folder.name) / "m.json"
            path.write_text(json.dumps(manifest))
            with mock.patch.object(public, "MANIFEST", path):
                approved = public_app(pg)
                self.assertIn("PostgreSQL", text_of(approved))
                self.assertNotIn("x.invalid", text_of(approved))

    def test_unapproved_private_archive_is_never_shown_publicly(self):
        real = datasource.from_text(REAL, "private_store", "store")
        store = {"private_store": {"kind": "https", "url": "https://x.invalid/demand.csv"}}
        with mock.patch("src.ui_data._cached_resolve", return_value=(real, [])):
            app = public_app(store)
            self.assertIn("სინთეზური", text_of(app))
            self.assertNotIn("7,778", text_of(app))
            folder = TemporaryDirectory()
            self.addCleanup(folder.cleanup)
            manifest = public.manifest()
            manifest["datasets"]["historical_archive"].update(status="approved", sha256=real.sha256,
                                                              approved_by="owner", approved_on="2026-12-12")
            path = Path(folder.name) / "m.json"
            path.write_text(json.dumps(manifest))
            with mock.patch.object(public, "MANIFEST", path):
                approved = public_app(store)
                self.assertNotIn("სინთეზური სადემონსტრაციო", text_of(approved))
                self.assertIn(real.sha256[:12], text_of(approved))


class DayAheadPostgres(unittest.TestCase):
    def test_reads_forecast_rows_from_public_live(self):
        from datetime import datetime, timezone
        from src.live import dashboard_feed

        class Conn:
            sql = None

            def execute(self, sql):
                Conn.sql = sql
                return self

            def fetchall(self):
                content = {"rows": {dashboard_feed.DA_ROW: [1000.5] * 24}, "daily": {dashboard_feed.DA_ROW: 24.012}}
                return [("2026-12-13", "gse", json.dumps(content), datetime(2026, 12, 12, 9, tzinfo=timezone.utc), None)]

            def close(self):
                pass

        out = dashboard_feed.load_day_ahead_postgres("postgresql://demandcast_app@x/db", datetime(2026, 12, 12, 10, tzinfo=timezone.utc),
                                                     connect=lambda dsn: Conn())
        self.assertIn("kind = 'forecast'", Conn.sql)
        self.assertEqual(out["state"], "ok")
        self.assertEqual(out["days"][0]["values"][0], 1000.5)
        self.assertEqual(out["days"][0]["received_utc"], "2026-12-12T09:00:00Z")

    def test_unreachable_never_echoes_dsn(self):
        from src.live import dashboard_feed

        def boom(dsn):
            raise RuntimeError("refused")
        out = dashboard_feed.load_day_ahead_postgres("postgresql://u:topsecret@x/db", connect=boom)
        self.assertEqual(out["state"], "unreadable")
        self.assertNotIn("topsecret", repr(out))
