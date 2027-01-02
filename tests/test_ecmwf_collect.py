"""PR B: scheduled ECMWF collection. Synthetic HTTP only; PostgreSQL parts need DEMANDCAST_TEST_PG_DSN."""
import io
import json
import os
import unittest
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

from src.weather import ecmwf, ecmwf_collect
from tests.test_ecmwf_store import snapshot

DSN = os.environ.get("DEMANDCAST_TEST_PG_DSN")
ROOT = Path(__file__).resolve().parents[1]
RUN = 1798696800                                   # 2026-12-31 06:00 UTC


class FakeOpenMeteo:
    """meta -> forecast -> meta, like ecmwf.snapshot(); `fail` maps call number -> HTTP code."""
    def __init__(self, fail=None, retry_after="5", run_after=RUN):
        self.calls, self.fail, self.retry_after, self.run_after = [], fail or {}, retry_after, run_after
        self.data = snapshot(hours=168)["data"]

    def __call__(self, req, timeout=None):
        self.calls.append(req.full_url)
        n = len(self.calls)
        if n in self.fail:
            h = Message()
            if self.retry_after is not None:
                h["Retry-After"] = self.retry_after
            raise HTTPError(req.full_url, self.fail[n], "err", h, None)
        if "meta.json" in req.full_url:
            meta_calls = sum("meta.json" in u for u in self.calls)
            return io.BytesIO(json.dumps({"last_run_initialisation_time": RUN if meta_calls == 1 else self.run_after}).encode())
        return io.BytesIO(json.dumps(self.data).encode())


class Pacing(unittest.TestCase):
    def test_requests_spaced_and_429_retried_once_with_retry_after(self):
        waits, http = [], FakeOpenMeteo(fail={2: 429})
        s = ecmwf_collect.collect(_NoStore(), http, waits.append)
        self.assertEqual(s["status"], "stored")
        self.assertEqual(waits, [ecmwf_collect.PAUSE, 5.0, ecmwf_collect.PAUSE])  # pause, Retry-After, pause
        self.assertEqual(len(http.calls), 4)

    def test_second_429_stops_and_stores_nothing(self):
        store = _NoStore()
        s = ecmwf_collect.collect(store, FakeOpenMeteo(fail={2: 429, 3: 429}, retry_after="999"), lambda w: None)
        self.assertEqual(s["status"], "rate_limited")
        self.assertEqual(store.stored, [])

    def test_retry_after_capped_and_defaulted(self):
        waits = []
        ecmwf_collect.collect(_NoStore(), FakeOpenMeteo(fail={1: 429}, retry_after="999"), waits.append)
        self.assertIn(ecmwf_collect.MAX_WAIT, waits)
        waits = []
        ecmwf_collect.collect(_NoStore(), FakeOpenMeteo(fail={1: 429}, retry_after=None), waits.append)
        self.assertIn(ecmwf_collect.RETRY_WAIT, waits)

    def test_other_errors_store_nothing(self):
        store = _NoStore()
        self.assertEqual(ecmwf_collect.collect(store, FakeOpenMeteo(fail={2: 500}), lambda w: None)["status"], "error")
        bad = FakeOpenMeteo(); bad.data = bad.data[:3]                       # incomplete payload
        self.assertEqual(ecmwf_collect.collect(store, bad, lambda w: None)["status"], "error")
        self.assertEqual(store.stored, [])

    def test_run_change_during_request_kept_as_uncertain(self):
        store = _NoStore()
        s = ecmwf_collect.collect(store, FakeOpenMeteo(run_after=RUN + 21600), lambda w: None)
        self.assertTrue(s["issued_uncertain"])
        self.assertEqual(s["issued_utc"], "2026-12-31T06:00:00+00:00")

    def test_report_has_lineage_and_licence(self):
        s = ecmwf_collect.collect(_NoStore(), FakeOpenMeteo(), lambda w: None)
        t = ecmwf_collect.text(s, [])
        self.assertIn("issued 2026-12-31T06:00:00+00:00", t)
        self.assertIn("received", t)
        self.assertIn("CC BY 4.0", t)
        self.assertIn("none stored", t)

    def test_exit_codes(self):
        class C:
            def close(self): pass
        for status, code in (("stored", 0), ("already_stored", 0), ("rate_limited", 4), ("error", 1)):
            with unittest.mock.patch.object(ecmwf_collect, "collect", return_value={"status": status}), \
                    unittest.mock.patch.object(ecmwf_collect, "coverage", return_value=[]):
                self.assertEqual(ecmwf_collect.main(["collect"], connect=C), code)


