import unittest

import numpy as np
import pandas as pd

from src.forecast import wx_features as wf


def synthetic(days=200, seed=0):
    idx = pd.date_range("2025-01-01", periods=24 * days, freq="h", tz="Asia/Tbilisi")
    rng = np.random.default_rng(seed)
    season = 10 + 12 * np.sin(2 * np.pi * (idx.dayofyear - 110) / 365.25)
    base = season + 4 * np.sin(2 * np.pi * (idx.hour - 9) / 24)
    temps = pd.DataFrame({c: base + off + rng.normal(0, 1, len(idx)) for c, off in
                          zip(wf.CITIES, (0, .5, -1, 2, 1.5))}, index=idx)
    heat = np.clip(16 - temps.tbilisi, 0, None)
    cool = np.clip(temps.tbilisi - 23, 0, None)
    demand = pd.Series(1500 + 40 * heat + 30 * cool + 100 * np.sin(2 * np.pi * idx.hour / 24)
                       - 80 * (idx.dayofweek >= 5) + rng.normal(0, 10, len(idx)), index=idx)
    return demand, temps


class FoldBoundary(unittest.TestCase):
    def test_params_ignore_rows_after_fit_end(self):
        d, t = synthetic()
        end = d.index[24 * 150]
        a = wf.fit_weather_params(d, t, end)
        d2, t2 = d.copy(), t.copy()
        d2[d2.index >= end] = 1e9
        t2[t2.index >= end] = 99.0
        b = wf.fit_weather_params(d2, t2, end)
        self.assertEqual(a, b)
        self.assertEqual(a["fit_end"], end.isoformat())

    def test_weights_valid_and_thresholds_from_grid(self):
        d, t = synthetic()
        p = wf.fit_weather_params(d, t, d.index[24 * 150])
        self.assertAlmostEqual(sum(p["weights"].values()), 1.0)
        self.assertTrue(all(w >= 0 for w in p["weights"].values()))
        self.assertIn(p["heat_base"], wf.HEAT_GRID)
        self.assertIn(p["cool_base"], wf.COOL_GRID)
        self.assertLess(p["heat_base"], p["cool_base"])

    def test_short_history_refused(self):
        d, t = synthetic(days=40)
        with self.assertRaises(ValueError):
            wf.fit_weather_params(d, t, d.index[-1])


class Features(unittest.TestCase):
    def setUp(self):
        self.d, self.t = synthetic(days=120)
        self.p = {"heat_base": 16.0, "cool_base": 23.0, "weights": {c: .2 for c in wf.CITIES}}

    def test_degree_hours(self):
        dh = wf.degree_hours(pd.Series([10.0, 16.0, 20.0, 25.0]), 16, 23)
        self.assertEqual(dh.hdh.tolist(), [6, 0, 0, 0])
        self.assertEqual(dh.cdh.tolist(), [0, 0, 0, 2])

    def test_lags_and_rolling_look_backward_only(self):
        f = wf.demand_features(self.d)
        i = 100
        self.assertEqual(f.lag1.iloc[i], self.d.iloc[i - 1])
        self.assertEqual(f.lag2.iloc[i], self.d.iloc[i - 2])
        self.assertEqual(f.lag24.iloc[i], self.d.iloc[i - 24])
        self.assertAlmostEqual(f.roll6_mean.iloc[i], self.d.iloc[i - 6:i].mean())
        self.assertAlmostEqual(f.roll24_std.iloc[i], self.d.iloc[i - 24:i].std())
        d2 = self.d.copy(); d2.iloc[i:] = 0.0
        self.assertTrue(wf.demand_features(d2).iloc[:i + 1].equals(f.iloc[:i + 1]))

    def test_lags_for_horizon(self):
        self.assertEqual(wf.lags_for_horizon(1), (1, 2, 24))
        self.assertEqual(wf.lags_for_horizon(24), (24,))
        self.assertEqual(wf.lags_for_horizon(31), ())

    def test_temperature_windows_and_change(self):
        f = wf.temperature_features(self.t, self.p)
        tw = self.t.mean(axis=1)
        self.assertAlmostEqual(f.t_mean72h.iloc[200], tw.iloc[129:201].mean())
        self.assertAlmostEqual(f.t_delta24.iloc[200], tw.iloc[200] - tw.iloc[176])
        self.assertTrue(np.isnan(f.t_mean48h.iloc[46]))

    def test_calendar_and_interactions(self):
        cal = wf.calendar_features(self.d.index)
        self.assertEqual(cal.holiday.iloc[0], 1)          # 1 January
        self.assertEqual(cal.season.iloc[0], "winter")
        f = wf.build(self.d, self.t, self.p, "actual_archive", lead_hours=1)
        self.assertTrue((f.cdh_x_winter[cal.season != "winter"] == 0).all())
        for col in ("t_tbilisi", "t_zugdidi", "hdh", "cdh", "t_mean24h", "lag24", "roll6_std", "hdh_x_hour_sin"):
            self.assertIn(col, f)

    def test_gap_refused(self):
        with self.assertRaises(ValueError):
            wf.demand_features(self.d.drop(self.d.index[10]))


