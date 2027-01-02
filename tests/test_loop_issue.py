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
        return loop_issue.BaselineIssuer(lambda: FakeConn(log), run=run, now=lambda: time.gmtime(next(it) * 3600 + 600)), log   # :10 past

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


class Slots(unittest.TestCase):
    """Attempt slots in Tbilisi time (UTC+4); instants are UTC seconds on a synthetic day."""
    DAY = 1893456000                                            # 2030-01-01 00:00 UTC

    def at(self, tb_h, tb_m):
        return time.gmtime(self.DAY + (tb_h - 4) * 3600 + tb_m * 60)

    def test_waits_for_the_previous_hour_to_complete(self):
        self.assertIsNone(loop_issue.slot(self.at(15, 2)))      # 14-15 hour may still be arriving
        self.assertIsNotNone(loop_issue.slot(self.at(15, 8)))

    def test_delayed_scheduler_still_gets_one_attempt_per_hour(self):
        keys = {loop_issue.slot(self.at(12, m)) for m in (9, 31, 58)}
        self.assertEqual(len(keys), 1)

    def test_reserved_final_attempt_before_1700(self):
        run = []
        polls = [self.at(16, 3), self.at(16, 9), self.at(16, 14), self.at(16, 52), self.at(16, 57), self.at(17, 2)]
        it = iter(polls)
        iss = loop_issue.BaselineIssuer(lambda: FakeConn([]), run=lambda c: run.append(1) or [], now=lambda: next(it))
        got = [iss() for _ in polls]
        # 16:03 waits; 16:09 = hour attempt; 16:14 same hour; 16:52 final; 16:57 final already done; 17:02 waits (<:08)
        self.assertEqual([g is not None for g in got], [False, True, False, True, False, False])
        self.assertEqual(loop_issue.slot(self.at(16, 50))[-1], "final")
        self.assertNotEqual(loop_issue.slot(self.at(17, 0)), loop_issue.slot(self.at(16, 59)))


class Workflow(unittest.TestCase):
    def test_separate_job_and_collector_untouched(self):
        wf = (ROOT / ".github/workflows/gse-loop.yml").read_text()
        self.assertIn("python -m src.live.loop_issue", wf)
        self.assertIn("  issue:", wf)
        self.assertIn("python -m src.live.fastsync --loop-minutes 295 --interval 300 --workdir", wf)
        self.assertNotIn("live_model", (ROOT / "src/live/fastsync.py").read_text())
