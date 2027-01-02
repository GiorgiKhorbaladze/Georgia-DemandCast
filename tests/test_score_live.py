from datetime import datetime, timedelta, timezone
from unittest import TestCase
from unittest.mock import Mock

from src.live import TBILISI
from src.live.hourly import expected_slots
from src.score_live import COLUMNS, _match, score

DAY = "2026-10-20"
START = datetime.fromisoformat(DAY).replace(tzinfo=TBILISI)
ISSUE = START - timedelta(hours=13)
NOW = START + timedelta(days=2)


def issued(h=1, stamp=ISSUE):
    return [("ridge", "v1", f"{DAY}/{h}", stamp, "id", 110, "cut", "none")]


def actual(h=1):
    return [("actual", k, datetime.fromisoformat(k).replace(tzinfo=TBILISI) + timedelta(minutes=1), [i + 90])
            for i, k in enumerate(expected_slots(DAY, h, "end"))]


def forecast(stamp=ISSUE):
    return ("forecast", DAY, stamp, list(range(105, 129)))


class Prospective(TestCase):
    def test_just_in_time_and_future_revision(self):
        day = actual() + [forecast(), forecast(ISSUE + timedelta(seconds=1)),
                          ("forecast", DAY, ISSUE - timedelta(minutes=3), [0] * 24)]
        row = _match(issued(), day, NOW, gse_at="issue").iloc[0]
        self.assertEqual((row.actual, row.demandcast, row.gse), (99.5, 110, 105))
        self.assertEqual((row.demandcast_ae, row.gse_ae), (10.5, 5.5))
        self.assertEqual(row.gse_received_utc, ISSUE.astimezone(timezone.utc))

    def test_gse_compared_at_decision_time_by_default(self):
        later = ISSUE + timedelta(hours=5)                              # GSE revision at 16:00 D-1, before 17:00
        too_late = START - timedelta(hours=7) + timedelta(seconds=1)    # 17:00:01 D-1
        day = actual() + [forecast(), ("forecast", DAY, later, list(range(205, 229))),
                          ("forecast", DAY, too_late, [0] * 24)]
        self.assertEqual(_match(issued(), day, NOW).iloc[0].gse, 205)             # GSE's best by the decision
        self.assertEqual(_match(issued(), day, NOW, gse_at="issue").iloc[0].gse, 105)
        with self.assertRaises(ValueError):
            _match(issued(), day, NOW, gse_at="later")

    def test_missing_and_ambiguous(self):
        for rows in [actual()[:-1] + [forecast()], actual() + [forecast(), forecast()],
                     actual() + [forecast(ISSUE + timedelta(seconds=1))],
                     actual() + [forecast(), actual()[0]], actual() + [("forecast", DAY, ISSUE, [0]*23)]]:
            self.assertTrue(_match(issued(), rows, NOW, gse_at="issue").empty)
        # under the default decision-time rule a GSE version issued after ours but by 17:00 counts
        self.assertFalse(_match(issued(), actual() + [forecast(ISSUE + timedelta(seconds=1))], NOW).empty)

    def test_latest_actual_revision_and_midnight(self):
        rows = actual(24) + [forecast(), ("actual", "2026-10-21T00:00", NOW, [129])]
        row = _match(issued(24), rows, NOW).iloc[0]
        self.assertEqual((row.actual, row.gse), (100.5, 128))
        self.assertEqual(row.actual_received_utc, NOW)

    def test_future_target_and_late_issue_rejected(self):
        rows = actual() + [forecast()]
        self.assertTrue(_match(issued(), rows, START).empty)
        for t in [START, START - timedelta(hours=6, minutes=59), START - timedelta(hours=7) + timedelta(microseconds=1),
                  START - timedelta(days=2)]:                                   # 17:01, 17:00:00.000001 D-1: late
            self.assertTrue(_match(issued(stamp=t), rows, NOW).empty)

    def test_decision_time_boundary_inclusive(self):
        rows = actual() + [forecast()]
        for t in [START - timedelta(hours=7), START - timedelta(hours=7, minutes=1)]:   # D-1 17:00 and 16:59
            self.assertFalse(_match(issued(stamp=t), rows, NOW).empty)

    def test_empty(self):
        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        result = score(db)
        self.assertEqual(result.columns.tolist(), COLUMNS)
        self.assertTrue(result.empty)
        db.execute.assert_called_once()