def snapshot(start, hours, issued, received, temp=5.0, **over):
    """Synthetic ECMWF snapshot dict in the shape of src.weather.ecmwf.snapshot()."""
    import hashlib, json
    from src.weather import ecmwf
    from src.weather.openmeteo import REGIONS
    grid = [t.strftime("%Y-%m-%dT%H:%M") for t in pd.date_range(start, periods=hours, freq="h")]
    data = []
    for c in ecmwf.CITIES:
        _, _, lat, lon = REGIONS[c]
        data.append({"latitude": lat, "longitude": lon, "utc_offset_seconds": 14400,
                     "hourly_units": {v: ecmwf.UNITS[v][0] for v in ecmwf.VARIABLES},
                     "hourly": {"time": grid, **{v: [temp if v == "temperature_2m" else 50.0] * hours
                                                 for v in ecmwf.VARIABLES}}})
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    snap = {"model": ecmwf.MODEL, "cities": list(ecmwf.CITIES), "issued_utc": issued, "issued_uncertain": False,
            "received_utc": received, "payload_sha256": hashlib.sha256(raw.encode()).hexdigest(), "data": data}
    snap.update(over)
    return snap


P = {"heat_base": 16.0, "cool_base": 23.0, "weights": {c: .2 for c in wf.CITIES},
     "fit_end": "2026-12-01T00:00:00+04:00"}               # before every synthetic issue below


