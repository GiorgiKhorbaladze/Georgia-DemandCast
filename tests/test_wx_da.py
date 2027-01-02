"""Research Day-Ahead temperature candidate: synthetic data only. These tests validate code and
leakage rules; they are NOT evidence that temperature improves forecasts."""
import datetime as dt
import hashlib
import json
import math
import re
import unittest
from pathlib import Path

from src.forecast import wx_da
from src.weather import ecmwf
from src.weather.openmeteo import REGIONS

ROOT = Path(__file__).resolve().parents[1]
UTC = dt.timezone.utc
START = dt.date(2027, 1, 1)
DAYS = [START + dt.timedelta(days=i) for i in range(40)]


def temp_at(local):                      # synthetic "forecast" temperature, degC
    return 5.0 + 6.0 * math.sin(2 * math.pi * (local.hour - 9) / 24) + 4.0 * math.sin(local.toordinal() / 3.0)


def vintage(issued, received, first_local_day, temp=temp_at, offset=14400, unit="°C", hours=168, hole=None, **over):
    t0 = dt.datetime.combine(first_local_day, dt.time())
    grid = [t0 + dt.timedelta(hours=i) for i in range(hours)]
    data = []
    for c in ecmwf.CITIES:
        _, _, lat, lon = REGIONS[c]
        hourly = {"time": [g.strftime("%Y-%m-%dT%H:%M") for g in grid]}
        for v in ecmwf.VARIABLES:
            hourly[v] = [round(temp(g), 2) if v in ("temperature_2m", "apparent_temperature") else 50.0 for g in grid]
        if hole is not None:
            hourly["temperature_2m"][hourly["time"].index(hole)] = None
        data.append({"latitude": lat, "longitude": lon, "utc_offset_seconds": offset,
                     "hourly_units": {v: (unit if v == "temperature_2m" else ecmwf.UNITS[v][0]) for v in ecmwf.VARIABLES},
                     "hourly": hourly})
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    snap = {"model": ecmwf.MODEL, "issued_utc": issued.isoformat(), "issued_uncertain": False,
            "received_utc": received.isoformat(), "payload_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "data": data}
    snap.update(over)
    return snap


def daily_vintage(day, received_hour=12, issued_hour=6):
    """The run issued D-1 06:00 UTC and received D-1 12:00 UTC, covering D-1 .. D+5 local."""
    prev = day - dt.timedelta(days=1)
    return vintage(dt.datetime.combine(prev, dt.time(issued_hour), UTC), dt.datetime.combine(prev, dt.time(received_hour), UTC), prev)


def load(local):
    t = temp_at(local)
    return (1000 + 150 * math.sin(2 * math.pi * (local.hour - 14) / 24)) * (1 + 0.02 * max(0.0, 18 - t))


def records(days, late=None):
    """GSE-like 3-minute actual records (kind, key, received, values), each received 2 min after its slot."""
    out = []
    t = dt.datetime.combine(days[0], dt.time())
    end = dt.datetime.combine(days[-1] + dt.timedelta(days=1), dt.time())
    while t < end:
        t += dt.timedelta(minutes=3)
        received = (t - dt.timedelta(hours=4)).replace(tzinfo=UTC) + dt.timedelta(minutes=2)
        out.append(("actual", t.strftime("%Y-%m-%dT%H:%M"), received, [load(t - dt.timedelta(minutes=3))]))
    return out + (late or [])


class Cutoff(unittest.TestCase):
    def test_origin_is_d_minus_1_1700_tbilisi(self):
        self.assertEqual(wx_da.origin_utc(dt.date(2027, 1, 3)), dt.datetime(2027, 1, 2, 13, tzinfo=UTC))

    def test_cut_never_after_origin(self):
        with self.assertRaises(ValueError):
            wx_da.select_vintage([], dt.date(2027, 1, 3), dt.datetime(2027, 1, 2, 13, 0, 0, 1, tzinfo=UTC))
        with self.assertRaises(ValueError):
            wx_da.select_vintage([], dt.date(2027, 1, 3), dt.datetime(2027, 1, 2, 12))   # naive


class VintageEligibility(unittest.TestCase):
    D = dt.date(2027, 1, 10)
    O = wx_da.origin_utc(D)

    def one(self, snap):
        return wx_da.select_vintage([snap], self.D)

    def test_received_at_origin_inclusive_later_refused(self):
        prev = self.D - dt.timedelta(days=1)
        ok = vintage(self.O - dt.timedelta(hours=7), self.O, prev)
        self.assertIsNotNone(self.one(ok)[0])
        late = vintage(self.O - dt.timedelta(hours=7), self.O + dt.timedelta(microseconds=1), prev)
        snap, reason, _ = self.one(late)
        self.assertIsNone(snap)
        self.assertIn("received after the origin", reason)

    def test_refusals(self):
        prev = self.D - dt.timedelta(days=1)
        i, r = self.O - dt.timedelta(hours=7), self.O - dt.timedelta(hours=1)
        cases = {
            "issued after the origin": vintage(self.O + dt.timedelta(seconds=1), self.O + dt.timedelta(seconds=1), prev),
            "wrong model or uncertain": vintage(i, r, prev, issued_uncertain=True),
            "wrong model or uncertain run": vintage(i, r, prev, model="gfs"),
            "payload does not match": dict(vintage(i, r, prev), payload_sha256="0" * 64),
            "missing temperature": vintage(i, r, prev, hole=f"{self.D}T07:00"),
            "unexpected time zone": vintage(i, r, prev, offset=10800),             # no DST / offset change accepted
            "wrong unit": vintage(i, r, prev, unit="°F"),
            "does not cover": vintage(i, r, prev, hours=30),                       # ends before D 23:00
            "naive time": vintage(dt.datetime(2027, 1, 9, 6), r, prev),
        }
        for want, snap in cases.items():
            s, reason, _ = self.one(snap)
            self.assertIsNone(s, want)
            self.assertIn(want.split(" or ")[0] if "or" in want else want, reason, want)
        self.assertEqual(wx_da.select_vintage([], self.D)[1], "no vintage")

    def test_latest_eligible_run_used_late_newer_run_ignored(self):
        prev = self.D - dt.timedelta(days=1)
        older = vintage(self.O - dt.timedelta(hours=13), self.O - dt.timedelta(hours=6), prev, temp=lambda t: 1.0)
        newer = vintage(self.O - dt.timedelta(hours=7), self.O - dt.timedelta(minutes=5), prev, temp=lambda t: 2.0)
        after = vintage(self.O - dt.timedelta(hours=1), self.O + dt.timedelta(minutes=1), prev, temp=lambda t: 30.0)
        snap, digest, temps = wx_da.select_vintage([older, after, newer], self.D)
        self.assertEqual(digest, newer["payload_sha256"])
        self.assertEqual(set(temps), {2.0})


class Features(unittest.TestCase):
    def test_interval_start_city_mean_and_local_hours(self):
        d = dt.date(2027, 1, 10)
        snap = vintage(dt.datetime(2027, 1, 9, 6, tzinfo=UTC), dt.datetime(2027, 1, 9, 12, tzinfo=UTC), d - dt.timedelta(days=1),
                       temp=lambda t: float(t.hour) if t.date() == d else -99.0)
        snap["data"][0]["hourly"]["temperature_2m"] = [v + 5.0 if v != -99.0 else v for v in snap["data"][0]["hourly"]["temperature_2m"]]
        temps = wx_da.temperatures(snap, d)
        self.assertEqual(len(temps), 24)
        self.assertAlmostEqual(temps[0], 0.0 + 1.0)       # label 1 = local 00:00 (Tbilisi); city mean (+5 / 5)
        self.assertAlmostEqual(temps[23], 23.0 + 1.0)     # label 24 = local 23:00, never the next day
        self.assertEqual(wx_da.origin_utc(d) + wx_da.TBILISI_OFFSET,
                         dt.datetime.combine(d - dt.timedelta(days=1), dt.time(17), UTC))

    def test_degree_terms_in_celsius(self):
        self.assertEqual(wx_da.degree_terms([10.0, 20.0, 25.0]).tolist(), [[1, 8, 0], [1, 0, 0], [1, 0, 3]])


class Protocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days = [str(d) for d in DAYS]
        cls.recs = records(DAYS)
        cls.vint = [daily_vintage(d) for d in DAYS[1:]]
        cls.score_days = DAYS[8:38]
        cls.res = wx_da.backtest(cls.recs, cls.vint, cls.score_days, cls.days)
        from src.compare_live import actuals
        cls.truth = actuals(cls.recs, cls.days, dt.datetime(2030, 1, 1, tzinfo=UTC))

    def test_identical_origin_load_and_common_sample(self):
        s = wx_da.score(self.res, self.truth)
        self.assertEqual(s["arms"]["baseline"]["hours"], s["arms"]["candidate"]["hours"])
        self.assertEqual(s["hours_common"], 24 * s["days_common"])
        self.assertGreater(s["days_common"], 0)
        self.assertEqual(sum(s["excluded"].values()) + s["days_common"], len(self.score_days))
        self.assertTrue(any("insufficient vintage history" in k for k in s["excluded"]))
        for r in self.res:                                 # both arms built at the same D-1 17:00 cutoff
            self.assertEqual(r["cutoff_utc"], wx_da.origin_utc(r["day"]).isoformat())
        for day, digest in s["digests"].items():          # exact digest preserved per scored day
            self.assertEqual(digest, daily_vintage(dt.date.fromisoformat(day))["payload_sha256"])
        for k in ("MAE", "RMSE", "WAPE %", "bias", "peak_hour_abs_error_h", "peak_mw_mae", "peak_mw_bias"):
            self.assertTrue(math.isfinite(s["arms"]["candidate"][k]), k)

    def test_load_received_after_origin_is_not_used(self):
        day = self.score_days[-1]
        slot = dt.datetime.combine(day - dt.timedelta(days=1), dt.time(16, 3))       # a slot before the origin ...
        late = [("actual", slot.strftime("%Y-%m-%dT%H:%M"), wx_da.origin_utc(day) + dt.timedelta(minutes=1), [1e6])]
        base, _ = wx_da.baseline(self.recs + late, day, self.days)                    # ... revised after it
        self.assertEqual(base, wx_da.baseline(self.recs, day, self.days)[0])

    def _day_with(self, coef, temp):
        """run_day for the last scored day with the fitted coefficients forced to `coef` and a
        target-day vintage of constant `temp` (degC, within ecmwf.validate's range)."""
        from unittest import mock
        day = self.score_days[-1]
        history = {r["day"]: (r["baseline"], r["temps"]) for r in self.res if r["temps"] is not None and r["day"] < day}
        prev = day - dt.timedelta(days=1)
        v = vintage(dt.datetime.combine(prev, dt.time(6), UTC), dt.datetime.combine(prev, dt.time(12), UTC), prev,
                    temp=lambda t: temp)
        with mock.patch.object(wx_da, "fit", return_value=wx_da.np.array(coef, dtype=float)):
            return wx_da.run_day(self.recs, [v], day, self.days, history)

    def test_invalid_adjusted_forecast_fails_closed_with_reason(self):
        cases = {"candidate invalid: non-finite coefficients": ([float("nan"), 0.0, 0.0], 5.0),
                 "candidate invalid: non-finite or non-positive adjusted MW": ([0.0, -0.05, 0.0], -40.0)}  # 1-0.05*58 < 0
        for reason, (coef, temp) in cases.items():
            r = self._day_with(coef, temp)
            self.assertIsNone(r["candidate"], reason)
            self.assertEqual(r["reason"], reason)
            self.assertIsNotNone(r["baseline"])                          # the baseline arm is unaffected
        r = self._day_with([0.0, 1e308, 0.0], -55.0)                      # overflow to infinity
        self.assertIsNone(r["candidate"])
        self.assertTrue(r["reason"].startswith("candidate invalid"))
        ok = self._day_with([0.0, 0.01, 0.002], 59.0)                     # extreme heat, valid multiplier
        self.assertTrue(all(math.isfinite(x) and x > 0 for x in ok["candidate"]))

    def test_invalid_day_is_excluded_from_the_common_sample_not_clipped(self):
        bad = self._day_with([0.0, -0.05, 0.0], -40.0)
        s = wx_da.score([bad], self.truth)
        self.assertEqual(s["days_common"], 0)
        self.assertEqual(s["excluded"], {"candidate invalid: non-finite or non-positive adjusted MW": 1})

    def test_invalid_baseline_excluded(self):
        from unittest import mock
        day = self.score_days[-1]
        with mock.patch("src.live_model.values", return_value=([0.0] + [1000.0] * 23, None)):
            r = wx_da.run_day(self.recs, self.vint, day, self.days, {})
        self.assertIsNone(r["baseline"])
        self.assertEqual(r["reason"], "baseline invalid: non-finite or non-positive MW")

    def test_training_uses_only_days_complete_at_the_origin(self):
        r = next(x for x in self.res if x["candidate"] is not None)
        self.assertLess(r["train_days"], (r["day"] - DAYS[8]).days + 1)
        self.assertGreaterEqual(r["train_days"], wx_da.MIN_TRAIN)

    def test_report_sections_and_no_claim(self):
        text = wx_da.report(wx_da.score(self.res, self.truth))
        for h in ("## Historical backtest", "## Prospective shadow", "## Live operational"):
            self.assertIn(h, text)
        self.assertIn("no prospective shadow issues yet", text)
        body = text.split("\n", 1)[1]                       # the header itself is the disclaimer
        self.assertIsNone(re.search(r"(?i)outperform|better than|beats|superior|improv|uplift", body))
        self.assertIn("no uplift or superiority claimed", text)


class PeakMetrics(unittest.TestCase):
    def test_peak_mae_and_signed_bias_are_separate(self):
        d1, d2 = dt.date(2027, 1, 10), dt.date(2027, 1, 11)
        truth = {(str(d), h): 100.0 + (50.0 if h == 18 else 0.0) for d in (d1, d2) for h in range(1, 25)}   # peak 150 at 18
        over = [100.0] * 24; over[17] = 170.0                  # +20 at the right hour
        under = [100.0] * 24; under[19] = 130.0                # -20, two hours late
        res = [{"day": d1, "baseline": over, "candidate": over, "reason": None, "digest": "x"},
               {"day": d2, "baseline": under, "candidate": under, "reason": None, "digest": "y"}]
        m = wx_da.score(res, truth)["arms"]["baseline"]
        self.assertAlmostEqual(m["peak_mw_mae"], 20.0)        # |+20| and |-20|
        self.assertAlmostEqual(m["peak_mw_bias"], 0.0)        # signed errors cancel: bias is not accuracy
        self.assertAlmostEqual(m["peak_hour_abs_error_h"], 1.0)
        self.assertNotIn("peak_mw_error", m)


class Prospective(unittest.TestCase):
    def row(self, arm, day, issued, sha="a" * 64, digests=(), attested=False, **over):
        r = {"arm": arm, "input_target_day": str(day), "issued_at": issued.isoformat(), "load_sha256": sha,
             "load_cutoff_utc": "2027-01-09T12:30:00+00:00", "config_sha256": "c" * 64, "horizon": "day_ahead",
             "input_cutoff": "2027-01-09/16", "values": [1000.0] * 24, "weather_digests": list(digests),
             "code_attestation": "caller_declared", "execution_attested": attested}
        r.update(over)
        return r

    def pair(self, day, issued, **cand):
        return [self.row("baseline", day, issued), self.row("candidate", day, issued, digests=["b" * 64], **cand)]

    def test_exclusions_with_reasons(self):
        days = [dt.date(2027, 1, 10) + dt.timedelta(days=i) for i in range(7)]
        truth = {(str(d), h): 1000.0 for d in days for h in range(1, 25)}
        t = lambda d: wx_da.origin_utc(d) - dt.timedelta(minutes=30)
        rows = (self.pair(days[0], t(days[0]))                                            # valid
                + self.pair(days[1], t(days[1]), config_sha256="d" * 64)                   # config differs
                + self.pair(days[2], t(days[2])) + [self.row("candidate", days[2], t(days[2]), digests=["e" * 64])]  # duplicate arm
                + self.pair(days[3], t(days[3]), values=[1000.0] * 23)                     # short vector
                + self.pair(days[4], t(days[4]), values=[1000.0] * 23 + [float("nan")])    # non-finite
                + self.pair(days[5], t(days[5]), load_cutoff_utc="2027-01-14T12:00:00+00:00")   # other snapshot cutoff
                + [self.row("candidate", days[6], t(days[6]), digests=["b" * 64])])        # missing baseline
        s = wx_da.prospective(rows, truth)
        self.assertEqual(s["days_common"], 1)
        self.assertEqual(s["excluded"], {"arms differ in config_sha256": 1, "arms differ in load_cutoff_utc": 1,
                                         "not exactly one baseline and one candidate": 2,
                                         "values are not exactly 24 finite numbers": 2})
        self.assertEqual(s["days_considered"], 7)

    def test_weather_citation_and_horizon(self):
        d = dt.date(2027, 1, 10)
        t = wx_da.origin_utc(d) - dt.timedelta(minutes=30)
        truth = {(str(d), h): 1000.0 for h in range(1, 25)}
        s = wx_da.prospective([self.row("baseline", d, t, digests=["b" * 64]),
                               self.row("candidate", d, t, digests=["b" * 64])], truth)
        self.assertEqual(s["excluded"], {"baseline cites weather or candidate cites none": 1})
        s = wx_da.prospective([self.row("baseline", d, t, horizon="rolling24")] + self.pair(d, t)[1:], truth)
        self.assertIn("not day_ahead", s["excluded"])

    def test_pairs_same_load_and_drops_late_or_unpaired(self):
        d = dt.date(2027, 1, 10)
        o = wx_da.origin_utc(d)
        truth = {(str(d), h): 1000.0 for h in range(1, 25)}
        rows = [self.row("baseline", d, o - dt.timedelta(minutes=30)),
                self.row("candidate", d, o - dt.timedelta(minutes=30), digests=["b" * 64]),
                self.row("baseline", d, o + dt.timedelta(seconds=1), sha="c" * 64),        # after the decision time
                self.row("candidate", d, o + dt.timedelta(seconds=1), sha="c" * 64, digests=["b" * 64])]
        s = wx_da.prospective(rows, truth)
        self.assertEqual(s["days_common"], 1)
        self.assertEqual(s["digests"], {str(d): "b" * 64})
        self.assertEqual(s["excluded"], {"issued after the D-1 17:00 decision time": 2})
        extra = rows + [self.row("baseline", d, o - dt.timedelta(hours=1), sha="d" * 64)]   # a second baseline
        self.assertEqual(wx_da.prospective(extra, truth)["days_common"], 0)
        with self.assertRaises(ValueError):
            wx_da.prospective([self.row("baseline", d, o, attested=True)], truth)


class ShadowIssue(unittest.TestCase):
    def test_requires_69_and_73_when_not_injected(self):
        class Conn:
            def execute(self, *a):
                raise AssertionError("must not touch the database")
        with self.assertRaises(RuntimeError) as ctx:
            wx_da.issue_shadow(Conn(), dt.date(2027, 1, 10), ["2027-01-01"])
        self.assertRegex(str(ctx.exception), r"requires #76")

    def test_both_arms_share_load_and_config_candidate_cites_digest(self):
        days = [str(d) for d in DAYS[:30]]
        day = DAYS[29]
        now = wx_da.origin_utc(day) - dt.timedelta(minutes=20)
        recs = [r for r in records(DAYS[:30]) if r[2] <= now]

        class Conn:
            def execute(self, sql, *a):
                return type("C", (), {"fetchone": lambda s: (now,)})()

        issued = []

        class Prov:
            @staticmethod
            def read_snapshot(conn, f, t, cut):
                self.assertEqual(cut, now)
                return [(k, key, v, "x" * 64, rec) for k, key, rec, v in recs if rec <= cut], "s" * 64

            @staticmethod
            def issue(conn, **kw):
                issued.append(kw)
                return f"run{len(issued)}"

        vint = [daily_vintage(d) for d in DAYS[1:30]]
        out = wx_da.issue_shadow(Conn(), day, days, provenance_api=Prov,
                                 vintage_reader=lambda conn, cut: [v for v in vint if dt.datetime.fromisoformat(v["received_utc"]) <= cut])
        self.assertEqual(out["status"], "issued")
        base, cand = issued
        self.assertEqual(base["load"], cand["load"])
        self.assertEqual(base["config"], cand["config"])
        self.assertEqual(base["load"]["cutoff"], now)
        self.assertNotIn("weather_digests", base)
        self.assertEqual(cand["weather_digests"], [daily_vintage(day)["payload_sha256"]])
        self.assertEqual(cand["weather_cutoff"], now)

    def test_after_decision_time_skipped(self):
        day = DAYS[29]
        late = wx_da.origin_utc(day) + dt.timedelta(microseconds=1)

        class Conn:
            def execute(self, sql, *a):
                return type("C", (), {"fetchone": lambda s: (late,)})()
        out = wx_da.issue_shadow(Conn(), day, [str(DAYS[0])], provenance_api=object(), vintage_reader=lambda *a: [])
        self.assertEqual(out["status"], "skipped")


class Isolation(unittest.TestCase):
    def test_no_production_path_uses_the_candidate(self):
        for p in list((ROOT / ".github/workflows").glob("*.yml")) + list((ROOT / "src").rglob("*.py")):
            if p.name != "wx_da.py":
                self.assertNotIn("wx_da", p.read_text(), str(p))


if __name__ == "__main__":
    unittest.main()
