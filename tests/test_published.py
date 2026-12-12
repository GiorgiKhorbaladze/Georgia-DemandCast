import unittest
from unittest.mock import patch
from src import published
from tests.test_public import public_app, text_of
from src.dashboard.pages import PAGES


class Published(unittest.TestCase):
    def test_public_grid(self):
        a = published.archive()
        self.assertEqual(a.origin, "published")
        self.assertEqual(len(a.frame), 52080)
        self.assertTrue(a.frame.workbook_sha256.isna().all())
        self.assertEqual(a.frame.groupby("source_date").source_hour.nunique().min(), 24)
        self.assertEqual(str(a.frame.source_date.max().date()), "2026-12-10")
        with self.assertRaises(ValueError):
            published._read("invalid")

    @patch("src.published.direct_feeds", return_value=(
        {"direct": True, "state": "empty", "hours": []},
        {"direct": True, "state": "empty", "days": []}))
    def test_public_pages_without_network(self, feeds):
        for english in (False, True):
            app = public_app(english=english)
            for key, _, _ in PAGES:
                app = app.sidebar.radio(key="page").set_value(key).run()
                self.assertFalse(app.exception, key)
                self.assertNotIn("SYNTHETIC" if english else "სინთეზური", text_of(app))
                self.assertIn("2026-12-10", text_of(app))
                self.assertFalse(app.get("file_uploader"))
        self.assertTrue(feeds.called)