class HorizonSafety(unittest.TestCase):
    def setUp(self):
        self.d, self.t = synthetic(days=30)

    def test_lead_required(self):
        with self.assertRaises(ValueError):
            wf.build(self.d, self.t, P, "actual_archive")
        for bad in (0, -1, None, 1.5, True):
            with self.assertRaises(ValueError):
                wf.build(self.d, self.t, P, "actual_archive", lead_hours=bad)

    def test_lag_boundaries_by_fixed_lead(self):
        cases = {1: {"lag1", "lag2", "lag24", "roll6_mean", "roll24_std"},
                 2: {"lag2", "lag24"}, 3: {"lag24"}, 24: {"lag24"}, 25: set()}
        demand_cols = {"lag1", "lag2", "lag24", "roll6_mean", "roll6_std", "roll24_mean", "roll24_std"}
        for lead, kept in cases.items():
            f = wf.build(self.d, self.t, P, "actual_archive", lead_hours=lead).iloc[48:]
            for col in demand_cols:
                avail = f[col].notna().all()
                self.assertEqual(avail, col in kept or (col.startswith("roll") and lead == 1), (lead, col))

    def test_no_value_from_inside_the_horizon_per_row(self):
        origin = self.d.index[300]
        idx = self.d.index[301:301 + 30]
        demand, temps = self.d.copy(), self.t
        demand.loc[demand.index > origin] = 1e9               # unknown at issue time: must never appear
        lead = wf.leads_from_origin(self.d.index, origin)
        rows = slice(301, 331)
        sub_d, sub_t = demand.iloc[:331], temps.iloc[:331]
        lead = lead.iloc[:331].clip(lower=1)                  # history rows are not targets; mark lead 1
        f = wf.build(sub_d, sub_t, P, "actual_archive", lead_hours=lead).iloc[rows]
        demand_cols = [c for c in f if c.startswith(("lag", "roll"))]
        self.assertFalse((f[demand_cols] >= 1e9).any().any())
        self.assertEqual(list(f.lead_hours[:3]), [1, 2, 3])
        self.assertTrue(f.lag1.iloc[[0]].notna().all() and f.lag1.iloc[1:].isna().all())
        self.assertTrue(f.lag2.iloc[:2].notna().all() and f.lag2.iloc[2:].isna().all())
        self.assertTrue(f.lag24.iloc[:24].notna().all() and f.lag24.iloc[24:].isna().all())
        self.assertTrue(f.roll6_mean.iloc[[0]].notna().all() and f.roll6_mean.iloc[1:].isna().all())
        self.assertEqual(len(idx), 30)

    def test_leads_from_origin(self):
        lead = wf.leads_from_origin(self.d.index, self.d.index[10])
        self.assertEqual(lead.iloc[11], 1)
        self.assertEqual(lead.iloc[10], 0)
        with self.assertRaises(ValueError):
            wf.leads_from_origin(self.d.index, self.d.index[10].tz_localize(None))


class Provenance(unittest.TestCase):
    def setUp(self):
        self.idx = pd.date_range("2026-12-31", periods=48, freq="h", tz="Asia/Tbilisi")
        self.d = pd.Series(1500.0, index=self.idx)
        self.cutoff = pd.Timestamp("2026-12-30T13:00Z")       # caller-supplied (e.g. D-1 17:00 Tbilisi)
        self.good = snapshot("2026-12-30T00:00", 120, "2026-12-30T00:00+00:00", "2026-12-30T08:00+00:00")

    ORIGIN = pd.Timestamp("2026-12-30T16:00", tz="Asia/Tbilisi")   # hour 16-17 complete at 17:00 = cutoff

    def issued(self, snaps, cutoff=None, origin=None):
        return wf.build(self.d, None, P, "issued_vintage", snapshots=snaps, origin=origin or self.ORIGIN,
                        cutoff=self.cutoff if cutoff is None else cutoff)

    def test_actual_weather_cannot_feed_issued_forecast(self):
        d, t = synthetic(days=30)
        research = wf.build(d, t, P, "actual_archive", lead_hours=1)
        with self.assertRaises(ValueError):
            wf.require_issued(research)
        with self.assertRaises(ValueError):                    # a label alone certifies nothing
            wf.require_issued(wf.tag(research.copy(), "issued_vintage"))
        with self.assertRaises(ValueError):
            wf.build(d, t, P, "issued_vintage", origin=self.ORIGIN, snapshots=[self.good], cutoff=self.cutoff)
        with self.assertRaises(ValueError):
            wf.build(d, t, P, "observed", lead_hours=1)
        with self.assertRaises(ValueError):
            wf.build(d, t, P, "actual_archive", lead_hours=1, cutoff=self.cutoff)

    def test_verified_vintage_accepted_with_provenance(self):
        f = wf.require_issued(self.issued([self.good]))
        self.assertEqual(f.attrs["vintage"]["cutoff_utc"], self.cutoff.isoformat())
        self.assertEqual(f.attrs["vintage"]["snapshots"][0]["payload_sha256"], self.good["payload_sha256"])
        self.assertTrue((f.t_tbilisi == 5.0).all())

    def test_cutoff_required_and_aware(self):
        with self.assertRaises(ValueError):
            wf.build(self.d, None, P, "issued_vintage", origin=self.ORIGIN, snapshots=[self.good])
        with self.assertRaises(ValueError):
            self.issued([self.good], cutoff=pd.Timestamp("2026-12-30T13:00"))

    def test_late_missing_or_unverifiable_vintage_refused(self):
        late = snapshot("2026-12-30T00:00", 120, "2026-12-30T12:00+00:00", "2026-12-30T13:00:01+00:00")
        bad = [late, None,
               {k: v for k, v in self.good.items() if k != "issued_utc"},
               {k: v for k, v in self.good.items() if k != "received_utc"},
               dict(self.good, issued_uncertain=True),
               dict(self.good, issued_uncertain="false"),
               dict(self.good, issued_utc="2026-12-30T09:00+00:00"),          # issued after received
               dict(self.good, received_utc="2026-12-30T08:00"),               # naive
               dict(self.good, payload_sha256="0" * 64),                       # payload altered
               dict(self.good, model="other")]
        for snap in bad:
            with self.assertRaises(ValueError):
                self.issued([snap])
        with self.assertRaises(ValueError):
            self.issued([])
        with self.assertRaises(ValueError):                    # one late snapshot spoils the set
            self.issued([self.good, late])

    def test_only_valid_times_after_issue_and_latest_receipt(self):
        early = snapshot("2026-12-30T00:00", 120, "2026-12-30T00:00+00:00", "2026-12-30T06:00+00:00", temp=1.0)
        later = snapshot("2026-12-30T00:00", 120, "2026-12-30T20:30+00:00", "2026-12-30T21:00+00:00", temp=9.0)
        f = self.issued([early, later], cutoff=pd.Timestamp("2026-12-31T00:00Z"),
                        origin=pd.Timestamp("2026-12-30T23:00", tz="Asia/Tbilisi"))
        # later was issued 2026-12-31 00:30 Tbilisi: it counts only for valid times after that
        self.assertEqual(f.t_tbilisi.iloc[0], 1.0)
        self.assertEqual(f.t_tbilisi.iloc[1], 9.0)
        self.assertEqual(f.t_tbilisi.iloc[2], 9.0)


