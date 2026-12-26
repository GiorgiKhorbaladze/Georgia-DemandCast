"""Day-ahead study on synthetic records only: same hours, same cutoff, no leakage."""
import math
import unittest
from datetime import datetime, timedelta, timezone

from src import research_da as rd
from src.compare_live import days_between
from src.live import TBILISI

SLOT = timedelta(minutes=3)
START = datetime(2026, 11, 20)
END = datetime(2026, 12, 23)


def value(t):
    return 1500 + 300 * math.sin(2 * math.pi * (t.hour - 6) / 24)


def records(until=END):
    out, t = [], START + SLOT
    while t <= until:
        out.append(("actual", t.strftime("%Y-%m-%dT%H:%M"), (t + timedelta(minutes=2)).replace(tzinfo=TBILISI), [value(t - SLOT)]))
        t += SLOT
    return out


def plan(day, received_local, level):
    return ("forecast", day, received_local.replace(tzinfo=TBILISI), [level] * 24)


def snapshot(received_local, temp):
    t0 = received_local.replace(minute=0, second=0, microsecond=0)
    times = [(t0 + timedelta(hours=i)).isoformat(timespec="minutes") for i in range(48)]
    rows = [{"hourly": {"time": times, "temperature_2m": [temp] * 48}} for _ in range(3)]
    return received_local.replace(tzinfo=TBILISI), {"data": rows}


