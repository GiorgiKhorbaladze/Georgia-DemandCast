"""loop_issue: hourly baseline issuance beside the collector (synthetic, no network)."""
import time
import unittest
from pathlib import Path

from src.live import loop_issue

ROOT = Path(__file__).resolve().parents[1]


class FakeConn:
    def __init__(self, log):
        self.log = log

    def commit(self):
        self.log.append("commit")

    def close(self):
        self.log.append("close")


class Issuer(unittest.TestCase):
    def make(self, hours, run):
        it, log = iter(hours), []
        return loop_issue.BaselineIssuer(lambda: FakeConn(log), run=run, now=lambda: time.gmtime(next(it) * 3600)), log

    def test_once_per_hour(self):
        calls = []
        iss, log = self.make([10, 10, 10, 11], lambda c: calls.append(1) or ["a", "b"])
        self.assertEqual([iss() for _ in range(4)], [{"issued": 2}, None, None, {"issued": 2}])
        self.assertEqual(len(calls), 2)
        self.assertEqual(log, ["commit", "close"] * 2)

    def test_failure_reported_by_type_only_and_retried_next_hour(self):
        def boom(c):
            raise RuntimeError("postgresql://user:pw@host")
        iss, log = self.make([5, 5, 6], boom)
        self.assertEqual(iss(), {"issue_error": "RuntimeError"})
        self.assertIsNone(iss())
        self.assertEqual(iss(), {"issue_error": "RuntimeError"})
        self.assertEqual(log, ["close", "close"])              # never committed

    def test_loop_checks_every_interval(self):
        iss, _ = self.make([1, 1, 2, 2], lambda c: [])
        t = [0.0]
        out = loop_issue.loop(0.25, 5, iss, sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertEqual(out, [{"issued": 0}, {"issued": 0}])


class Workflow(unittest.TestCase):
    def test_separate_job_and_collector_untouched(self):
        wf = (ROOT / ".github/workflows/gse-loop.yml").read_text()
        self.assertIn("python -m src.live.loop_issue", wf)
        self.assertIn("  issue:", wf)
        self.assertIn("python -m src.live.fastsync --loop-minutes 295 --interval 300 --workdir", wf)
        self.assertNotIn("live_model", (ROOT / "src/live/fastsync.py").read_text())
