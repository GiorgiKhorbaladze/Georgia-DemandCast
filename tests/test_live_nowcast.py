"""live_nowcast on synthetic GSE-like 3-minute records only (no database, no network)."""
import unittest
from datetime import datetime, timedelta, timezone

from src import live_nowcast as nc
from src.compare_live import actuals, days_between
from src.live import TBILISI

SLOT = timedelta(minutes=3)
NOW = datetime(2026, 12, 20, 10, 31)          # local, 10 slots into the hour starting 10:00
START = datetime(2026, 12, 10)


def records(level=1000.0, recent=None, until=NOW, delay=timedelta(minutes=1), skip=()):
    """Flat 3-minute records from START to `until`; slots ending after `recent[0]` get recent[1]."""
    out, t = [], START + SLOT
    while t <= until:
        if t not in skip:
            v = recent[1] if recent and t > recent[0] else level
            out.append(("actual", t.strftime("%Y-%m-%dT%H:%M"), (t + delay).replace(tzinfo=TBILISI), [v]))
        t += SLOT
    return out


def state(recs, now_local=NOW):
    now = now_local.replace(tzinfo=TBILISI)
    days = days_between(START.date(), now_local.date())
    return actuals(recs, days, now), nc.slots(recs, now)


class Nowcast(unittest.TestCase):
    targets = [datetime(2026, 12, 20, 11), datetime(2026, 12, 20, 16), datetime(2026, 12, 21, 10)]

    def test_flat_series_gives_the_source_value(self):
        out = nc.forecast(*state(records()), NOW, self.targets)
        self.assertIsNone(out["note"])
        for m in nc.MODELS:
            for v in out[m]:
                self.assertAlmostEqual(v, 1000.0)

    def test_fresh_3_minute_level_raises_short_leads_and_fades(self):
        """Only the hour in progress is 10% higher: L ignores it, the correction carries it."""
        out = nc.forecast(*state(records(recent=(datetime(2026, 12, 20, 10), 1100.0))), NOW, self.targets)
        self.assertIsNone(out["note"])
        one, six, day = out["live_nowcast"]
        self.assertAlmostEqual(out["live_nowcast_no3m"][0], 1000.0)
        self.assertGreater(one, 1060.0)                     # lead 0.48 h: most of +10%
        self.assertLess(six - 1000.0, (one - 1000.0) / 4)   # faded
        self.assertAlmostEqual(day, 1000.0, delta=0.1)      # lead ~23.5 h: no effect

    def test_stale_3_minute_data_skip_the_correction(self):
        recs = records(recent=(datetime(2026, 12, 20, 10), 1100.0), until=datetime(2026, 12, 20, 10, 12))
        out = nc.forecast(*state(recs), NOW, self.targets)
        self.assertEqual(out["note"], "latest 3-minute slot older than 15 min")
        self.assertEqual(out["live_nowcast"], out["live_nowcast_no3m"])

    def test_incomplete_3_minute_data_skip_the_correction(self):
        recs = records(skip={datetime(2026, 12, 20, 10, 3)})
        self.assertEqual(nc.forecast(*state(recs), NOW, self.targets)["note"], "first slots of the hour in progress missing")
        early = datetime(2026, 12, 20, 10, 10)
        self.assertEqual(nc.forecast(*state(records(until=early), early), early, self.targets)["note"],
                         "only 3 slot(s) in the hour in progress")

    def test_missing_complete_hour_skips_the_run(self):
        hour = {datetime(2026, 12, 20, 7, 3) + SLOT * i for i in range(20)}   # hour starting 07:00
        self.assertIsNone(nc.forecast(*state(records(skip=hour)), NOW, self.targets))
        ref = {datetime(2026, 12, 13, 11, 3)}                                  # week-earlier ref of 11:00
        self.assertIsNone(nc.forecast(*state(records(skip=ref)), NOW, self.targets))

    def test_publication_delay_counts(self):
        """Slots received 20 min late are not yet known at NOW: the correction is skipped."""
        recs = records(delay=timedelta(minutes=20))
        self.assertIsNotNone(nc.forecast(*state(recs), NOW, self.targets)["note"])

    def test_values_hook_logs_and_issues(self):
        from src import pgstore
        now = NOW.replace(tzinfo=TBILISI).astimezone(timezone.utc)
        _, grid = pgstore.grid("rolling24", now)
        recs = records(until=datetime(2026, 12, 20, 10, 9))
        vals, newest = nc.values(*state(recs)[:1], grid, NOW, records=recs, now=now)
        self.assertEqual((len(vals), newest), (24, datetime(2026, 12, 20, 9)))

    def test_backtest_uses_only_records_received_by_each_origin(self):
        """A record received after the origin (late revision of a past slot) never enters."""
        recs = records(until=datetime(2026, 12, 21, 23, 59))
        origin = datetime(2026, 12, 20, 9, 10, tzinfo=TBILISI)
        late = [("actual", "2026-12-20T09:00", datetime(2026, 12, 20, 12, 0, tzinfo=TBILISI), [5000.0])]
        days = days_between(START.date(), datetime(2026, 12, 21).date())
        base = nc.backtest(recs, days, [origin])
        with_late = nc.backtest(recs + late, days, [origin])
        cols = list(nc.MODELS)
        self.assertEqual(base[cols].values.tolist(), with_late[cols].values.tolist())

    def test_backtest_horizon_cutoffs(self):
        recs = records(until=datetime(2026, 12, 22, 0, 0))   # hour 24 of Dec 21 ends at 00:00
        days = days_between(START.date(), datetime(2026, 12, 21).date())
        origin = datetime(2026, 12, 20, 9, 10, tzinfo=TBILISI)
        frame = nc.backtest(recs, days, [origin])
        local = origin.replace(tzinfo=None)
        for horizon, k in (("1h", 1), ("6h", 6), ("24h", 24)):
            target = frame[frame.horizon == horizon].target.iloc[0]
            self.assertTrue(timedelta(hours=k) <= target - local < timedelta(hours=k + 1))
        da = frame[frame.horizon == "day_ahead"]
        self.assertEqual((len(da), str(da.target.min().date())), (24, "2026-12-21"))
        self.assertIn("Preliminary", nc.report(frame))


if __name__ == "__main__":
    unittest.main()