class OneIssuePerBuild(unittest.TestCase):
    """An issued_vintage build is one issue; several issues are stacked with row-level provenance."""
    def setUp(self):
        tz = "Asia/Tbilisi"
        self.day1 = pd.date_range("2026-12-31", periods=24, freq="h", tz=tz)
        self.day2 = pd.date_range("2027-01-01", periods=24, freq="h", tz=tz)
        self.c1, self.c2 = pd.Timestamp("2026-12-30T13:00Z"), pd.Timestamp("2026-12-31T13:00Z")   # 17:00 D-1
        self.o1, self.o2 = pd.Timestamp("2026-12-30T16:00", tz=tz), pd.Timestamp("2026-12-31T16:00", tz=tz)
        self.s1 = snapshot("2026-12-30T00:00", 120, "2026-12-30T00:00+00:00", "2026-12-30T08:00+00:00", temp=1.0)
        self.s2 = snapshot("2026-12-31T00:00", 120, "2026-12-31T00:00+00:00", "2026-12-31T08:00+00:00", temp=9.0)

    def build(self, idx, origin, cutoff, snaps, **kw):
        return wf.build(pd.Series(1500.0, index=idx), None, P, "issued_vintage", origin=origin,
                        cutoff=cutoff, snapshots=snaps, **kw)

    def test_origin_required_and_leads_must_match_it(self):
        idx = self.day1
        with self.assertRaises(ValueError):
            wf.build(pd.Series(1500.0, index=idx), None, P, "issued_vintage", lead_hours=8,
                     cutoff=self.c1, snapshots=[self.s1])                  # no origin: ambiguous
        with self.assertRaises(ValueError):                                 # mixed per-row leads
            self.build(idx, self.o1, self.c1, [self.s1], lead_hours=pd.Series(1, index=idx))
        ok = self.build(idx, self.o1, self.c1, [self.s1], lead_hours=wf.leads_from_origin(idx, self.o1))
        self.assertEqual(ok.lead_hours.iloc[0], 8)
        with self.assertRaises(ValueError):                                 # origin hour not complete
            self.build(idx, self.o1 + pd.Timedelta(hours=1), self.c1, [self.s1])

    def test_later_snapshot_cannot_enter_an_earlier_origin_row(self):
        with self.assertRaises(ValueError):                                 # s2 is late for issue 1
            self.build(self.day1, self.o1, self.c1, [self.s1, self.s2])
        a = self.build(self.day1, self.o1, self.c1, [self.s1])
        b = self.build(self.day2, self.o2, self.c2, [self.s1, self.s2])
        both = wf.stack_issues([a, b])
        first = both[both.issue_cutoff_utc == self.c1]
        self.assertTrue((first.t_tbilisi == 1.0).all())
        self.assertTrue((first.weather_received_utc <= self.c1).all())
        self.assertTrue((first.weather_sha256 == self.s1["payload_sha256"]).all())
        self.assertTrue((both[both.issue_cutoff_utc == self.c2].t_tbilisi == 9.0).all())
        forged = both.copy()                                                # splice s2 into an issue-1 row
        forged.iloc[0, forged.columns.get_loc("weather_received_utc")] = pd.Timestamp("2026-12-31T08:00Z")
        with self.assertRaises(ValueError):
            wf.require_issued(forged)

    def test_stack_requires_issued_frames_with_row_provenance(self):
        d, t = synthetic(days=30)
        with self.assertRaises(ValueError):
            wf.stack_issues([wf.build(d, t, P, "actual_archive", lead_hours=1)])
        a = self.build(self.day1, self.o1, self.c1, [self.s1])
        with self.assertRaises(ValueError):
            wf.require_issued(a.drop(columns=["issue_cutoff_utc"]))


