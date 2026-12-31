"""Public UI never presents the Pipeworx relay (rights not cleared); the owner view keeps it."""
import unittest
from unittest import mock

from src.live import status_view

STATUS = {"updated_utc": "2026-12-31T05:00:00Z", "priority": ["gse", "pipeworx"],
          "channels": {"gse": {"last_success_utc": "2026-12-31T05:00:00Z", "latest_actual_slot": "2026-12-31T08:57"},
                       "pipeworx": {"last_success_utc": "2026-12-31T04:00:00Z", "latest_actual_slot": "2026-12-31T07:57"}}}


class StatusPanel(unittest.TestCase):
    def shown(self, public):
        st = mock.MagicMock()
        with mock.patch.object(status_view, "load_status", return_value=STATUS):
            status_view.render(st, "x", False, public=public)
        return " ".join(str(c) for c in st.markdown.call_args_list)

    def test_public_panel_omits_relay(self):
        text = self.shown(True)
        self.assertIn("GSE", text)
        self.assertNotIn("Pipeworx", text)

    def test_owner_panel_keeps_relay(self):
        self.assertIn("Pipeworx", self.shown(False))


class Views(unittest.TestCase):
    def test_relation_names_fixed(self):
        from src.live.dashboard_feed import VIEWS
        self.assertEqual(VIEWS, {"public": "demandcast.public_live", "owner": "demandcast.owner_live"})

    def test_unknown_view_rejected(self):
        from src.live import dashboard_feed
        out = dashboard_feed.load_postgres("dsn", connect=lambda d: mock.MagicMock(), view="x; DROP")
        self.assertEqual(out["state"], "unreadable")               # KeyError, no SQL built from input

    def test_canonical_schema_and_migration_filter_relay(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        for f in ("db/001_schema.sql", "db/006_public_live_gse_only.sql"):
            sql = (root / f).read_text()
            body = sql[sql.index("VIEW public_live"):].split(";")[0]
            self.assertIn("l.channel = 'gse'", body, f)
        mig = (root / "db/006_public_live_gse_only.sql").read_text()
        self.assertIn("REVOKE ALL ON owner_live FROM PUBLIC, demandcast_reader", mig)


if __name__ == "__main__":
    unittest.main()