class _NoStore:
    """Stands in for a connection: records what would be stored (store() itself is tested in PR A)."""
    def __init__(self):
        self.stored = []

    def execute(self, sql, params=None):
        self.stored.append(params)
        return type("R", (), {"rowcount": 1})()

    def commit(self): pass
    def rollback(self): pass


class Isolation(unittest.TestCase):
    def test_only_the_gated_workflow_runs_the_collector(self):
        users = [p for p in list((ROOT / "src").rglob("*.py")) + list((ROOT / ".github/workflows").glob("*.yml"))
                 if "ecmwf_collect" in p.read_text().replace("tests.test_ecmwf_collect", "")
                 and p.name != "ecmwf_collect.py"]
        self.assertEqual([p.name for p in users], ["ecmwf-collect.yml"])
        for p in (ROOT / "src").rglob("*.py"):                  # no model or app reads the vintage table
            if p.name not in ("ecmwf_collect.py", "ecmwf_store.py", "wx_da.py"):
                self.assertNotIn("ecmwf_vintages", p.read_text(), str(p))


class Workflow(unittest.TestCase):
    def test_gated_scheduled_and_dispatchable(self):
        text = (ROOT / ".github/workflows/ecmwf-collect.yml").read_text()
        self.assertIn("if: vars.ECMWF_COLLECT_APPROVED == 'true'", text)
        self.assertIn("workflow_dispatch:", text)
        self.assertIn('cron: "41 2,8,14,20 * * *"', text)                     # 4 runs a day
        self.assertIn("secrets.DEMANDCAST_PG_DSN", text)
        self.assertNotIn("echo \"$DEMANDCAST_PG_DSN", text)
        self.assertIn('if [ "$rc" -eq 4 ]', text)
        self.assertIn('exit "$rc"', text)
        self.assertIn("CC BY 4.0", text)
        self.assertNotIn("weather_snapshots", text + (ROOT / "src/weather/ecmwf_collect.py").read_text())


@unittest.skipUnless(DSN, "DEMANDCAST_TEST_PG_DSN not set")
class Database(unittest.TestCase):
    def setUp(self):
        from src import pgstore
        self.pg = pgstore
        conn = pgstore.connect(DSN)
        conn.execute("DROP SCHEMA IF EXISTS demandcast CASCADE")
        conn.commit()
        pgstore.apply_schema(conn, [ROOT / "db" / n for n in ("001_schema.sql", "002_supabase.sql", "007_ecmwf_vintages.sql")])
        conn.close()

    def ingest(self):
        c = self.pg.connect(DSN)
        c.execute("SET ROLE demandcast_ingest")
        c.commit()
        return c

    def test_collect_twice_stores_once_and_reports_coverage(self):
        c = self.ingest()
        try:
            a = ecmwf_collect.collect(c, FakeOpenMeteo(), lambda w: None)
            b = ecmwf_collect.collect(c, FakeOpenMeteo(), lambda w: None)
            rows = ecmwf_collect.coverage(c, days=36500)
        finally:
            c.close()
        self.assertEqual((a["status"], b["status"]), ("stored", "already_stored"))
        self.assertEqual(sum(r[1] for r in rows), 1)
        t = ecmwf_collect.text(b, rows)
        self.assertIn("| 1 | 1 | 0 |", t)

    def test_without_db_007_fails_closed_and_stores_nothing(self):
        c = self.pg.connect(DSN)
        c.execute("DROP TABLE demandcast.ecmwf_vintages CASCADE")
        c.commit()
        c.close()
        c = self.ingest()
        try:
            s = ecmwf_collect.collect(c, FakeOpenMeteo(), lambda w: None)
            self.assertEqual(ecmwf_collect.coverage(c), [])
        finally:
            c.close()
        self.assertEqual(s["status"], "error")
        self.assertIn("apply db/007", s["detail"])

    def test_rate_limited_run_leaves_no_row(self):
        c = self.ingest()
        try:
            s = ecmwf_collect.collect(c, FakeOpenMeteo(fail={2: 429, 3: 429}), lambda w: None)
            rows = ecmwf_collect.coverage(c, days=36500)
        finally:
            c.close()
        self.assertEqual(s["status"], "rate_limited")
        self.assertEqual(rows, [])


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