class DayAhead(unittest.TestCase):
    # Fixtures below were built around a 10:30 cutoff; the logic under test is cutoff-agnostic.
    def setUp(self):
        from unittest.mock import patch
        self._cut = patch.object(rd, "ISSUE_LOCAL", (10, 30))
        self._cut.start()
        self.addCleanup(self._cut.stop)
        self.recs = records()
        self.days = days_between(START.date(), END.date())
        self.now = END.replace(tzinfo=TBILISI).astimezone(timezone.utc)

    def test_issue_time_is_previous_morning(self):
        self.assertEqual(rd.issue_time("2026-12-20").astimezone(TBILISI).replace(tzinfo=None),
                         datetime(2026, 12, 19, 10, 30))

    def test_gse_plan_same_cutoff_ignores_later_versions(self):
        recs = self.recs + [plan("2026-12-20", datetime(2026, 12, 19, 9), 1000.0),
                            plan("2026-12-20", datetime(2026, 12, 19, 15), 2000.0)]
        f = rd.study(recs, [], ["2026-12-20"], self.days, self.now)
        self.assertEqual(set(f.gse_same), {1000.0})
        self.assertEqual(set(f.gse_final), {2000.0})

    def test_no_same_cutoff_plan_is_missing(self):
        recs = self.recs + [plan("2026-12-20", datetime(2026, 12, 19, 15), 2000.0)]
        f = rd.study(recs, [], ["2026-12-20"], self.days, self.now)
        self.assertTrue(f.gse_same.isna().all())

    def test_candidates_do_not_see_actuals_after_the_issue(self):
        base = rd.study(self.recs, [], ["2026-12-20"], self.days, self.now)
        late = [(kind, key, stamp, [v[0] + 500.0]) for kind, key, stamp, v in self.recs
                if datetime.fromisoformat(key) > datetime(2026, 12, 19, 10, 30)]
        later = [r for r in self.recs if datetime.fromisoformat(r[1]) <= datetime(2026, 12, 19, 10, 30)] + late
        changed = rd.study(later, [], ["2026-12-20"], self.days, self.now)
        for m in rd.MODELS:
            self.assertEqual(base[m].tolist(), changed[m].tolist(), m)
        for m in ("live_week_ratio", "live_nowcast", "live_xgboost"):
            self.assertTrue(base[m].notna().all(), m)          # replayed, not silently missing
        self.assertNotEqual(base.actual.tolist(), changed.actual.tolist())

    def test_periodic_series_is_exact_for_seasonal_candidates(self):
        f = rd.study(self.recs, [], ["2026-12-20"], self.days, self.now)
        for m in ("weekly_naive", "median3w", "median3w_bias"):
            self.assertAlmostEqual((f[m] - f.actual).abs().max(), 0.0, places=6, msg=m)
        self.assertTrue(f.median3w_temp.isna().all())     # no weather: candidate missing, not invented

    def test_temperature_uses_only_snapshots_received_by_the_issue(self):
        snaps = []
        t = datetime(2026, 11, 20)
        while t < datetime(2026, 12, 21):
            snaps.append(snapshot(t, 5.0))
            t += timedelta(hours=6)
        f1 = rd.study(self.recs, snaps, ["2026-12-20"], self.days, self.now)
        late = snaps + [snapshot(datetime(2026, 12, 19, 18), -20.0)]      # received after the issue
        f2 = rd.study(self.recs, late, ["2026-12-20"], self.days, self.now)
        self.assertEqual(f1.median3w_temp.tolist(), f2.median3w_temp.tolist())
        self.assertFalse(f1.median3w_temp.isna().all())

    def test_training_rows_use_their_own_weather_vintage(self):
        """QA #41 P2: a snapshot received after a historical day's own cutoff cannot change the fit."""
        snaps, t = [], datetime(2026, 11, 20)
        while t < datetime(2026, 12, 21):
            snaps.append(snapshot(t, 5.0 + 0.7 * (t.day % 5)))   # target dHDD != 0
            t += timedelta(hours=6)
        recs = [(kind, key, stamp, [v[0] + 15.0 * (datetime.fromisoformat(key).day % 4)])
                 for kind, key, stamp, v in self.recs]          # actual != median3w, so b is fitted
        base = rd.study(recs, snaps, ["2026-12-20"], self.days, self.now)
        # revision of 2026-12-15 hours received 2026-12-16 03:00: after that day's own cutoff
        # (2026-12-14 10:30) but before the target's cutoff (2026-12-19 10:30)
        rev = snaps + [(datetime(2026, 12, 16, 3, tzinfo=TBILISI),
                        {"data": [{"hourly": {"time": [(datetime(2026, 12, 15) + timedelta(hours=i)).isoformat(timespec="minutes")
                                                       for i in range(24)], "temperature_2m": [-30.0] * 24}}] * 3})]
        changed = rd.study(recs, rev, ["2026-12-20"], self.days, self.now)
        self.assertFalse(base.median3w_temp.isna().all())
        self.assertEqual(base.median3w_temp.tolist(), changed.median3w_temp.tolist())

    def test_weather_version_is_the_latest_received_by_the_cutoff(self):
        """Owner 2026-12-26: max received_utc <= cutoff; a later version is invisible."""
        t = datetime(2026, 12, 20, 14)
        temps = rd.temperatures([snapshot(datetime(2026, 12, 19, 2), 1.0), snapshot(datetime(2026, 12, 19, 8), 2.0),
                                 snapshot(datetime(2026, 12, 19, 5), 3.0), snapshot(datetime(2026, 12, 19, 12), 9.0)])
        cutoff = rd.issue_time("2026-12-20")                        # 2026-12-19 10:30 local
        self.assertEqual(rd.forecast_temp(temps, t, cutoff), 2.0)   # 08:00 version, not 12:00 or 05:00
        self.assertIsNone(rd.forecast_temp(temps, t, datetime(2026, 12, 18, tzinfo=timezone.utc)))
        past = datetime(2026, 12, 19, 6)                            # reference hour before the cutoff
        self.assertEqual(rd.short_lead_temp(temps, past, cutoff), 3.0)   # latest received by its start

    def test_scores_use_common_hours_and_split_on_freeze(self):
        recs = self.recs + [plan(d, datetime.fromisoformat(d) - timedelta(hours=16), 1500.0)
                            for d in ("2026-12-19", "2026-12-20")]
        f = rd.study(recs, [], ["2026-12-19", "2026-12-20"], self.days, self.now)
        res, n, days = rd.score(f, ["gse_same", "median3w"])
        self.assertEqual((n, days), (48, 2))
        self.assertAlmostEqual(res["median3w"]["MAE"], 0.0, places=6)
        text = rd.report(f)
        self.assertIn("DEVELOPMENT", text)
        self.assertIn("HOLDOUT", text)
        self.assertIn("06:30 UTC", text)
        for m in rd.MODELS:                                         # every model has its own pairwise line
            self.assertIn(f"- {m}: ", text)
        self.assertIn("- median3w_temp: 0 common hours - model 0 h", text)
        self.assertIn("fewer than 7 full days: no conclusion", text)
        self.assertIn("Owner-confirmed day-ahead cutoff", text)
        lines = rd.receipts([("2026-12-20", datetime(2026, 12, 19, 9, tzinfo=TBILISI), None),
                             ("2026-12-20", datetime(2026, 12, 19, 15, tzinfo=TBILISI), None),
                             ("2026-12-21", datetime(2026, 12, 20, 13, tzinfo=TBILISI),
                              datetime(2026, 12, 20, 12, 40, tzinfo=TBILISI))], ["2026-12-20", "2026-12-21"])
        joined = "\n".join(lines)
        self.assertIn("first receipt by the cutoff (-13.5 h): 1", joined)
        self.assertIn("min -15.0, median -13.0, max -11.0", joined)


if __name__ == "__main__":
    unittest.main()


class OwnerCutoff(unittest.TestCase):
    def test_default_cutoff_is_owner_confirmed_1700_tbilisi(self):
        self.assertEqual(rd.ISSUE_LOCAL, (17, 0))
        t = rd.issue_time("2026-12-20")
        self.assertEqual(t.isoformat(), "2026-12-19T13:00:00+00:00")   # 17:00 Asia/Tbilisi (UTC+4)
