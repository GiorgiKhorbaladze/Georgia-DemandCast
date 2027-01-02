"""Chunked Open-Meteo fetch: per-year requests, reuse of covering cache, spacing, missing left NaN."""
import json
import tempfile
import unittest
from pathlib import Path

from src.weather import openmeteo as O


def fake_payload(a, b, lead):
    import datetime as dt
    a, b = dt.date.fromisoformat(str(a)), dt.date.fromisoformat(str(b))
    n = ((b - a).days + 1) * 24
    t = [(dt.datetime.combine(a, dt.time()) + dt.timedelta(hours=k)).strftime("%Y-%m-%dT%H:%M") for k in range(n)]
    return {"hourly": {"time": t, f"temperature_2m_previous_day{lead}": [1.0] * n,
                       f"relative_humidity_2m_previous_day{lead}": [50.0] * n}}


class Chunks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = Path(self.tmp.name)
        self.urls, self.sleeps = [], []

    def tearDown(self):
        self.tmp.cleanup()

    def opener(self, fail_years=()):
        from urllib.parse import parse_qs, urlparse

        class Resp:
            def __init__(s, body):
                s.body = body

            def __enter__(s):
                return s

            def __exit__(s, *a):
                return False

            def read(s):
                return s.body

        def open_(req, timeout=60):
            q = parse_qs(urlparse(req.full_url).query)
            self.urls.append((q["start_date"][0], q["end_date"][0]))
            if q["start_date"][0][:4] in fail_years:
                raise OSError("HTTP 400")
            return Resp(json.dumps(fake_payload(q["start_date"][0], q["end_date"][0], 2)).encode())
        return open_

    def run_(self, start, end, **kw):
        return O.fetch_chunked("tbilisi", start, end, "previous_runs", lead_days=2, cache=self.cache,
                               opener=self.opener(**kw), retries=1, sleep=self.sleeps.append)

    def test_per_year_requests_spaced_and_cached(self):
        s, failed = self.run_("2025-12-30", "2026-01-02")
        self.assertEqual(self.urls, [("2025-12-30", "2025-12-31"), ("2026-01-01", "2026-01-02")])
        self.assertEqual(self.sleeps, [O.PAUSE])
        self.assertEqual(failed, [])
        self.assertEqual(len(s["time"]), 4 * 24)
        self.urls.clear()
        self.run_("2025-12-30", "2026-01-02")
        self.assertEqual(self.urls, [])                                  # both chunks from cache

    def test_existing_multi_year_cache_is_sliced_not_refetched(self):
        self.run_("2021-01-01", "2021-12-31")
        path = O._cache_path(self.cache, "tbilisi", "2021-01-01", "2021-12-31", "previous_runs", O.VARIABLES, 2)
        big = O._cache_path(self.cache, "tbilisi", "2020-06-01", "2022-12-31", "previous_runs", O.VARIABLES, 2)
        big.write_text(json.dumps(fake_payload("2020-06-01", "2022-12-31", 2)))
        path.unlink()
        self.urls.clear()
        s, _ = self.run_("2021-03-01", "2022-01-31")
        self.assertEqual(self.urls, [])
        self.assertEqual(s["time"][0], "2021-03-01T00:00")
        self.assertEqual(len(s["time"]), (306 + 31) * 24)

    def test_failed_chunk_left_missing_not_filled(self):
        s, failed = self.run_("2025-12-31", "2026-01-01", fail_years=("2026",))
        self.assertEqual([f[:2] for f in failed], [("2026-01-01", "2026-01-01")])
        self.assertEqual(s["temperature_2m"][:24], [1.0] * 24)
        self.assertEqual(s["temperature_2m"][24:], [None] * 24)
        self.assertFalse(O._cache_path(self.cache, "tbilisi", "2026-01-01", "2026-01-01", "previous_runs",
                                       O.VARIABLES, 2).exists())          # a failure is never cached


class Threads(unittest.TestCase):
    def test_bounded(self):
        from src.forecast import models
        self.assertGreaterEqual(models.THREADS, 1)
        self.assertLessEqual(models.THREADS, 4)