class ParamsAtIssue(unittest.TestCase):
    """issued_vintage refuses parameters fitted on demand after the issue origin."""
    def setUp(self):
        self.idx = pd.date_range("2026-12-31", periods=24, freq="h", tz="Asia/Tbilisi")
        self.origin = pd.Timestamp("2026-12-30T16:00", tz="Asia/Tbilisi")
        self.cutoff = pd.Timestamp("2026-12-30T13:00Z")
        self.snap = snapshot("2026-12-30T00:00", 120, "2026-12-30T00:00+00:00", "2026-12-30T08:00+00:00")

    def build(self, fit_end, drop=False):
        p = dict(P)
        if drop:
            p.pop("fit_end")
        else:
            p["fit_end"] = fit_end
        return wf.build(pd.Series(1500.0, index=self.idx), None, p, "issued_vintage",
                        origin=self.origin, cutoff=self.cutoff, snapshots=[self.snap])

    def test_prior_and_boundary_fit_end_pass(self):
        self.build("2026-12-01T00:00:00+04:00")
        self.build("2026-12-30T17:00:00+04:00")          # = end of the origin hour = cutoff

    def test_post_origin_missing_or_naive_fit_end_refused(self):
        for bad in ("2026-12-30T17:00:01+04:00", "2026-12-31T00:00:00+04:00", "2026-12-30T17:00", "not a time"):
            with self.assertRaises(ValueError, msg=bad):
                self.build(bad)
        with self.assertRaises(ValueError):
            self.build(None, drop=True)

    def test_actual_archive_explanatory_without_fit_end(self):
        d, t = synthetic(days=30)
        p = {k: v for k, v in P.items() if k != "fit_end"}
        self.assertEqual(wf.build(d, t, p, "actual_archive", lead_hours=1).attrs["weather_source"], "actual_archive")

    def test_tuning_score_named_as_such(self):
        d, t = synthetic()
        p = wf.fit_weather_params(d, t, d.index[24 * 150])
        self.assertIn("tuning_mae_daily", p)
        self.assertNotIn("validation_mae_daily", p)
        self.assertIn("not out-of-sample", p["tuning_mae_note"])


if __name__ == "__main__":
    unittest.main()
